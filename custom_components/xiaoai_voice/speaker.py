"""让音箱说话、并掐掉小爱自己的回答。

云端只有"被接受/被拒绝"两种回执，真正的播放状态要用 player_get_play_status 去看：
status = 1 播放中，3 空闲。所以每次发声前后都拿这个当判据。
"""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.core import HomeAssistant

from .const import AFTER_WATCH_SEC, DURING_WATCH_SEC, KILL_VARIANTS, REPLY_GUARD_SEC, TOKEN_REFRESH_AGE  # noqa: F401
from .xiaomi.api import MinaClient, MiotClient, XiaoaiAuthError

_LOGGER = logging.getLogger(__name__)

# MiOT Play Text 在不同硬件上属于不同的智能音箱服务。旧版把所有型号都写死成
# Sound Pro 的 7/3；Play 增强版实际在服务 5，云端会受理但设备拒绝执行。
_PLAY_TEXT_ACTIONS: dict[str, tuple[int, int]] = {
    "L05C": (5, 3),
    "L17A": (7, 3),
}
_DEFAULT_PLAY_TEXT_ACTION = (7, 3)


def play_text_action(hardware: object) -> tuple[int, int]:
    """按硬件型号返回 (siid, aiid)；未知型号保留旧版动作，避免影响已正常的音箱。"""
    model = str(hardware or "").strip().upper().rsplit(".", 1)[-1]
    return _PLAY_TEXT_ACTIONS.get(model, _DEFAULT_PLAY_TEXT_ACTION)


def _miot_play_succeeded(result: object) -> bool:
    """MIoT 外层成功只代表云端受理，还必须检查设备执行结果的内层 code。"""
    if not isinstance(result, dict) or result.get("code") != 0:
        return False
    detail = result.get("result")
    return isinstance(detail, dict) and detail.get("code") == 0


