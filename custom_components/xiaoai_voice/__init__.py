"""小爱语音桥：把「对小爱说的话」变成 Home Assistant 的动作与回答。

* 扫码登录由 config_flow 完成；
* 这里建立可复用的会话（serviceToken 自动续期）、启动轮询引擎、注册实体；
* 设备叫什么名字全部由 HA 实体注册表决定，本集成不为任何设备定制。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import (
    CONF_DEVICE_ID,
    CONF_INTERVAL,
    CONF_MINA_SAVED,
    CONF_MINA_TOKEN,
    CONF_MIOT_SAVED,
    CONF_MIOT_TOKEN,
    CONF_MODE,
    CONF_PASS_TOKEN,
    CONF_REPLY_DID,
    CONF_RECEIVE_UUIDS,
    CONF_SPEAKERS,
    CONF_SSECURITY,
    CONF_USER_ID,
    DEFAULT_INTERVAL,
    DOMAIN,
    MODE_SELECT,
    TOKEN_REFRESH_AGE,
    normalize_mode,
    resolve_receive_uuids,
    speaker_uuid_for_id,
    sync_speakers_from_devices,
)
from .engine import VoiceEngine
from .control_logic import async_handle_entry_update
from .legacy_entities import async_remove_legacy_entities
from . import panel as voice_panel
from . import services as voice_services
from .xiaomi import api

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "select", "button", "switch"]


def _apply_env_bases() -> None:
    """仅用于自建代理/离线测试：环境变量可覆盖四个接口基址，默认一律走真实小米云。"""
    api.set_bases(
        account=os.environ.get("XIAOAI_ACCOUNT_BASE"),
        mina=os.environ.get("XIAOAI_MINA_BASE"),
        profile=os.environ.get("XIAOAI_PROFILE_BASE"),
        miot=os.environ.get("XIAOAI_MIOT_BASE"),
    )


# 配置流在没有任何条目时就会调用接口，所以这里必须先应用一次
_apply_env_bases()


@dataclass
class XiaoaiRuntime:
    """一次配置条目对应的运行时。"""

    entry: ConfigEntry
    mini: api.MiniSession
    mina: api.MinaClient
    miot: api.MiotClient
    speakers: list[dict] = field(default_factory=list)
    last_seen_ms: int = 0
    engine: VoiceEngine | None = None
    # 上次生效的条目 options；用于区分“只改收音范围”和需要整条重载的设置。
    applied_options: dict = field(default_factory=dict)

    # ---------------- 供实体读取的只读视图 ----------------
    @property
    def listeners(self) -> list:
        return self.engine.listeners if self.engine else []

    @property
    def seen_count(self) -> int:
        return self.engine.counters["heard"] if self.engine else 0

    @property
    def command_count(self) -> int:
        return self.engine.counters["acted"] if self.engine else 0

    @property
    def last_text(self) -> str:
        return self.engine.last_text if self.engine else ""

    async def async_prepare(self) -> None:
        """确保 MiNA / MIoT 两侧 token 可用（主动刷新，避免 24h 后静默失效）。"""
        await self.mini.ensure("micoapi", max_age=TOKEN_REFRESH_AGE)
        await self.mini.ensure("xiaomiio", max_age=TOKEN_REFRESH_AGE)

    async def async_persist_tokens(self, hass: HomeAssistant) -> None:
        """把刷新后的 token 写回条目（不触发重载）。"""
        snap = self.mini.snapshot()
        data = dict(self.entry.data)
        data.update(
            {
                CONF_PASS_TOKEN: snap["pass_token"],
                CONF_SSECURITY: snap["ssecurity"],
                CONF_MINA_TOKEN: snap["mina_token"],
                CONF_MINA_SAVED: snap["mina_saved_at"],
                CONF_MIOT_TOKEN: snap["miot_token"],
                CONF_MIOT_SAVED: snap["miot_saved_at"],
            }
        )
        if data == dict(self.entry.data):
            return
        hass.config_entries.async_update_entry(self.entry, data=data)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    _apply_env_bases()
    # HA 正常不会重复 setup 同一 entry；若外部/测试强制重入，先收掉旧运行时，
    # 避免旧引擎继续轮询，并释放旧条目的 session 清理钩子。
    existing: XiaoaiRuntime | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if existing is not None:
        if existing.engine is not None:
            await existing.engine.async_stop()
        _detach_session(getattr(existing.mini, "session", None))
        hass.data[DOMAIN].pop(entry.entry_id, None)
    session = async_create_clientsession(hass)
    runtime: XiaoaiRuntime | None = None
    platforms_loaded = False
    try:
        mini = api.MiniSession(
            session,
            user_id=entry.data[CONF_USER_ID],
            pass_token=entry.data[CONF_PASS_TOKEN],
            device_id=entry.data[CONF_DEVICE_ID],
            ssecurity=entry.data[CONF_SSECURITY],
            mina_token=entry.data.get(CONF_MINA_TOKEN, ""),
            mina_saved=entry.data.get(CONF_MINA_SAVED, 0),
            miot_token=entry.data.get(CONF_MIOT_TOKEN, ""),
            miot_saved=entry.data.get(CONF_MIOT_SAVED, 0),
        )
        runtime = XiaoaiRuntime(
            entry=entry,
            mini=mini,
            mina=api.MinaClient(mini),
            miot=api.MiotClient(mini),
            speakers=list(entry.data.get(CONF_SPEAKERS) or []),
        )

        try:
            await runtime.async_prepare()
            devices = await runtime.mina.device_list()
        except api.XiaoaiAuthError as err:
            raise ConfigEntryAuthFailed("小米账号登录已失效，请重新登录") from err
        except Exception as err:  # noqa: BLE001
            raise ConfigEntryNotReady("小米账号暂时不可用，请稍后重试") from err

        if not devices:
            raise ConfigEntryNotReady("账号下没有可用的小爱音箱")

        # 旧版按同名+同型号去猜 MIoT did，会让两台同名 Sound Pro 共用同一台。
        # MiNA device_list 自带权威 miotDID：每次加载都对一次，并自动写回旧条目。
        synced, speakers_changed = sync_speakers_from_devices(runtime.speakers, devices)
        data_updates: dict = {}
        if speakers_changed:
            data_updates[CONF_SPEAKERS] = synced
            _LOGGER.info("已按小米设备列表修正 %d 台音箱的 MIoT 发声映射", len(synced))
        raw_reply = entry.data.get(CONF_REPLY_DID) or ""
        canonical_reply = speaker_uuid_for_id(synced, raw_reply)
        if canonical_reply and canonical_reply != raw_reply:
            data_updates[CONF_REPLY_DID] = canonical_reply
        if data_updates:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, **data_updates}
            )
        runtime.speakers = synced

        online = {d.get("deviceID") for d in devices}
        runtime.speakers = [s for s in runtime.speakers if s.get("uuid") in online]
        if not runtime.speakers:
            raise ConfigEntryNotReady("配置的音箱都不在线")

        mode = normalize_mode(
            entry.options.get(CONF_MODE, entry.data.get(CONF_MODE, MODE_SELECT))
        )
        receive_uuids = resolve_receive_uuids(
            runtime.speakers, entry.options.get(CONF_RECEIVE_UUIDS)
        )
        reply_did = speaker_uuid_for_id(
            runtime.speakers,
            entry.options.get(CONF_REPLY_DID)
            or entry.data.get(CONF_REPLY_DID)
            or "",
        ) or str(runtime.speakers[0]["uuid"])
        option_updates: dict = {}
        if entry.options.get(CONF_MODE) != mode:
            option_updates[CONF_MODE] = mode
        if entry.options.get(CONF_RECEIVE_UUIDS) != receive_uuids:
            option_updates[CONF_RECEIVE_UUIDS] = receive_uuids
        if entry.options.get(CONF_REPLY_DID) != reply_did:
            option_updates[CONF_REPLY_DID] = reply_did
        if option_updates:
            # 此时 update listener 还没挂上，写入规范化选项不会触发额外重载。
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, **option_updates}
            )

        await runtime.async_persist_tokens(hass)

        runtime.engine = VoiceEngine(
            hass,
            mina=runtime.mina,
            miot=runtime.miot,
            speakers=runtime.speakers,
            mode=mode,
            interval=float(entry.options.get(CONF_INTERVAL, entry.data.get(CONF_INTERVAL, DEFAULT_INTERVAL))),
            reply_did=reply_did,
            receive_uuids=receive_uuids,
            reauth_callback=lambda: entry.async_start_reauth(hass),
        )
        await runtime.engine.async_start()

        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime
        await voice_services.async_register(hass)
        removed = async_remove_legacy_entities(hass, entry)
        if removed:
            _LOGGER.info("已从实体注册表移除 %d 个旧版停用实体", removed)
        platforms_loaded = True
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        voice_panel.async_register_websocket(hass)
        try:
            await voice_panel.async_register_frontend(hass)
        except Exception:  # noqa: BLE001
            # 卡片脚本或前端注册异常不应拖垮已经就绪的语音轮询/服务。
            _LOGGER.exception("注册小爱语音桥仪表盘卡片失败（语音桥本体仍会继续工作）")
        runtime.applied_options = dict(entry.options)
        entry.async_on_unload(entry.add_update_listener(_async_reload))

        _LOGGER.info(
            "小爱语音桥已加载：%d 台在线，监听 %d 台，回话 %s，模式 %s",
            len(runtime.speakers), len(receive_uuids), reply_did, mode,
        )
        return True
    except BaseException:
        # setup 中途失败（包括 ConfigEntryAuthFailed/NotReady 或任务被取消）时，
        # detach 本配置项的 HA session 清理钩子，并回滚已启动的引擎/已加载平台。
        try:
            if platforms_loaded:
                try:
                    await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
                except BaseException as rollback_err:  # noqa: BLE001
                    _LOGGER.warning(
                        "回滚已加载平台失败（%s）", type(rollback_err).__name__
                    )
            if runtime is not None and runtime.engine is not None:
                try:
                    await runtime.engine.async_stop()
                except BaseException as stop_err:  # noqa: BLE001
                    _LOGGER.warning(
                        "停止语音引擎失败（%s）", type(stop_err).__name__
                    )
        finally:
            hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
            _detach_session(session)
        raise


def _detach_session(session) -> None:
    """释放本条目的 HA session 清理钩子；不要 close 共享 connector。"""
    if session is not None and not getattr(session, "closed", False):
        session.detach()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime: XiaoaiRuntime | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if runtime and runtime.engine:
        await runtime.engine.async_stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if runtime is not None:
            _detach_session(runtime.mini.session)
    return unload_ok


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    runtime: XiaoaiRuntime | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    # 收音开关只影响轮询任务：原地增删这几台协程，不卸载实体平台，这样所有
    # 开关/传感器不会短暂变成 unavailable（界面整组闪灭）；其余设置仍完整重载。
    await async_handle_entry_update(hass, entry, runtime)
