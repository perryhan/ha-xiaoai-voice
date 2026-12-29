"""轮询小爱对话记录，把该管的话交给 HA 对话层并朗读它的回复。

替代原来跑在小主机上的 systemd 桥接（xiaoi-bridge.service）。
桥只负责搬运：是否点名了设备由 Matcher 粗筛，理解、执行、查询和回复
全部由 Home Assistant 的 conversation 完成。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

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
from .xiaomi.api import ConversationError, MinaClient, MiotClient, XiaoaiAuthError

_LOGGER = logging.getLogger(__name__)

# 启动时先读一次历史建立基线；时间戳早于启动时刻太多的迟到记录也不再执行。
# 宁可漏掉重启瞬间的一条指令，也绝不把已经执行过的旧指令再执行一遍。
STARTUP_SKEW_MS = 2000
# 正常轮询下，从云端记录时间到 HA 读到只需约 0.2–0.5 秒。超过这个年龄的
# “新记录”不再当作实时指令执行；尤其要防止 429 冷却结束后补做几分钟前的旧语音。
MAX_COMMAND_AGE_MS = 15000
# 单台音箱两次成功轮询间隔超过这个值，说明经历过长时间冷却或断档。
# 恢复后的首批记录只补记入已见集合，整批不执行（缺时间戳的旧记录也覆盖到）。
MAX_POLL_GAP_SECONDS = 30.0
MAX_SEEN = 200
# 所有音箱合计的轮询上限（次/秒，见 const.py）。共享节拍器只限制总请求量；
# 配额读数、降速与429冷却全部按音箱 uuid 独立保存。生产实测：同一账号三台音箱
# 各自返回不同的 X-Rate-Limit-Remaining，两台长期低配额，一台稳定30–31；
# 429也只由其中一台触发。因此一台额度低或短暂限流，不应拖慢另外两台。
# 普通读取失败仍只让当前这台独立退避（0.5→1→2→4→5 秒封顶），恢复成功后归零。
BACKOFF_MIN = 0.5
BACKOFF_MAX = 5.0
# 云端显式 Retry-After 最多只给 0/1 秒，但实测封禁会持续数分钟；不能按它马上重试。
RETRY_AFTER_MAX = 60.0
# 生产实测首次暂停 180 秒后的单探针仍收到 429；首次改为 300 秒，仍限流则 600 秒封顶。
RATE_LIMIT_COOLDOWN_MIN = 300.0
RATE_LIMIT_COOLDOWN_MAX = 600.0
RATE_LIMIT_HEALTHY_SECONDS = 60.0
# 每台自己的两次成功轮询之间的等待秒数。共享节拍器仍把三台合计压在3次/秒内；
# 正常音箱约每秒一次，低配额的只放慢它自己。数值来自实测：一台回满时约30–31；
# 低配额音箱在每4秒一次的爬行档能逐步回升。429冷却结束后也按这张表自动爬行，
# 不要求所有音箱同时回满，不会把整套系统锁死在最慢档。
NORMAL_POLL_DELAY = 1.0
UNKNOWN_QUOTA_DELAY = 2.0
QUOTA_DELAY_TIERS = ((8, 4.0), (17, 3.0), (27, 2.0))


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
        reauth_callback: Callable[[], None] | None = None,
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
        # 这些状态必须按台隔离：同一账号不同音箱的配额桶互不相同。
        self._rate_limit_strikes: dict[str, int] = {
            str(spk["uuid"]): 0 for spk in self.receivers
        }
        self._healthy_since: dict[str, float | None] = {
            str(spk["uuid"]): None for spk in self.receivers
        }
        self._speaker_remaining: dict[str, int | None] = {
            str(spk["uuid"]): None for spk in self.receivers
        }
        self._last_poll_delay: dict[str, float | None] = {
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
        self._reauth_callback = reauth_callback
        self._reauth_requested = False

    # ---------------------------------------------------------------- 生命周期
    def _speaker_delay_for(self, remaining: int | None) -> float:
        """仅决定这一台下次何时再轮询；缺配额头时保守减半。"""
        if remaining is None:
            return UNKNOWN_QUOTA_DELAY
        for threshold, delay in QUOTA_DELAY_TIERS:
            if remaining <= threshold:
                return delay
        return NORMAL_POLL_DELAY

    def _update_request_spacing(self) -> None:
        count = max(1, len(self.receivers))
        self._request_spacing = max(
            self.interval / count, 1.0 / POLL_BUDGET_PER_SECOND
        )

    def _stop_for_auth_failure(self, err: Exception) -> None:
        """登录失效时停止本引擎所有轮询，并且只触发一次重新登录流程。"""
        _LOGGER.warning(
            "小米登录已失效（%s），停止轮询并请求重新登录", type(err).__name__
        )
        self._stopping = True
        current = asyncio.current_task()
        for task in list(self._tasks.values()) + list(self._inflight):
            if task is not current and not task.done():
                task.cancel()
        if self._reauth_requested:
            return
        self._reauth_requested = True
        callback = self._reauth_callback
        if callback is not None:
            try:
                callback()
            except Exception as callback_err:  # noqa: BLE001
                _LOGGER.warning(
                    "启动重新登录流程失败（%s）", type(callback_err).__name__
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
        """记录是否已过期：启动前的历史或距离现在太久的迟到语音都不执行。"""
        try:
            stamp = float(rec.get("time") or 0)
        except (TypeError, ValueError):
            return False
        if stamp <= 0:
            return False
        if stamp < self.started_ms - STARTUP_SKEW_MS:
            return True
        return stamp < time.time() * 1000.0 - MAX_COMMAND_AGE_MS

    async def _fetch_records(self, hardware: str, device_uuid: str):
        """返回记录列表；失败抛异常，由调用者按音箱独立退避。"""
        records = await asyncio.wait_for(
            self.mina.conversation(hardware, device_uuid, limit=2, strict=True),
            timeout=2.0,
        )
        if not isinstance(records, list):
            raise ConversationError("conversation records is not a list")
        return records

    async def _wait_for_request_slot(self) -> None:
        """只取得全局限速下的一个请求名额；每台的冷却由各自轮询循环等待。"""
        while True:
            async with self._pace_lock:
                now = time.monotonic()
                due = max(now, self._next_request_at)
                if due <= now:
                    self._next_request_at = now + self._request_spacing
                    return
                sleep_for = due - now
            await asyncio.sleep(sleep_for)

    async def _enter_rate_limit(
        self, speaker_key: str, err: Exception | None
    ) -> tuple[float, int]:
        """仅冻结触发 HTTP 429 的这台；重复限流只递增它自己的冷却级别。"""
        async with self._pace_lock:
            now = time.monotonic()
            strikes = min(self._rate_limit_strikes.get(speaker_key, 0) + 1, 3)
            self._rate_limit_strikes[speaker_key] = strikes
            cooldown = min(
                RATE_LIMIT_COOLDOWN_MAX,
                RATE_LIMIT_COOLDOWN_MIN * (2 ** (strikes - 1)),
            )
            retry_after = getattr(err, "retry_after", None)
            if isinstance(retry_after, (int, float)) and retry_after > 0:
                cooldown = max(cooldown, min(RETRY_AFTER_MAX, float(retry_after)))
            self._healthy_since[speaker_key] = None
            self._speaker_remaining[speaker_key] = None
            return cooldown, strikes

    async def _note_poll_success(
        self, remaining: int | None, speaker_key: str,
    ) -> float:
        """记录该台配额并返回它下次轮询的等待秒数；绝不影响其它音箱。"""
        async with self._pace_lock:
            now = time.monotonic()
            if speaker_key in self._speaker_remaining:
                self._speaker_remaining[speaker_key] = remaining
            if self._rate_limit_strikes.get(speaker_key, 0):
                if self._healthy_since.get(speaker_key) is None:
                    self._healthy_since[speaker_key] = now
                elif (
                    now - self._healthy_since[speaker_key]
                    >= RATE_LIMIT_HEALTHY_SECONDS
                ):
                    self._rate_limit_strikes[speaker_key] = 0
                    self._healthy_since[speaker_key] = None
            delay = self._speaker_delay_for(remaining)
            previous = self._last_poll_delay.get(speaker_key)
            self._last_poll_delay[speaker_key] = delay
            if previous is not None and delay > previous + 1e-9:
                _LOGGER.warning(
                    "小米配额读数 [%s] 为%s，仅将该台轮询间隔放慢到 %.1fs；"
                    "其他台不受影响",
                    speaker_key, "未知" if remaining is None else remaining, delay,
                )
            elif previous is not None and delay < previous - 1e-9:
                _LOGGER.info(
                    "小米配额读数 [%s] 回升到%s，仅将该台轮询间隔恢复到 %.1fs",
                    speaker_key, "未知" if remaining is None else remaining, delay,
                )
            _LOGGER.debug(
                "配额读数 [%s] 剩余=%s；该台间隔 %.1fs；全局限速 %.2f 次/秒",
                speaker_key, remaining, delay, POLL_BUDGET_PER_SECOND,
            )
            return delay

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
        last_success_at: float | None = None
        delay = 0.0
        while not self._stopping:
            if delay > 0:
                await asyncio.sleep(delay)
            if self._stopping:
                return
            await self._wait_for_request_slot()
            if self._stopping:
                return

            records = None
            error: Exception | None = None
            try:
                records = await self._fetch_records(hardware, device_uuid)
            except asyncio.CancelledError:
                raise
            except XiaoaiAuthError as err:
                self._stop_for_auth_failure(err)
                return
            except Exception as err:  # noqa: BLE001
                error = err
                _LOGGER.debug(
                    "启动/轮询失败 device=%s（%s）",
                    device_uuid,
                    type(err).__name__,
                )

            if error is not None or records is None:
                failures = self._poll_failures.get(device_uuid, 0) + 1
                self._poll_failures[device_uuid] = failures
                if getattr(error, "status", None) == 429:
                    pause, strikes = await self._enter_rate_limit(
                        device_uuid, error
                    )
                    delay = pause
                    _LOGGER.warning(
                        "[%s] 触发小米限流（HTTP 429），仅本台暂停轮询 %.0fs"
                        "（第 %d 次冷却）；其他台继续正常监听",
                        spk.get("name"), pause, strikes,
                    )
                    continue
                delay = self._failure_delay(failures, error)
                if failures == 1 or failures % 10 == 0:
                    detail = (
                        type(error).__name__
                        if error is not None
                        else "未读到记录"
                    )
                    _LOGGER.warning(
                        "[%s] 轮询失败（%s），%.1fs 后只重试这台（连续第 %d 次）",
                        spk.get("name"), detail, delay, failures,
                    )
                continue

            previous_failures = self._poll_failures.get(device_uuid, 0)
            self._poll_failures[device_uuid] = 0
            success_at = time.monotonic()
            long_gap = (
                primed
                and last_success_at is not None
                and success_at - last_success_at > MAX_POLL_GAP_SECONDS
            )
            delay = await self._note_poll_success(
                getattr(records, "rate_remaining", None), device_uuid
            )
            if previous_failures:
                _LOGGER.info(
                    "[%s] 轮询已恢复（此前连续失败 %d 次）",
                    spk.get("name"), previous_failures,
                )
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
            elif long_gap:
                # 冷却/断档期间主人已经说完的语音不能在恢复后补执行；整批只记已见。
                for rec in records:
                    if isinstance(rec, dict):
                        self._remember(device_uuid, self._record_id(rec))
                _LOGGER.warning(
                    "[%s] 轮询中断 %.0fs 后恢复，跳过断档期间 %d 条记录并重建基线",
                    spk.get("name"), success_at - last_success_at, len(records),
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
                            "[%s] 忽略过期记录（可能是冷却期间的旧语音）",
                            spk.get("name"),
                        )
                        continue
                    self._schedule(self._handle(spk, rec))
            last_success_at = success_at

    # ---------------------------------------------------------------- 处理
    async def _handle(self, spk: dict, rec: dict) -> None:
        text = (rec.get("query") or "").strip()
        if not text:
            return
        self.counters["heard"] += 1
        self.last_text = text
        self.notify()

        lat = time.time() - (rec.get("time", 0) / 1000.0 if rec.get("time") else time.time())
        _LOGGER.debug(
            "[%s] 收到语音指令（%d 字，lag=%.2fs）",
            spk.get("name"),
            len(text),
            lat,
        )

        mode = normalize_mode(self.mode)
        silent = mode == MODE_SILENT

        if mode == MODE_SELECT:
            # 选择性接管：先确认这句话点名了 HA 里真实存在的实体，再问 HA。
            # 在拿到有效回答之前完全不碰音箱；HA 没理解时，原生回答自然继续。
            if not self.matcher.prefilter(text):
                _LOGGER.debug("[%s] 不接管（未点名 HA 实体）", mode)
                return
            speech, response_type = await self._ask_home_assistant(text)
            if not speech:
                _LOGGER.debug(
                    "[%s] HA 未给出有效回复，不打断小爱原生回答", mode
                )
                return
            # HA 已给出可朗读的回复。此时才开始接管：串行停播后再播 HA 的回复。
            gen = self.speaker.new_generation()
            target = self._reply_speaker(spk)
            await self._say(target, speech)
            if response_type == "action_done":
                self.counters["acted"] += 1
            self._schedule(self.speaker.after(target, gen))
            return

        # 全部接管 / 静默接管是主人明确选择的模式：收到就抢占，不等 HA。
        gen = self.speaker.new_generation()
        target = self._reply_speaker(spk)
        preempt = self._schedule(self.speaker.arrival(target))

        # 所有候选话统一交给 HA 对话层；桥内不再解析动作、报时或查电量。
        speech, response_type = await self._ask_home_assistant(text)
        if speech:
            if not silent:
                await self._say(target, speech, preempt=preempt)
            else:
                _LOGGER.debug("[silent] HA 已处理（不回话）")
            if response_type == "action_done":
                self.counters["acted"] += 1
            self._schedule(self.speaker.after(target, gen))
            return

        if silent:
            # 静默接管：保持安静，不补任何 TTS；只让看门狗压住小爱的原生回答。
            self._schedule(self.speaker.after(target, gen))
            return

        if mode == MODE_ALL:
            # 全接管：不管小爱原来怎么答，都由我们收口，绝不沉默
            await self._say(target, "这个指令我还不认识。", preempt=preempt)
            self._schedule(self.speaker.after(target, gen))

    # ---------------------------------------------------------------- 执行
    def _reply_speaker(self, spk: dict) -> dict:
        # 配置里存的是 MiNA 的 uuid；同时兼容老条目可能存过的数字 miot did。
        return find_speaker_by_id(self.speakers, self.reply_did) or spk

    async def _say(self, spk: dict, text: str, *, preempt=None) -> None:
        if not text:
            return
        try:
            ok = await self.speaker.say(spk, text, preempt=preempt)
        except XiaoaiAuthError as err:
            # MIoT 刷新失败或轮询之外的 MiNA 401 都走同一条恢复入口。
            self._stop_for_auth_failure(err)
            return
        if ok:
            self.counters["spoke"] += 1
            self.notify()

    async def _ask_home_assistant(self, text: str) -> tuple[str, str]:
        """交给 HA 对话层；返回 (可朗读回复, 响应类型)。

        HA 自己返回 error 时不把错误文案当成成功回复；上层据此不动音箱，
        让小爱原生回答继续播放。
        """
        try:
            from homeassistant.components import conversation
        except ImportError:
            return "", ""
        try:
            result = await asyncio.wait_for(
                conversation.async_converse(
                    self.hass, text, None, context=Context(), language="zh-CN"
                ),
                timeout=8.0,
            )
        except (asyncio.TimeoutError, Exception) as err:  # noqa: BLE001
            _LOGGER.warning("HA 意图调用失败（%s）", type(err).__name__)
            return "", ""
        response = result.response
        response_type = getattr(response.response_type, "value", response.response_type)
        response_type = str(response_type or "")
        # 不限于 action_done：HA 的追问、拒绝、查询答案都由它自己给文案，我们照念
        speech = ((response.speech or {}).get("plain") or {}).get("speech") or ""
        speech = speech.strip()
        if response_type == "error":
            _LOGGER.debug("HA 未能识别这条语音指令")
            return "", response_type
        if speech:
            _LOGGER.debug("HA 意图结果 %s", response.response_type)
            return speech, response_type
        return "", response_type
