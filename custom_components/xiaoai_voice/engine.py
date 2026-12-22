"""轮询小爱对话记录，把每一句变成 HA 里的动作或回答。

替代原来跑在小主机上的 systemd 桥接（xiaoi-bridge.service）。
所有"叫什么名字"的知识都在 HA 实体注册表里，这里只负责搬运。
"""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.core import Context, HomeAssistant

from .const import (
    MODE_ALL,
    MODE_SELECT,
    MODE_SILENT,
    POLL_BUDGET_PER_SECOND,
    find_speaker_by_id,
    normalize_mode,
    resolve_receive_uuids,
)
from .matcher import Matcher
from .speaker import Speaker
from .xiaomi.api import ConversationError, MinaClient, MiotClient

_LOGGER = logging.getLogger(__name__)

VERIFY_WAIT = 0.5
VERIFY_POLL_INTERVAL = 0.03
UNAVAILABLE = ("unavailable", "unknown", None)
# 启动时先读一次历史建立基线；时间戳早于启动时刻太多的迟到记录也不再执行。
# 宁可漏掉重启瞬间的一条指令，也绝不把已经执行过的旧指令再执行一遍。
STARTUP_SKEW_MS = 2000
MAX_SEEN = 200
# 所有音箱合计的轮询预算（次/秒，见 const.py）。先到先排队的共享节拍器把总请求量
# 压在预算内；单个监听源可独享全部预算，多选时按台数分摊。
# 普通读取失败只让当前这台音箱独立退避（0.5→1→2→4→5 秒封顶），恢复成功后归零。
# HTTP 429 则是账号级限流：立即停掉全部监听源，安静足够久后只放行一台探测，
# 探测成功才恢复正常节拍。这样既不会把429重试成风暴，也不会让普通故障冻结其它音箱。
BACKOFF_MIN = 0.5
BACKOFF_MAX = 5.0
# 云端显式 Retry-After 最多只给 0/1 秒，但实测封禁会持续数分钟；不能按它马上重试。
RETRY_AFTER_MAX = 60.0
# 生产实测首次暂停 180 秒后的单探针仍收到 429；首次改为 300 秒，仍限流则 600 秒封顶。
RATE_LIMIT_COOLDOWN_MIN = 300.0
RATE_LIMIT_COOLDOWN_MAX = 600.0
RATE_LIMIT_HEALTHY_SECONDS = 60.0
# 夜间无人使用时 3 次/秒可让剩余配额稳定在 30–31；但白天主人自己喊小爱也会消耗
# 同一账号的配额。等降到 10 再让已经太晚，因此在剩余配额开始下降时就主动降速，
# 把轮询从 3 次/秒收至 1 次/秒，让桶里的余量留给真实语音；连续半分钟回到高水位再提速。
# 生产 0.13.8 实测：429 刚恢复时 2 次/秒仍会把剩余配额抽干，随后又被封 300 秒。
# 因此剩余越少档位越低；429 后先以 0.25 次/秒（每 4 秒一次）爬行，只降不升，
# 直到所有监听音箱都回报剩余 ≥30 并连续保持半分钟，才直接恢复正常节拍。
POLL_PRESSURE_BUDGET_PER_SECOND = 2.0
RATE_LIMIT_PRESSURE_TIERS = ((8, 0.25), (17, 0.5), (27, 1.0))
RATE_LIMIT_RECOVERY_BUDGET_PER_SECOND = 0.25
RATE_LIMIT_PRESSURE_WATER = 27
RATE_LIMIT_PRESSURE_RECOVER_WATER = 30
RATE_LIMIT_PRESSURE_RECOVER_SECONDS = 30.0
# 剩余配额极低时的最后保险：额外缓让 2 秒，避免直接撞 429。
RATE_LIMIT_LOW_WATER = 10
RATE_LIMIT_SOFT_PAUSE = 2.0
RECOVERY_PROBE_RETRY_DELAY = 1.0


