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
    find_speaker_by_id,
    normalize_mode,
    resolve_receive_uuids,
)
from .matcher import Matcher
from .speaker import Speaker
from .xiaomi.api import MinaClient, MiotClient

_LOGGER = logging.getLogger(__name__)

VERIFY_WAIT = 0.5
UNAVAILABLE = ("unavailable", "unknown", None)
# 启动时先读一次历史建立基线；时间戳早于启动时刻太多的迟到记录也不再执行。
# 宁可漏掉重启瞬间的一条指令，也绝不把已经执行过的旧指令再执行一遍。
STARTUP_SKEW_MS = 2000
MAX_SEEN = 200
# 所有音箱合计的轮询预算（次/秒）。逐台轮询时不能因为音箱多就把云端请求成倍放大。
POLL_BUDGET_PER_SECOND = 10.0
# 读取失败（超时、5xx、HTTP 429 限流）时指数退避，恢复成功后回到正常间隔。
# 退避和预算由所有监听音箱共享：失败时只放行一次探测，不能各台音箱各自重试。
BACKOFF_MIN = 0.5
BACKOFF_MAX = 30.0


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
        self._tasks: list[asyncio.Task] = []
        self._inflight: set[asyncio.Task] = set()
        self._stopping = False
        self._poll_cond = asyncio.Condition()
        self._poll_turn = 0
        self._poll_failures = 0
        self._next_poll_at = 0.0
        self.started_ms = int(time.time() * 1000)
        self.counters = {"heard": 0, "acted": 0, "spoke": 0}
        self.last_text = ""
        self.listeners: list = []

    # ---------------------------------------------------------------- 生命周期
    async def async_start(self) -> None:
        for slot, spk in enumerate(self.receivers):
            self._tasks.append(self.hass.async_create_background_task(
                self._poll(spk, slot), name="xiaoai_voice_poll_%s" % spk["name"], eager_start=False
            ))
        _LOGGER.info(
            "小爱语音桥启动：监听 %d/%d 台音箱，模式 %s，间隔 %.2fs",
            len(self.receivers), len(self.speakers), self.mode, self.interval,
        )

    async def async_stop(self) -> None:
        self._stopping = True
        pending = list(self._tasks) + list(self._inflight)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._inflight.clear()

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
        """返回记录列表；失败返回 None。只有成功读到（包括空列表）才算基线就绪。"""
        try:
            records = await asyncio.wait_for(
                self.mina.conversation(
                    hardware, device_uuid, limit=2, strict=True
                ),
                timeout=2.0,
            )
            if not isinstance(records, list):
                raise RuntimeError("conversation records is not a list")
            return records
        except asyncio.TimeoutError:
            _LOGGER.debug("启动/轮询超时 device=%s", device_uuid)
            return None
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("启动/轮询失败 device=%s: %s", device_uuid, err)
            return None

    async def _poll(self, spk: dict, slot: int = 0) -> None:
        hardware = spk.get("hw") or ""
        device_uuid = spk["uuid"]
        primed = False
        # 所有监听音箱共享约 10 次/秒的请求预算和同一份失败退避状态。
        # 正常时按 slot 轮流放行；失败后只允许一个探测请求，其余协程也一起等待。
        # v0.4.6 的退避放在单个协程里，轮转到另一台就把计数清零，仍会持续打满云端。
        count = len(self.receivers)
        poll_gap = max(self.interval, count / POLL_BUDGET_PER_SECOND)
        # poll_gap 是同一台音箱两次读取的间隔；整个监听池任意两次请求的间隔还要除以台数。
        # 例如 3 台、每台间隔 0.3s，共享后全局约每 0.1s 放行一次，总预算仍为 10 次/秒。
        normal_spacing = poll_gap / count
        while not self._stopping:
            async with self._poll_cond:
                while not self._stopping:
                    due = self._next_poll_at - time.monotonic()
                    if self._poll_turn % count != slot:
                        await self._poll_cond.wait()
                    elif due > 0:
                        try:
                            await asyncio.wait_for(self._poll_cond.wait(), timeout=due)
                        except asyncio.TimeoutError:
                            pass
                    else:
                        break
                if self._stopping:
                    return
                try:
                    records = await self._fetch_records(hardware, device_uuid)
                except BaseException:
                    # 即使该探测被取消，也要把下一次机会交给下一台，不能让其他等待者卡死。
                    self._poll_turn = (slot + 1) % count
                    self._poll_cond.notify_all()
                    raise
                finished = time.monotonic()
                if records is None:
                    self._poll_failures += 1
                    backoff = min(
                        BACKOFF_MAX,
                        BACKOFF_MIN * (2 ** min(self._poll_failures - 1, 6)),
                    )
                    delay = max(poll_gap, backoff)
                    self._next_poll_at = finished + delay
                    if self._poll_failures == 1 or self._poll_failures % 10 == 0:
                        _LOGGER.warning(
                            "[%s] 暂时读不到对话记录，%.1fs 后重试（连续第 %d 次）",
                            spk.get("name"), delay, self._poll_failures,
                        )
                else:
                    if self._poll_failures:
                        _LOGGER.info(
                            "[%s] 轮询已恢复（此前连续失败 %d 次）",
                            spk.get("name"), self._poll_failures,
                        )
                    self._poll_failures = 0
                    self._next_poll_at = finished + normal_spacing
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
                self._poll_turn = (slot + 1) % count
                self._poll_cond.notify_all()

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
        # 收到就掐：小爱通常在 1 秒内起播
        self._schedule(self.speaker.arrival(target))

        kind, payload = self.matcher.route(text)
        if kind == "say":
            if not silent:
                await self._say(target, payload)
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
                await self._say(target, reply)
            else:
                _LOGGER.debug("[silent] 已执行：%s -> %s", text, reply)
            self._schedule(self.speaker.after(target, gen))
            return

        # 本地判不了 → 交给 HA 自己的意图引擎当裁判
        speech = await self._ask_home_assistant(text)
        if speech:
            if not silent:
                await self._say(target, speech)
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
            await self._say(target, "这个指令我还不认识。")
            self._schedule(self.speaker.after(target, gen))
            return

        # 选择接管：我们掐了却没有下文 → 用小爱自己的原答案补上，避免"哑巴执行"
        answer = self._answer_text(rec)
        if answer:
            await self._say(target, answer)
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

    async def _say(self, spk: dict, text: str) -> None:
        if not text:
            return
        ok = await self.speaker.say(spk, text)
        if ok:
            self.counters["spoke"] += 1
            self.notify()

    async def _state(self, entity_id: str):
        state = self.hass.states.get(entity_id)
        return None if state is None else state.state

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
        await asyncio.sleep(VERIFY_WAIT)
        after = await self._state(entity_id)
        if after in UNAVAILABLE:
            return "%s没连上，这次没执行成功。" % name
        expect = ("open", "closed") if domain == "cover" else ("on", "off")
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
