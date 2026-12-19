"""首次安装时，把语音桥卡片放进一个可直接使用的标准仪表盘。

Home Assistant 目前没有“创建仪表盘”的公开服务；官方网页端通过
``lovelace/dashboards/create`` 命令创建。这里复用该命令已绑定的处理函数，
走 HA 自己的校验、存储、侧栏注册与配置保存流程，不直接改写 ``.storage``。

自动创建只尝试一次并持久化标记：
* 已有任何仪表盘包含本卡片：记录已存在，不创建、不改用户布局；
* 首次安装且没有该卡片：创建 ``voice-control``，写入默认卡片配置；
* 同名页面被其他内容占用：换一个带本集成名字的路径，绝不覆盖原页面；
* 用户主动删除自动页面：标记仍在，重启或重载都不会再生成。
"""

from __future__ import annotations

import copy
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
# 顺序固定，第一项沿用已发布版本说明与生产已有页面。三项都含连字符，符合 HA 校验。
DASHBOARD_CANDIDATES: tuple[dict[str, str], ...] = (
    {"url_path": "voice-control", "title": DASHBOARD_TITLE},
    {"url_path": "xiaoai-voice", "title": "小爱语音桥"},
    {"url_path": "xiaoai-voice-control", "title": "小爱语音控制"},
)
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

_CREATE_COMMAND = "lovelace/dashboards/create"
_MARKER_VERSION = 1
_MARKER_KEY = f"{DOMAIN}.dashboard_bootstrap"


class DashboardProvisionError(RuntimeError):
    """自动创建或保存仪表盘失败。"""


class _CommandReply:
    """只收集命令结果，不对外发送 WebSocket 消息。"""

    def __init__(self) -> None:
        self.result: Any = None
        self.error: tuple[str, str] | None = None

    def send_result(self, _msg_id: int, result: Any = None) -> None:
        # 官方删除命令只回传消息 id，不带 result；创建命令才回传条目。
        self.result = result

    def send_error(self, _msg_id: int, code: str, message: str) -> None:
        self.error = (code, message)


def config_contains_card(config: Any, card_type: str = CARD_TYPE) -> bool:
    """在标准 Lovelace 配置里递归查找语音桥卡片。"""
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


def _resolve_create_handler(hass: HomeAssistant) -> Any:
    """取回 Lovelace 已注册且绑定原始集合的 create 处理函数。"""
    registry = hass.data.get("websocket_api")
    if not isinstance(registry, dict):
        raise DashboardProvisionError("websocket_api 命令表不可用")
    entry = registry.get(_CREATE_COMMAND)
    if entry is None:
        raise DashboardProvisionError("Lovelace 尚未注册仪表盘创建命令")
    registered = entry[0] if isinstance(entry, (tuple, list)) else entry
    handler = inspect.unwrap(registered)
    if not inspect.iscoroutinefunction(handler):
        raise DashboardProvisionError("仪表盘创建处理函数不是可等待的协程")
    return handler


async def _async_create_dashboard(
    hass: HomeAssistant, candidate: dict[str, str]
) -> tuple[Any, dict[str, Any]]:
    handler = _resolve_create_handler(hass)
    reply = _CommandReply()
    message = {
        "id": 1,
        "type": _CREATE_COMMAND,
        "icon": DASHBOARD_ICON,
        **candidate,
    }
    try:
        await handler(hass, reply, message)
    except Exception as err:  # noqa: BLE001
        # 命令在原生命令表中由独立任务执行并回报异常；直接调用需自行转换。
        raise DashboardProvisionError(str(err) or type(err).__name__) from err
    if reply.error is not None:
        raise DashboardProvisionError(reply.error[1])
    if not isinstance(reply.result, dict) or not reply.result.get("url_path"):
        raise DashboardProvisionError("仪表盘创建命令未返回有效条目")
    return handler, reply.result


async def _async_rollback_dashboard(
    hass: HomeAssistant, handler: Any, item: dict[str, Any]
) -> bool:
    """配置保存失败时撤销刚建的空白壳页面，避免下次重试留下重复页面。"""
    owner = getattr(handler, "__self__", None)
    delete = getattr(owner, "ws_delete_item", None)
    if not callable(delete):
        return False
    reply = _CommandReply()
    try:
        await delete(
            hass,
            reply,
            {
                "id": 2,
                "type": "lovelace/dashboards/delete",
                "dashboard_id": item.get("id"),
            },
        )
        if reply.error is not None:
            return False
        await _async_flush_metadata(handler)
        return True
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("撤销未配置完成的仪表盘失败：%s", err)
        return False