class Speaker:
    def __init__(self, hass: HomeAssistant, mina: MinaClient, miot: MiotClient) -> None:
        self.hass = hass
        self.mina = mina
        self.miot = miot
        # 我们自己说话的时间窗，窗口内的"播放中"是我们自己，不能当成小爱原生回答去掐
        self._speaking_until = 0.0
        self._gen = 0
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- 基础
    def _in_reply_window(self) -> bool:
        return time.monotonic() < self._speaking_until

    async def play_status(self, spk: dict) -> dict | None:
        try:
            return await asyncio.wait_for(self.mina.play_status(spk["uuid"]), timeout=2.0)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            return None

    async def stop(self, spk: dict, *, verify: bool = True) -> bool:
        """掐断当前播放。按"最可能生效"的顺序试，成功一次就停。

        verify=False 用于指令到达后的抢跑：云端受理第一种有效手段就返回，
        不再额外等待 0.12 秒并查询播放状态。这样回话不必为同一次打断
        再付一轮网络往返；需要确认是否真的停住的后台看门狗仍用 verify=True。
        """
        for method, path, message in KILL_VARIANTS:
            started = time.monotonic()
            try:
                data = await asyncio.wait_for(
                    self.mina.ubus(spk["uuid"], method, path, message), timeout=3.0
                )
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                continue
            accepted = (data.get("data") or {}).get("code") == 0
            if not accepted:
                continue
            if not verify:
                _LOGGER.debug(
                    "掐断已受理：%s %s（%.0fms，首轮不等状态回读）",
                    method, message, (time.monotonic() - started) * 1000,
                )
                return True
            # 云端说"收到"不算数，0.12 秒后看状态是否真的离开"播放中"
            await asyncio.sleep(0.12)
            status = await self.play_status(spk)
            if status is None or status.get("status") != 1:
                _LOGGER.debug(
                    "掐断生效：%s %s（%.0fms）",
                    method, message, (time.monotonic() - started) * 1000,
                )
                return True
        _LOGGER.debug("掐断失败：%s 全部不生效", spk.get("name"))
        return False

    async def say(self, spk: dict, text: str, *, preempt=None) -> bool:
        """说话：先掐小爱，再用 MIoT Play Text 发我们的回复。

        preempt 是指令到达时已经启动的抢跑任务。实测 PlayText 会抢占当前音频，
        先发出的 UBUS 掐断即使晚一点才返回，也不会切掉随后开始的回复。因此回话
        只复用这次已发出的抢占，不再等它的网络回执就立即 PlayText；否则设备动作
        明明已经完成，仍要白白等一次云端往返。手动试音没有 preempt，保持原路径。
        """
        text = (text if isinstance(text, str) else str(text or "")).strip()
        if not text:
            return False
        async with self._lock:
            # 在等云端之前就进入自己的回复时间窗，防止后台看门狗把随后
            # 播放的回复误判为小爱的原生回答并掐掉。
            self._speaking_until = time.monotonic() + REPLY_GUARD_SEC + 0.22 * len(text)
            if preempt is not None:
                # 抢占请求已经发出；只负责收走异常，回话关键路径不等它。
                preempt.add_done_callback(self._preempt_done)
            else:
                await self.stop(spk, verify=False)
            ok = False
            did = spk.get("miot")
            if did:
                try:
                    siid, aiid = play_text_action(spk.get("hw"))
                    result = await asyncio.wait_for(
                        self.miot.play_text(str(did), text, siid=siid, aiid=aiid),
                        timeout=8.0,
                    )
                    ok = _miot_play_succeeded(result)
                    _LOGGER.debug(
                        "MIoT PlayText %s 外层 code=%s",
                        spk.get("name"),
                        result.get("code") if isinstance(result, dict) else None,
                    )
                    if not ok:
                        detail = result.get("result") if isinstance(result, dict) else None
                        _LOGGER.warning(
                            "MIoT PlayText 未执行：%s（外层 code=%s，设备 code=%s），改用 UBUS 兜底",
                            spk.get("name"),
                            result.get("code") if isinstance(result, dict) else None,
                            detail.get("code") if isinstance(detail, dict) else None,
                        )
                except XiaoaiAuthError:
                    # 刷新登录本身失败时，回退 TTS 会掩盖“需要重新登录”。
                    # 交给引擎统一停轮询并发起 reauth，而不是继续重试。
                    raise
                except (asyncio.TimeoutError, Exception) as err:  # noqa: BLE001
                    _LOGGER.warning("MIoT 发声失败（%s）", type(err).__name__)
            if not ok:
                # 只有改走 UBUS TTS 时才需要先收束抢占，避免迟到的 stop 把兜底
                # 发声也一起切掉。正常的 MIoT 路径已经先开始播放了。
                if preempt is not None:
                    try:
                        await asyncio.shield(preempt)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    result = await asyncio.wait_for(self.mina.speak(spk["uuid"], text), timeout=8.0)
                    ok = (result.get("data") or {}).get("code") == 0
                    _LOGGER.debug("ubus TTS 兜底 %s 已受理=%s", spk.get("name"), ok)
                except XiaoaiAuthError:
                    raise
                except (asyncio.TimeoutError, Exception) as err:  # noqa: BLE001
                    _LOGGER.warning("ubus 发声失败（%s）", type(err).__name__)
            return ok

    @staticmethod
    def _preempt_done(task: asyncio.Future) -> None:
        """不阻塞回话也要读取抢占结果，避免未取回的任务异常变成警告。"""
        if task.cancelled():
            return
        err = task.exception()
        if err is not None:
            _LOGGER.debug("首轮掐断任务异常（%s）；回话不受影响", type(err).__name__)

    # ---------------------------------------------------------------- 看门狗
    def new_generation(self) -> int:
        """每条新指令换一代，旧的看门狗自动作废。"""
        self._gen += 1
        return self._gen

    async def watch_native(self, spk: dict, gen: int, seconds: float) -> None:
        """盯住"空闲→播放中"的跳变：那是小爱自己在说话，掐掉。

        只掐一次，且必须不在我们自己的回复窗口里。
        """
        deadline = time.monotonic() + seconds
        prev = None
        while time.monotonic() < deadline:
            if gen != self._gen:
                return
            status = await self.play_status(spk)
            if status is None:
                await asyncio.sleep(0.2)
                continue
            value = status.get("status")
            if value == 1 and prev == 3 and not self._in_reply_window():
                _LOGGER.debug("[%s] 抓到小爱原生回答，掐断", spk.get("name"))
                await self.stop(spk)
                return
            prev = value
            await asyncio.sleep(0.2)

    async def arrival(self, spk: dict) -> bool:
        """刚拿到语音记录就抢跑一次——小爱通常在这个时间点起播。

        这里只等云端受理，不阻塞回话去等额外的播放状态查询。
        """
        return await self.stop(spk, verify=False)

    async def during(self, spk: dict, gen: int) -> None:
        """执行动作期间（蓝牙设备可能要几秒）持续盯原生回答。"""
        await self.watch_native(spk, gen, DURING_WATCH_SEC)

    async def after(self, spk: dict, gen: int) -> None:
        """回复播完后还要盯一会儿，抓小爱的残余回答（实测能晚 7~9 秒冒出来）。"""
        await asyncio.sleep(REPLY_GUARD_SEC)
        await self.watch_native(spk, gen, AFTER_WATCH_SEC)
