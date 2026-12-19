"""小爱语音桥的侧边栏控制面板与 WebSocket 命令。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import (
    CONF_MODE,
    CONF_RECEIVE_UUIDS,
    CONF_REPLY_DID,
    DOMAIN,
    NAME,
    speaker_labels,
    speaker_uuid_for_id,
)
from .panel_logic import (
    PanelError,
    build_entry_payload,
    test_phrase,
    validate_panel_settings,
)

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "xiaoai-voice"
PANEL_STATIC_PATH = f"/api/{DOMAIN}/panel.js"
PANEL_WEBCOMPONENT = "xiaoai-voice-panel"
PANEL_JS = Path(__file__).with_name("frontend") / "xiaoai-voice-panel.js"
PANEL_TITLE = NAME
PANEL_ICON = "mdi:account-voice"
_WS_KEY = f"{DOMAIN}_websocket_registered"
_PANEL_KEY = f"{DOMAIN}_panel_registered"


def _load_version() -> str:
    try:
        raw = Path(__file__).with_name("manifest.json").read_text(encoding="utf-8")
        return str(json.loads(raw).get("version") or "")
    except (OSError, ValueError):
        return ""


VERSION = _load_version()


def _is_admin(connection: websocket_api.ActiveConnection) -> bool:
    user = getattr(connection, "user", None)
    return bool(user is not None and getattr(user, "is_admin", False))


def _all_runtimes(hass: HomeAssistant) -> dict[str, Any]:
    data = hass.data.get(DOMAIN)
    if not isinstance(data, dict):
        return {}
    return {
        entry_id: runtime
        for entry_id, runtime in data.items()
        if getattr(runtime, "engine", None) is not None
    }


def _get_runtime(
    hass: HomeAssistant, entry_id: object = None
) -> Any:
    runtimes = _all_runtimes(hass)
    if isinstance(entry_id, str) and entry_id:
        runtime = runtimes.get(entry_id)
    else:
        runtime = next(iter(runtimes.values()), None)
    if runtime is None:
        raise PanelError(
            "not_configured",
            "小爱语音桥尚未加载完成，请稍后刷新或检查集成状态。",
        )
    return runtime


def panel_info(hass: HomeAssistant) -> dict:
    """返回所有已加载条目的面板快照。"""
    entries = [
        build_entry_payload(runtime.entry, runtime, VERSION)
        for runtime in _all_runtimes(hass).values()
    ]
    return {"version": VERSION, "entries": entries}


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/panel_info",
    }
)
@websocket_api.async_response
async def websocket_panel_info(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    connection.send_result(msg["id"], panel_info(hass))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/panel_save",
        vol.Optional("entry_id"): str,
        vol.Required("mode"): str,
        vol.Required("receive_uuids"): [str],
        vol.Required("reply_uuid"): str,
    }
)
@websocket_api.async_response
async def websocket_panel_save(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    if not _is_admin(connection):
        connection.send_error(msg["id"], "unauthorized", "只有管理员可以修改语音桥设置。")
        return
    try:
        runtime = _get_runtime(hass, msg.get("entry_id"))
        mode, receive_uuids, reply_uuid = validate_panel_settings(
            runtime.speakers,
            msg["mode"],
            msg["receive_uuids"],
            msg["reply_uuid"],
        )
        entry = runtime.entry
        updates = {
            CONF_MODE: mode,
            CONF_RECEIVE_UUIDS: receive_uuids,
            CONF_REPLY_DID: reply_uuid,
        }
        changed = any(entry.options.get(key) != value for key, value in updates.items())
        if changed:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, **updates}
            )
            _LOGGER.info(
                "面板设置已保存：模式=%s，监听 %d 台，回话=%s；等待条目重载",
                mode,
                len(receive_uuids),
                reply_uuid,
            )
        connection.send_result(
            msg["id"],
            {"saved": True, "changed": changed, "entry_id": entry.entry_id},
        )
    except PanelError as err:
        connection.send_error(msg["id"], err.code, err.message)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("保存小爱语音桥面板设置失败")
        connection.send_error(msg["id"], "save_failed", "保存失败，请稍后重试。")


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/test_speaker",
        vol.Optional("entry_id"): str,
        vol.Required("speaker_uuid"): str,
    }
)
@websocket_api.async_response
async def websocket_test_speaker(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    if not _is_admin(connection):
        connection.send_error(msg["id"], "unauthorized", "只有管理员可以操作试音。")
        return
    try:
        runtime = _get_runtime(hass, msg.get("entry_id"))
        uuid = speaker_uuid_for_id(runtime.speakers, msg["speaker_uuid"])
        if not uuid:
            raise PanelError("speaker_not_found", "找不到这台在线音箱，请刷新后重试。")
        index = next(
            i for i, item in enumerate(runtime.speakers) if item.get("uuid") == uuid
        )
        label = speaker_labels(runtime.speakers)[index]
        speaker = runtime.speakers[index]
        phrase = test_phrase(label)
        ok = False
        try:
            ok = bool(await runtime.engine.speaker.say(speaker, phrase))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("给 %s 发试音失败：%s", label, err)
        if not ok:
            connection.send_result(
                msg["id"],
                {
                    "ok": False,
                    "speaker_uuid": uuid,
                    "label": label,
                    "message": "这台音箱没有成功发声，请稍后重试。",
                },
            )
            return
        _LOGGER.info("面板逐台试音已发送：%s", label)
        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "speaker_uuid": uuid,
                "label": label,
                "message": "试音语音已发给这台音箱，请留意它发声。",
            },
        )
    except PanelError as err:
        # 音箱掉线属于可恢复的业务失败；仍用 result 返回，面板能直接展示原因。
        connection.send_result(
            msg["id"],
            {
                "ok": False,
                "speaker_uuid": msg.get("speaker_uuid", ""),
                "message": err.message,
                "code": err.code,
            },
        )
    except Exception:  # noqa: BLE001
        _LOGGER.exception("小爱语音桥逐台试音失败")
        connection.send_result(
            msg["id"],
            {"ok": False, "message": "试音失败，请检查集成状态后重试。"},
        )


def async_register_websocket(hass: HomeAssistant) -> None:
    """注册面板命令；HA 不要求把 websocket_api 写进 manifest 依赖。"""
    if hass.data.get(_WS_KEY):
        return
    for command in (
        websocket_panel_info,
        websocket_panel_save,
        websocket_test_speaker,
    ):
        websocket_api.async_register_command(hass, command)
    hass.data[_WS_KEY] = True


async def async_register_panel(hass: HomeAssistant) -> None:
    """挂载脚本并添加侧边栏入口；每次 HA 进程只注册一次。"""
    if hass.data.get(_PANEL_KEY):
        return
    if not PANEL_JS.is_file():
        raise FileNotFoundError(f"找不到面板脚本：{PANEL_JS}")
    await hass.http.async_register_static_paths(
        [StaticPathConfig(PANEL_STATIC_PATH, str(PANEL_JS), False)]
    )
    await panel_custom.async_register_panel(
        hass,
        webcomponent_name=PANEL_WEBCOMPONENT,
        frontend_url_path=PANEL_URL_PATH,
        module_url=f"{PANEL_STATIC_PATH}?v={VERSION}",
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        require_admin=True,
        embed_iframe=False,
        config={"version": VERSION},
    )
    hass.data[_PANEL_KEY] = True
    _LOGGER.info("小爱语音桥侧边栏面板已注册：%s (%s)", PANEL_TITLE, PANEL_URL_PATH)