async def _async_flush_metadata(handler: Any) -> None:
    """立刻落盘新建的仪表盘条目，避免首次启动后十秒内断电导致丢失。

    原生命令使用延迟保存；Store 仍保留正常延迟任务作为兜底。这只是 HA
    内部类型变化时的性能/持久化增强，失败不否定已经注册成功的页面。
    """
    try:
        owner = getattr(handler, "__self__", None)
        collection = getattr(owner, "storage_collection", None)
        store = getattr(collection, "store", None)
        serialize = getattr(collection, "_data_to_save", None)
        if store is None or not callable(serialize):
            return
        await store.async_save(serialize())
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("立即保存新仪表盘条目失败，将由 Home Assistant 延迟保存：%s", err)


async def _async_load_marker(store: Store) -> bool:
    try:
        marker = await store.async_load()
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("读取语音控制仪表盘引导记录失败：%s", err)
        return False
    return (
        isinstance(marker, dict)
        and marker.get("bootstrap_version") == _MARKER_VERSION
        and isinstance(marker.get("url_path"), str)
    )


async def _async_save_marker(
    store: Store, url_path: str, outcome: str
) -> None:
    await store.async_save(
        {
            "bootstrap_version": _MARKER_VERSION,
            "url_path": url_path,
            "outcome": outcome,
        }
    )


async def _async_dashboard_has_card(dashboard: Any) -> bool:
    try:
        config = await dashboard.async_load(False)
    except Exception as err:  # noqa: BLE001
        # auto-gen、尚无内容的 storage 页面或 YAML 缺失都以 ConfigNotFound 结束，
        # 对引导而言只是“这个页面没有本卡片”；读取异常也不能拖垮集成。
        _LOGGER.debug("检查既有仪表盘配置时跳过：%s", err)
        return False
    return config_contains_card(config)


async def _async_provision(hass: HomeAssistant) -> str:
    store = Store(hass, 1, _MARKER_KEY)
    if await _async_load_marker(store):
        return "already_recorded"

    lovelace = hass.data.get(LOVELACE_DATA)
    dashboards = getattr(lovelace, "dashboards", None)
    if not isinstance(dashboards, dict):
        raise DashboardProvisionError("Lovelace 数据尚未加载")

    # 包含 None（HA 默认仪表盘）以及 YAML / storage 页面。只读检查，
    # 用户已手工摆好卡片时直接认领，不再多生成一个同名功能的页面。
    for url_path, dashboard in list(dashboards.items()):
        if await _async_dashboard_has_card(dashboard):
            label = url_path if isinstance(url_path, str) else "lovelace"
            await _async_save_marker(store, label, "existing")
            _LOGGER.info("已有仪表盘「%s」包含小爱语音桥卡片，跳过自动创建", label)
            return "existing"

    errors: list[str] = []
    for candidate in DASHBOARD_CANDIDATES:
        url_path = candidate["url_path"]
        if url_path in dashboards:
            errors.append(f"{url_path}: 已被其他仪表盘占用")
            continue
        try:
            handler, item = await _async_create_dashboard(hass, candidate)
        except DashboardProvisionError as err:
            errors.append(f"{url_path}: {err}")
            _LOGGER.debug("仪表盘路径 %s 未创建：%s", url_path, err)
            continue

        created_path = item["url_path"]
        dashboard = dashboards.get(created_path)
        if dashboard is None:
            raise DashboardProvisionError(
                f"HA 已创建 {created_path}，但运行时仪表盘未注册"
            )
        try:
            await dashboard.async_save(copy.deepcopy(DASHBOARD_CONFIG))
        except Exception as err:
            # 元数据已经创建；不尝试第二个路径。先撤销空白壳，防止下次重试留下重复页面。
            rolled_back = await _async_rollback_dashboard(hass, handler, item)
            raise DashboardProvisionError(
                f"写入 {created_path} 的语音桥卡片配置失败：{err}"
                f"（空白页面{'已撤销' if rolled_back else '未能自动撤销'}）"
            ) from err
        await _async_flush_metadata(handler)
        await _async_save_marker(store, created_path, "created")
        _LOGGER.info(
            "已自动创建语音桥仪表盘「%s」(/config/dashboard，%s)；之后可在侧栏打开并自由编辑",
            candidate["title"],
            created_path,
        )
        return "created"

    detail = "；".join(errors) or "没有可用路径"
    raise DashboardProvisionError(f"无法自动创建语音桥仪表盘：{detail}")


async def async_ensure_dashboard(hass: HomeAssistant) -> str:
    """幂等引导；任何失败只记日志，不阻断已经就绪的语音桥集成。"""
    try:
        return await _async_provision(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception(
            "自动创建语音桥仪表盘失败（集成继续运行；"
            "可手动新建仪表盘并添加自定义卡片「小爱语音桥」）"
        )
        return "failed"