class VoiceEngine:
    def __init__(
        self,
        hass: HomeAssistant,
        *,
        mina: MinaClient,
        miot: MiotClient,
        speakers: list[dict],
        mode: str,
        interval: float,
        reply_did: str,
        receive_uuids: list[str] | None = None,
    ) -> None:
        self.hass = hass
        self.mina = mina
        self.miot = miot
        self.speakers = speakers
        self.mode = normalize_mode(mode)
        self.interval = interval
        self.reply_did = reply_did
        # 监听（轮询）与回话是两套独立路由：可以只听其中一台，却让另一台回答。
        # 没传 receive_uuids 的老调用默认监听全部，保持 v0.4.x 的行为。
        self.receive_uuids = resolve_receive_uuids(speakers, receive_uuids)
        self.receivers = [spk for spk in speakers if spk.get("uuid") in self.receive_uuids]
        self.matcher = Matcher(hass)
        self.speaker = Speaker(hass, mina, miot)
        self.seen: dict[str, set] = {s["uuid"]: set() for s in speakers}
        # 按音箱 uuid 保存各自的轮询协程，收音范围变化时只停/启受影响的那几台。
        self._tasks: dict[str, asyncio.Task] = {}
        self._inflight: set[asyncio.Task] = set()
        self._stopping = False
        # 所有监听协程共用请求节拍器；失败计数/退避则按音箱各自的 uuid 独立保存。
        self._pace_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._request_spacing = 0.0
        self._rate_limit_until = 0.0
        self._rate_limit_strikes = 0
        self._healthy_since: float | None = None
        self._recovering = False
        self._recovery_probe_inflight = False
        self._recovery_event = asyncio.Event()
        self._low_water_active = False
        self._pressure_mode = False
        self._pressure_healthy_since: float | None = None
        self._pressure_budget = RATE_LIMIT_RECOVERY_BUDGET_PER_SECOND
        self._speaker_remaining: dict[str, int | None] = {
            str(spk["uuid"]): None for spk in self.receivers
        }
        self._update_request_spacing()
        self._poll_failures: dict[str, int] = {
            spk["uuid"]: 0 for spk in self.receivers
        }
        self.started_ms = int(time.time() * 1000)
        self.counters = {"heard": 0, "acted": 0, "spoke": 0}
        self.last_text = ""
        self.listeners: list = []

    # ---------------------------------------------------------------- 生命周期
    def _pressure_budget_for(self, remaining: int) -> float:
        for threshold, budget in RATE_LIMIT_PRESSURE_TIERS:
            if remaining <= threshold:
                return min(budget, POLL_PRESSURE_BUDGET_PER_SECOND)
        return POLL_PRESSURE_BUDGET_PER_SECOND

    def _effective_budget(self) -> float:
        if self._pressure_mode:
            return min(
                self._pressure_budget,
                POLL_PRESSURE_BUDGET_PER_SECOND,
                POLL_BUDGET_PER_SECOND,
            )
        return POLL_BUDGET_PER_SECOND

    def _update_request_spacing(self) -> None:
        count = max(1, len(self.receivers))
        budget = self._effective_budget()
        self._request_spacing = max(
            self.interval / count, 1.0 / budget
        )

    def _start_poll_task(self, spk: dict) -> None:
        uuid = str(spk["uuid"])
        task = self.hass.async_create_background_task(
            self._poll(spk), name="xiaoai_voice_poll_%s" % spk["name"], eager_start=False
        )
        self._tasks[uuid] = task

    async def async_start(self) -> None:
        for spk in self.receivers:
            self._start_poll_task(spk)
        _LOGGER.info(
            "小爱语音桥启动：监听 %d/%d 台音箱，模式 %s，间隔 %.2fs",
            len(self.receivers), len(self.speakers), self.mode, self.interval,
        )

    async def async_stop(self) -> None:
        self._stopping = True
        pending = list(self._tasks.values()) + list(self._inflight)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._inflight.clear()

    async def async_set_receive_uuids(self, receive_uuids: list[str]) -> None:
        """热更新收音范围，不卸载实体或重新加载集成。

        被关闭的音箱立即取消轮询；重新打开时从基线开始，不补执行关闭期间的旧指令。
        回话、模式等其它设置仍由集成条目更新监听器走完整重载。
        """
        new_uuids = resolve_receive_uuids(self.speakers, receive_uuids)
        if new_uuids == self.receive_uuids:
            return
        active = set(new_uuids)
        self.receive_uuids = new_uuids
        self.receivers = [
            spk for spk in self.speakers if str(spk.get("uuid")) in active
        ]

        cancelled: list[asyncio.Task] = []
        for uuid, task in list(self._tasks.items()):
            if uuid in active:
                continue
            self._tasks.pop(uuid, None)
            self._poll_failures.pop(uuid, None)
            task.cancel()
            cancelled.append(task)

        self._update_request_spacing()
        if not self._stopping:
            for spk in self.receivers:
                uuid = str(spk["uuid"])
                task = self._tasks.get(uuid)
                if task is None or task.done():
                    self._tasks.pop(uuid, None)
                    self._poll_failures[uuid] = 0
                    self._start_poll_task(spk)
            # 原先按较少音箱预约的下一请求可能还很远，按新间隔收回，避免重开设备等太久。
            self._next_request_at = min(
                self._next_request_at, time.monotonic() + self._request_spacing
            )
        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)

        self.notify()
        _LOGGER.info(
            "收音范围已即时更新：监听 %d/%d 台音箱（无需重载集成）",
            len(self.receivers), len(self.speakers),
        )

    def notify(self) -> None:
        for cb in list(self.listeners):
            cb()

    # ---------------------------------------------------------------- 轮询
    def _schedule(self, coro) -> asyncio.Task:
        """创建可跟踪的后台任务，卸载条目时一并取消，避免旧引擎残留执行。"""
        task = self.hass.async_create_task(coro)
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return task

    @staticmethod
    def _record_id(rec: dict) -> str:
        rid = rec.get("requestId")
        if rid is None or rid == "":
            rid = rec.get("time")
        if rid is not None and rid != "":
            return str(rid)
        return "raw:" + repr(sorted(rec.items()))

    def _remember(self, device_uuid: str, rid: str) -> None:
        seen = self.seen.setdefault(device_uuid, set())
        seen.add(rid)
        if len(seen) > MAX_SEEN:
            self.seen[device_uuid] = set(list(seen)[-100:])

    def _is_stale(self, rec: dict) -> bool:
        """记录时间明显早于本引擎启动时刻：属于历史或启动前遗留，不执行。"""
        try:
            stamp = float(rec.get("time") or 0)
        except (TypeError, ValueError):
            return False
        if stamp <= 0:
            return False
        return stamp < self.started_ms - STARTUP_SKEW_MS

    async def _fetch_records(self, hardware: str, device_uuid: str):
        """返回记录列表；失败抛异常，由调用者按音箱独立退避。"""
        records = await asyncio.wait_for(
            self.mina.conversation(hardware, device_uuid, limit=2, strict=True),
            timeout=2.0,
        )
        if not isinstance(records, list):
            raise ConversationError("conversation records is not a list")
        return records

    async def _wait_for_request_slot(self) -> bool:
        """取得一次请求许可；返回 True 表示这是429恢复后的单台探测。

        普通节拍在锁内预约时间、锁外等待；429冷却期间任何请求都不能发出。
        冷却结束后只允许一个探测在途，其余协程等探测结果，避免同时重试。
        """
        reserved_due: float | None = None
        while True:
            if reserved_due is not None:
                now = time.monotonic()
                if now < reserved_due:
                    await asyncio.sleep(reserved_due - now)
                    continue
                # 预约已到点。若等待期间出现429，丢弃这次预约，重新排队。
                if self._recovering or now < self._rate_limit_until:
                    reserved_due = None
                    continue
                return False
            wait_for: asyncio.Event | None = None
            sleep_for = 0.0
            async with self._pace_lock:
                now = time.monotonic()
                if now < self._rate_limit_until:
                    sleep_for = self._rate_limit_until - now
                elif self._recovering:
                    if self._recovery_probe_inflight:
                        wait_for = self._recovery_event
                    elif now < self._next_request_at:
                        sleep_for = self._next_request_at - now
                    else:
                        self._recovery_probe_inflight = True
                        self._recovery_event.clear()
                        return True
                else:
                    due = max(now, self._next_request_at)
                    self._next_request_at = due + self._request_spacing
                    if due <= now:
                        return False
                    reserved_due = due
            if wait_for is not None:
                await wait_for.wait()
            elif sleep_for > 0:
                await asyncio.sleep(sleep_for)
            # 醒后重新检查：等待期间可能已有别的监听源收到429并把冷却后移。

    async def _enter_rate_limit(self, err: Exception | None) -> tuple[float, int]:
        """HTTP 429 后冻结账号下全部轮询；同一波并发429只计一次冷却级别。"""
        async with self._pace_lock:
            now = time.monotonic()
            if now >= self._rate_limit_until:
                self._rate_limit_strikes = min(self._rate_limit_strikes + 1, 3)
            cooldown = min(
                RATE_LIMIT_COOLDOWN_MAX,
                RATE_LIMIT_COOLDOWN_MIN * (2 ** (self._rate_limit_strikes - 1)),
            )
            retry_after = getattr(err, "retry_after", None)
            if isinstance(retry_after, (int, float)) and retry_after > 0:
                cooldown = max(cooldown, min(RETRY_AFTER_MAX, float(retry_after)))
            self._rate_limit_until = max(self._rate_limit_until, now + cooldown)
            self._next_request_at = max(self._next_request_at, self._rate_limit_until)
            self._recovering = True
            self._recovery_probe_inflight = False
            self._recovery_event.clear()
            self._healthy_since = None
            self._low_water_active = False
            # 429 说明桶已空。恢复探测成功后也先以最低档爬行，确认全部回满再提速。
            self._pressure_mode = True
            self._pressure_budget = min(
                RATE_LIMIT_RECOVERY_BUDGET_PER_SECOND,
                POLL_PRESSURE_BUDGET_PER_SECOND,
            )
            self._pressure_healthy_since = None
            self._speaker_remaining = {
                str(spk["uuid"]): None for spk in self.receivers
            }
            self._update_request_spacing()
            return self._rate_limit_until - now, self._rate_limit_strikes

    async def _release_recovery_probe(self) -> None:
        """探测遇到非429错误时释放名额，让下一台稍后继续单台探测。"""
        async with self._pace_lock:
            if self._recovering and self._recovery_probe_inflight:
                self._recovery_probe_inflight = False
                self._recovery_event.set()
                self._next_request_at = max(
                    self._next_request_at,
                    time.monotonic() + RECOVERY_PROBE_RETRY_DELAY,
                )

    async def _note_poll_success(
        self, was_probe: bool, remaining: int | None,
        speaker_key: str | None = None,
    ) -> None:
        """记录成功和该台剩余配额；压力档只降不升，全部回满并稳定才恢复。"""
        async with self._pace_lock:
            now = time.monotonic()
            if speaker_key is None and len(self._speaker_remaining) == 1:
                speaker_key = next(iter(self._speaker_remaining))
            if speaker_key in self._speaker_remaining:
                self._speaker_remaining[speaker_key] = remaining
            if was_probe and self._recovering:
                self._recovering = False
                self._recovery_probe_inflight = False
                self._healthy_since = now
                self._next_request_at = max(
                    self._next_request_at, now + self._request_spacing
                )
                self._recovery_event.set()
            elif self._rate_limit_strikes:
                if self._healthy_since is None:
                    self._healthy_since = now
                elif now - self._healthy_since >= RATE_LIMIT_HEALTHY_SECONDS:
                    self._rate_limit_strikes = 0
                    self._healthy_since = None
            if remaining is None:
                if self._pressure_mode:
                    self._pressure_healthy_since = None
                return
            if not self._pressure_mode:
                if remaining > RATE_LIMIT_PRESSURE_WATER:
                    return
                self._pressure_mode = True
                self._pressure_healthy_since = None
                self._pressure_budget = self._pressure_budget_for(remaining)
                self._update_request_spacing()
                self._next_request_at = max(
                    self._next_request_at, now + self._request_spacing
                )
                _LOGGER.warning(
                    "小米剩余配额降到%d，轮询主动降到合计%.2f次/秒；"
                    "保留余量给真实语音",
                    remaining, self._effective_budget(),
                )
            else:
                if remaining <= RATE_LIMIT_PRESSURE_WATER:
                    wanted = self._pressure_budget_for(remaining)
                    if wanted < self._pressure_budget - 1e-9:
                        self._pressure_budget = wanted
                        self._update_request_spacing()
                        _LOGGER.warning(
                            "小米剩余配额仍偏低（%d），轮询进一步降到合计"
                            "%.2f次/秒；保留余量给真实语音",
                            remaining, self._effective_budget(),
                        )
                    self._pressure_healthy_since = None
                    self._next_request_at = max(
                        self._next_request_at, now + self._request_spacing
                    )
                else:
                    all_high = bool(self._speaker_remaining) and all(
                        value is not None
                        and value >= RATE_LIMIT_PRESSURE_RECOVER_WATER
                        for value in self._speaker_remaining.values()
                    )
                    if all_high:
                        if self._pressure_healthy_since is None:
                            self._pressure_healthy_since = now
                        elif (
                            now - self._pressure_healthy_since
                            >= RATE_LIMIT_PRESSURE_RECOVER_SECONDS
                        ):
                            self._pressure_mode = False
                            self._pressure_healthy_since = None
                            self._pressure_budget = POLL_PRESSURE_BUDGET_PER_SECOND
                            self._update_request_spacing()
                            self._next_request_at = min(
                                self._next_request_at, now + self._request_spacing
                            )
                            _LOGGER.info(
                                "小米剩余配额已稳定（%d），轮询恢复至 %.1f 次/秒",
                                remaining, POLL_BUDGET_PER_SECOND,
                            )
                    else:
                        self._pressure_healthy_since = None
            if remaining <= RATE_LIMIT_LOW_WATER:
                self._next_request_at = max(
                    self._next_request_at, now + RATE_LIMIT_SOFT_PAUSE
                )
                if not self._low_water_active:
                    self._low_water_active = True
                    _LOGGER.warning(
                        "小米剩余配额偏低（%d），主动让出 %.0fs；当前预算 %.1f 次/秒",
                        remaining, RATE_LIMIT_SOFT_PAUSE, self._effective_budget(),
                    )
            elif self._low_water_active:
                self._low_water_active = False
                _LOGGER.info("小米剩余配额已恢复（%d）", remaining)
            if self._pressure_mode:
                _LOGGER.debug(
                    "配额读数 [%s] 剩余=%s；压力档合计 %.2f 次/秒",
                    speaker_key, remaining, self._effective_budget(),
                )

    def _failure_delay(self, failures: int, err: Exception | None) -> float:
        """指数退避封顶；若云端显式要求 Retry-After，则尊重它。"""
        backoff = min(
            BACKOFF_MAX, BACKOFF_MIN * (2 ** min(max(failures - 1, 0), 6))
        )
        delay = max(self.interval, backoff)
        retry_after = getattr(err, "retry_after", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            delay = max(delay, min(RETRY_AFTER_MAX, float(retry_after)))
        elif getattr(err, "status", None) == 429:
            # 单台短暂退避，不冻结其它音箱；保留正常轮询的响应速度。
            delay = max(delay, 1.0)
        return delay

    async def _poll(self, spk: dict, slot: int = 0) -> None:
        hardware = spk.get("hw") or ""
        device_uuid = spk["uuid"]
        primed = False
        delay = 0.0
        while not self._stopping:
            if delay > 0:
                await asyncio.sleep(delay)
            if self._stopping:
                return
            was_probe = await self._wait_for_request_slot()
            if self._stopping:
                return

            records = None
            error: Exception | None = None
            try:
                records = await self._fetch_records(hardware, device_uuid)
            except asyncio.CancelledError:
                if was_probe and self._recovering and self._recovery_probe_inflight:
                    self._recovery_probe_inflight = False
                    self._recovery_event.set()
                raise
            except Exception as err:  # noqa: BLE001
                error = err
                _LOGGER.debug("启动/轮询失败 device=%s: %s", device_uuid, err)

            if error is not None or records is None:
                failures = self._poll_failures.get(device_uuid, 0) + 1
                self._poll_failures[device_uuid] = failures
                if getattr(error, "status", None) == 429:
                    delay = 0.0
                    pause, strikes = await self._enter_rate_limit(error)
                    _LOGGER.warning(
                        "[%s] 触发小米限流（HTTP 429），全账号 %d 台暂停轮询 %.0fs"
                        "（第 %d 次冷却）；安静结束后先只探测一台",
                        spk.get("name"), len(self.receivers), pause, strikes,
                    )
                    continue
                delay = self._failure_delay(failures, error)
                if was_probe:
                    await self._release_recovery_probe()
                if failures == 1 or failures % 10 == 0:
                    detail = str(error) if error is not None else "未读到记录"
                    _LOGGER.warning(
                        "[%s] 轮询失败（%s），%.1fs 后只重试这台（连续第 %d 次）",
                        spk.get("name"), detail, delay, failures,
                    )
                continue

            previous_failures = self._poll_failures.get(device_uuid, 0)
            self._poll_failures[device_uuid] = 0
            await self._note_poll_success(
                was_probe, getattr(records, "rate_remaining", None), device_uuid
            )
            if previous_failures:
                _LOGGER.info(
                    "[%s] 轮询已恢复（此前连续失败 %d 次）",
                    spk.get("name"), previous_failures,
                )
            delay = self.interval

            if not primed:
                # 第一次成功读取只建立基线：把当时已有的历史全部记为已见，
                # 不调用处理/执行；此后出现的新记录才允许触发动作。
                primed = True
                for rec in records:
                    if isinstance(rec, dict):
                        self._remember(device_uuid, self._record_id(rec))
                _LOGGER.info(
                    "[%s] 启动基线已建立：跳过已有历史 %d 条，只处理之后的新指令",
                    spk.get("name"), len(records),
                )
            else:
                for rec in records:
                    if not isinstance(rec, dict):
                        continue
                    rid = self._record_id(rec)
                    if rid in self.seen.setdefault(device_uuid, set()):
                        continue
                    self._remember(device_uuid, rid)
                    if self._is_stale(rec):
                        _LOGGER.info(
                            "[%s] 忽略启动前遗留记录：%s",
                            spk.get("name"), str(rec.get("query") or "")[:80],
                        )
                        continue
                    self._schedule(self._handle(spk, rec))

    # ---------------------------------------------------------------- 处理
    async def _handle(self, spk: dict, rec: dict) -> None:
        text = (rec.get("query") or "").strip()
        if not text:
            return
        self.counters["heard"] += 1
        self.last_text = text
        self.notify()

        lat = time.time() - (rec.get("time", 0) / 1000.0 if rec.get("time") else time.time())
        _LOGGER.debug("[%s] 收到：%s (lag=%.2fs)", spk.get("name"), text, lat)

        mode = normalize_mode(self.mode)
        silent = mode == MODE_SILENT
        takeover = mode in (MODE_ALL, MODE_SILENT) or (
            mode == MODE_SELECT and self.matcher.prefilter(text)
        )
        if not takeover:
            kind, payload = self.matcher.route(text)
            _LOGGER.debug("[%s] 不接管：%s -> %s", mode, text, kind)
            return

        gen = self.speaker.new_generation()
        target = self._reply_speaker(spk)
        # 收到就掐：小爱通常在 1 秒内起播。保留这个抢跑任务，回话时直接复用，
        # 不再在动作执行完后再发一遍 stop。
        preempt = self._schedule(self.speaker.arrival(target))

        kind, payload = self.matcher.route(text)
        if kind == "say":
            if not silent:
                await self._say(target, payload, preempt=preempt)
            self._schedule(self.speaker.after(target, gen))
            return

        if kind == "action":
            dev, on, reply = payload
            watcher = self._schedule(self.speaker.during(target, gen))
            warn = await self._turn(dev, on)
            watcher.cancel()
            if warn:
                reply = warn
            else:
                self.counters["acted"] += 1
            if not silent:
                await self._say(target, reply, preempt=preempt)
            else:
                _LOGGER.debug("[silent] 已执行：%s -> %s", text, reply)
            self._schedule(self.speaker.after(target, gen))
            return

        # 本地判不了 → 交给 HA 自己的意图引擎当裁判
        speech = await self._ask_home_assistant(text)
        if speech:
            if not silent:
                await self._say(target, speech, preempt=preempt)
            else:
                _LOGGER.debug("[silent] HA 已处理（不回话）：%s", text)
            self._schedule(self.speaker.after(target, gen))
            return

        if silent:
            # 静默接管：保持安静，不补任何 TTS；只让看门狗压住小爱的原生回答。
            self._schedule(self.speaker.after(target, gen))
            return

        if self.mode == MODE_ALL:
            # 全接管：不管小爱原来怎么答，都由我们收口，绝不沉默
            await self._say(target, "这个指令我还不认识。", preempt=preempt)
            self._schedule(self.speaker.after(target, gen))
            return

        # 选择接管：我们掐了却没有下文 → 用小爱自己的原答案补上，避免"哑巴执行"
        answer = self._answer_text(rec)
        if answer:
            await self._say(target, answer, preempt=preempt)
        else:
            _LOGGER.warning(
                "掐断了小爱但没有可回的话（HA 没给意图结果，记录里也没有原生答案）：%s",
                text,
            )

    # ---------------------------------------------------------------- 执行
    @staticmethod
    def _answer_text(rec: dict) -> str:
        """小爱的原生回答：可能是纯字符串，也可能是 {"tts": ...} 之类的结构。"""
        answers = rec.get("answers") or []
        if not answers:
            return ""
        first = answers[0]
        if isinstance(first, dict):
            for key in ("tts", "text", "answer", "content"):
                value = first.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return ""
        text = str(first).strip()
        return text if 0 < len(text) <= 80 else ""

    def _reply_speaker(self, spk: dict) -> dict:
        # 配置里存的是 MiNA 的 uuid；同时兼容老条目可能存过的数字 miot did。
        return find_speaker_by_id(self.speakers, self.reply_did) or spk

    async def _say(self, spk: dict, text: str, *, preempt=None) -> None:
        if not text:
            return
        ok = await self.speaker.say(spk, text, preempt=preempt)
        if ok:
            self.counters["spoke"] += 1
            self.notify()

    async def _state(self, entity_id: str):
        state = self.hass.states.get(entity_id)
        return None if state is None else state.state

    async def _wait_state(self, entity_id: str, expected: str, timeout: float):
        """短间隔确认目标状态；一旦到位立即返回，不再固定等满 0.5 秒。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            current = await self._state(entity_id)
            if current == expected:
                return current
            remaining = deadline - loop.time()
            if remaining <= 0:
                return current
            await asyncio.sleep(min(VERIFY_POLL_INTERVAL, remaining))

    async def _turn(self, dev: dict, on: bool) -> str | None:
        """执行开关；成功返回 None，没生效返回一句实话。"""
        entity_id = dev["entity"]
        domain = dev["domain"]
        name = dev.get("name") or entity_id
        service = ("open_cover" if on else "close_cover") if domain == "cover" else (
            "turn_on" if on else "turn_off"
        )
        before = await self._state(entity_id)
        if before in UNAVAILABLE:
            await asyncio.sleep(0.6)
            before = await self._state(entity_id)
        if before in UNAVAILABLE:
            return "现在连不上%s，蓝牙没有信号。" % name
        try:
            await self.hass.services.async_call(
                domain, service, {"entity_id": entity_id}, blocking=True
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("调用 %s.%s 失败：%s", domain, service, err)
            return "执行失败了。"
        started = time.monotonic()
        expect = ("open", "closed") if domain == "cover" else ("on", "off")
        after = await self._wait_state(entity_id, expect[0] if on else expect[1], VERIFY_WAIT)
        _LOGGER.debug(
            "动作确认：%s 期望 %s，实际 %s（服务返回后 %.0fms）",
            entity_id, expect[0] if on else expect[1], after,
            (time.monotonic() - started) * 1000,
        )
        if after in UNAVAILABLE:
            return "%s没连上，这次没执行成功。" % name
        if after != (expect[0] if on else expect[1]):
            return "%s现在还不确定，状态没有变过来。" % name
        return None

    async def _ask_home_assistant(self, text: str) -> str:
        try:
            from homeassistant.components import conversation
        except ImportError:
            return ""
        try:
            result = await asyncio.wait_for(
                conversation.async_converse(
                    self.hass, text, None, context=Context(), language="zh-CN"
                ),
                timeout=8.0,
            )
        except (asyncio.TimeoutError, Exception) as err:  # noqa: BLE001
            _LOGGER.warning("HA 意图调用失败：%s", err)
            return ""
        response = result.response
        # 不限于 action_done：HA 的追问、拒绝、查询答案都由它自己给文案，我们照念
        speech = ((response.speech or {}).get("plain") or {}).get("speech") or ""
        speech = speech.strip()
        if speech:
            _LOGGER.debug(
                "HA 意图结果 %s -> %s", response.response_type, speech
            )
            return speech
        return ""
