"""v0.8 起只做一次旧版页面退场；新安装绝不自动新建或修改仪表盘。

v0.7.0 曾给首次安装自动建一个单独侧栏页面。现在控件是 Home Assistant
原生实体，用户可直接添加到任何已有/新建仪表盘，无需另一个侧栏页面。
升级后，仅当 v0.7 引导标记指向的页面仍为官方 storage 仪表盘，且其布局
与原始单卡片模板 **逐项相等** 时，才调用官方 ``lovelace/dashboards/update``
把它从侧栏隐藏；不删除页面或布局，不改用户改过的页面、其他页面或 YAML。
成功后在原引导记录加一次性标记，之后用户重新显示该页面也不会再被隐藏。
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_TYPE = "custom:xiaoai-voice-card"
DASHBOARD_TITLE = "语音控制"
DASHBOARD_ICON = "mdi:account-voice"
DASHBOARD_CONFIG: dict[str, Any] = {
    "views": [
        {
            "title": "小爱语音桥",
            "path": "voice",
            "type": "panel",
            "cards": [{"type": CARD_TYPE}],
        }
    ]
}

_UPDATE_COMMAND = "lovelace/dashboards/update"
_MARKER_VERSION = 1
_MARKER_KEY = f"{DOMAIN}.dashboard_bootstrap"
_RETIRED_FIELD = "retired_v080"


class DashboardProvisionError(RuntimeError):
    """读取/更新旧版仪表盘失败。"""


class _CommandReply:
    """只收集命令结果，不对外发送 WebSocket 消息。"""

    def __init__(self) -> None:
        self.result: Any = None
        self.error: tuple[str, str] | None = None

    def send_result(self, _msg_id: int, result: Any = None) -> None:
        self.result = result

    def send_error(self, _msg_id: int, code: str, message: str) -> None:
        self.error = (code, message)


def config_contains_card(config: Any, card_type: str = CARD_TYPE) -> bool:
    """在标准 Lovelace 配置里递归查找语音桥卡片（诊断与旧测试用）。"""
    stack = [config]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if value.get("type") == card_type:
                return True
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def _resolve_update_handler(hass: HomeAssistant) -> Any:
    """取回 Lovelace 已注册且绑定原始集合的官方 update 处理函数。"""
    registry = hass.data.get("websocket_api")
    if not isinstance(registry, dict):
        raise DashboardProvisionError("websocket_api 命令表不可用")
    entry = registry.get(_UPDATE_COMMAND)
    if entry is None:
        raise DashboardProvisionError("Lovelace 尚未注册仪表盘更新命令")
    registered = entry[0] if isinstance(entry, (tuple, list)) else entry
    handler = inspect.unwrap(registered)
    if not inspect.iscoroutinefunction(handler):
        raise DashboardProvisionError("仪表盘更新处理函数不是可等待的协程")
    return handler


def _storage_items(handler: Any) -> dict[str, dict]:
    owner = getattr(handler, "__self__", None)
    collection = getattr(owner, "storage_collection", None)
    data = getattr(collection, "data", None)
    if not isinstance(data, dict):
        raise DashboardProvisionError("Lovelace 仪表盘存储集合不可用")
    return data


def _find_storage_item(handler: Any, url_path: str) -> dict | None:
    for item in _storage_items(handler).values():
        if isinstance(item, dict) and item.get("url_path") == url_path:
            return item
    return None


async def _async_flush_metadata(handler: Any) -> None:
    """立刻落盘侧栏可见性，避免 HA 常规的延迟保存窗口内断电导致反复隐藏。"""
    try:
        owner = getattr(handler, "__self__", None)
        collection = getattr(owner, "storage_collection", None)
        store = getattr(collection, "store", None)
        serialize = getattr(collection, "_data_to_save", None)
        if store is None or not callable(serialize):
            raise DashboardProvisionError("Lovelace 仪表盘存储不可用")
        await store.async_save(serialize())
    except Exception as err:  # noqa: BLE001
        raise DashboardProvisionError(f"立即保存仪表盘侧栏设置失败：{err}") from err


async def _async_hide_in_sidebar(
    hass: HomeAssistant, handler: Any, dashboard_id: str
) -> None:
    reply = _CommandReply()
    message = {
        "id": 1,
        "type": _UPDATE_COMMAND,
        "dashboard_id": dashboard_id,
        "show_in_sidebar": False,
    }
    try:
        await handler(hass, reply, message)
    except Exception as err:  # noqa: BLE001
        raise DashboardProvisionError(str(err) or type(err).__name__) from err
    if reply.error is not None:
        raise DashboardProvisionError(reply.error[1])
    if not isinstance(reply.result, dict) or reply.result.get("show_in_sidebar") is not False:
        raise DashboardProvisionError("仪表盘更新命令未确认已隐藏旧页面")


async def _async_retire(hass: HomeAssistant) -> str:
    store = Store(hass, 1, _MARKER_KEY)
    try:
        raw_marker = await store.async_load()
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("读取语音桥仪表盘引导记录失败，不处理旧页面：%s", err)
        return "reader_failed"
    if not isinstance(raw_marker, dict):
        return "no_legacy_marker"
    url_path = raw_marker.get("url_path")
    if raw_marker.get("bootstrap_version") != _MARKER_VERSION or not isinstance(url_path, str) or not url_path:
        return "no_legacy_marker"
    if raw_marker.get(_RETIRED_FIELD):
        return "already_retired"

    lovelace = hass.data.get(LOVELACE_DATA)
    dashboards = getattr(lovelace, "dashboards", None)
    if not isinstance(dashboards, dict):
        raise DashboardProvisionError("Lovelace 数据尚未加载")
    dashboard = dashboards.get(url_path)
    if dashboard is None:
        return "legacy_page_missing"

    handler = _resolve_update_handler(hass)
    item = _find_storage_item(handler, url_path)
    if item is None:
        # v0.7 的引导只指向它自己建的 storage 页面；不是 storage 条目就不动。
        _LOGGER.warning("v0.7 引导指向的页面 %s 已不是可管理的 storage 仪表盘，保留原样", url_path)
        return "not_storage_dashboard"

    try:
        config = await dashboard.async_load(False)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("旧语音页面 %s 当前无法读取，保留原样：%s", url_path, err)
        return "dashboard_unreadable"
    if config != DASHBOARD_CONFIG:
        _LOGGER.info("旧语音页面 %s 已不是原始模板（可能由用户编辑），保留原样", url_path)
        return "layout_changed"

    dashboard_id = item.get("id")
    if not isinstance(dashboard_id, str) or not dashboard_id:
        raise DashboardProvisionError("找不到旧语音页面的仪表盘 id")
    await _async_hide_in_sidebar(hass, handler, dashboard_id)
    await _async_flush_metadata(handler)

    # 只在官方更新成功后记一次性退场标记；保留原来引导字段便于将来诊断。
    marker = dict(raw_marker)
    marker[_RETIRED_FIELD] = True
    await store.async_save(marker)
    _LOGGER.info(
        "旧版语音控制页面 %s 保持原位并已从侧栏隐藏；今后请用语音桥的原生实体添加磁贴",
        url_path,
    )
    return "retired"


async def async_retire_legacy_dashboard(hass: HomeAssistant) -> str:
    """升级退场入口；任何失败只记日志，绝不阻断已经就绪的语音桥集成。"""
    try:
        return await _async_retire(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception(
            "升级时隐藏旧版语音控制页面失败（不影响语音桥运行；旧页面保持原样，下次启动再试）"
        )
        return "failed"
