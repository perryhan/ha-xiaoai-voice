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
)
from .matcher import Matcher
from .speaker import Speaker
from .xiaomi.api import MinaClient, MiotClient

_LOGGER = logging.getLogger(__name__)

VERIFY_WAIT = 0.5
UNAVAILABLE = ("unavailable", "unknown", None)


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
    ) -> None:
        self.hass = hass
        self.mina = mina
        self.miot = miot
        self.speakers = speakers
        self.mode = normalize_mode(mode)
        self.interval = interval
        self.reply_did = reply_did
        self.matcher = Matcher(hass)
        self.speaker = Speaker(hass, mina, miot)
        self.seen: dict[str, set] = {s["uuid"]: set() for s in speakers}
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self.counters = {"heard": 0, "acted": 0, "spoke": 0}
        self.last_text = ""
        self.listeners: list = []

    # ---------------------------------------------------------------- 生命周期
    async def async_start(self) -> None:
        for spk in self.speakers:
            self._tasks.append(self.hass.async_create_background_task(
                self._poll(spk), name="xiaoai_voice_poll_%s" % spk["name"], eager_start=False
            ))
        _LOGGER.info(
            "小爱语音桥启动：%d 台音箱，模式 %s，间隔 %.2fs",
            len(self.speakers), self.mode, self.interval,
        )

    async def async_stop(self) -> None:
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()

    def notify(self) -> None:
        for cb in list(self.listeners):
            cb()

    # ---------------------------------------------------------------- 轮询
    async def _poll(self, spk: dict) -> None:
        hardware = spk.get("hw") or ""
        while not self._stopping:
            started = time.monotonic()
            try:
                records = await asyncio.wait_for(
                    self.mina.conversation(hardware, spk["uuid"], limit=2), timeout=2.0
                )
            except asyncio.TimeoutError:
                records = []
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("轮询失败 %s: %s", spk.get("name"), err)
                records = []
            for rec in records:
                rid = rec.get("requestId") or rec.get("time")
                if rid in self.seen[spk["uuid"]]:
                    continue
                self.seen[spk["uuid"]].add(rid)
                if len(self.seen[spk["uuid"]]) > 200:
                    self.seen[spk["uuid"]] = set(list(self.seen[spk["uuid"]])[-100:])
                self.hass.async_create_task(self._handle(spk, rec))
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.02, self.interval - elapsed))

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
        self.hass.async_create_task(self.speaker.arrival(target))

        kind, payload = self.matcher.route(text)
        if kind == "say":
            if not silent:
                await self._say(target, payload)
            self.hass.async_create_task(self.speaker.after(target, gen))
            return

        if kind == "action":
            dev, on, reply = payload
            watcher = self.hass.async_create_task(self.speaker.during(target, gen))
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
            self.hass.async_create_task(self.speaker.after(target, gen))
            return

        # 本地判不了 → 交给 HA 自己的意图引擎当裁判
        speech = await self._ask_home_assistant(text)
        if speech:
            if not silent:
                await self._say(target, speech)
            else:
                _LOGGER.debug("[silent] HA 已处理（不回话）：%s", text)
            self.hass.async_create_task(self.speaker.after(target, gen))
            return

        if silent:
            # 静默接管：保持安静，不补任何 TTS；只让看门狗压住小爱的原生回答。
            self.hass.async_create_task(self.speaker.after(target, gen))
            return

        if self.mode == MODE_ALL:
            # 全接管：不管小爱原来怎么答，都由我们收口，绝不沉默
            await self._say(target, "这个指令我还不认识。")
            self.hass.async_create_task(self.speaker.after(target, gen))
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
