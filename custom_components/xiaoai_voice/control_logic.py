"""原生控件的纯逻辑：模式、收音、回话、逐台试音（不依赖 HA 运行时）。

实体、配置流程、旧卡片与测试都用这一份规则。实体写回时只改对应的一项，
其余 options 原样保留；任何校验失败都在写回之前抛出，不会留下半截配置。
"""

from __future__ import annotations

import logging
from typing import Any

from .const import (
    CONF_MODE,
    CONF_RECEIVE_UUIDS,
    CONF_REPLY_DID,
    MODE_LABELS,
    MODE_OBSERVE,
    MODE_SELECT,
    MODE_SILENT,
    MODES,
    normalize_mode,
    resolve_receive_uuids,
    speaker_labels,
    speaker_uuid_for_id,
)

_LOGGER = logging.getLogger(__name__)


class ControlError(ValueError):
    """可直接展示给用户的控件校验/操作错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def test_phrase(label: str) -> str:
    """逐台试音时直接念出可区分的界面名称。"""
    name = (label or "这台音箱").strip()
    return f"{name}，试音正常。"


def _online_uuids(speakers: list[dict]) -> list[str]:
    return [str(s.get("uuid") or "") for s in speakers if s.get("uuid")]


def _index_for_uuid(speakers: list[dict], uuid: str) -> int | None:
    for index, speaker in enumerate(speakers):
        if str(speaker.get("uuid") or "") == uuid:
            return index
    return None


def updated_mode(options: dict, value: object) -> tuple[dict, bool]:
    """返回只改了 mode 的新 options 与是否变化；不修改传入字典。

    实体下拉框不再显示 observe；旧调用若仍传旧值，按静默接管兼容保存。
    """
    if isinstance(value, str):
        if value == MODE_OBSERVE:
            mode = MODE_SILENT
        elif value in MODES:
            mode = value
        else:
            mode = next((m for m, label in MODE_LABELS.items() if label == value), "")
    else:
        mode = ""
    if not mode:
        raise ControlError("invalid_mode", "工作模式无效，请重新选择。")
    if options.get(CONF_MODE) == mode:
        return dict(options), False
    return {**options, CONF_MODE: mode}, True


def speaker_index_for_selection(speakers: list[dict], value: object) -> int | None:
    uuid = speaker_uuid_for_id(speakers, value)
    return _index_for_uuid(speakers, uuid) if uuid else None


def updated_reply(
    options: dict, speakers: list[dict], selected_label: str
) -> tuple[dict, bool]:
    """按界面标签选择在线回话音箱；只写 canonical UUID，避免同名/旧 did 歧义。"""
    labels = speaker_labels(speakers)
    index = next(
        (i for i, label in enumerate(labels) if label == selected_label), None
    )
    if index is None:
        raise ControlError("invalid_reply", "请选择一台在线的回话音箱。")
    uuid = str(speakers[index].get("uuid") or "")
    if options.get(CONF_REPLY_DID) == uuid:
        return dict(options), False
    return {**options, CONF_REPLY_DID: uuid}, True


def reply_label(options: dict, speakers: list[dict]) -> str | None:
    labels = speaker_labels(speakers)
    index = speaker_index_for_selection(speakers, options.get(CONF_REPLY_DID))
    if index is not None:
        return labels[index]
    # 旧/缺失选项由启动时归一，实体也给出稳定的默认项。
    return labels[0] if labels else None


def receive_uuids(options: dict, speakers: list[dict]) -> list[str]:
    """当前实际收音的在线 UUID；缺省等同于全部在线。"""
    return resolve_receive_uuids(speakers, options.get(CONF_RECEIVE_UUIDS))


def is_receiving(options: dict, speakers: list[dict], value: object) -> bool:
    uuid = speaker_uuid_for_id(speakers, value)
    return bool(uuid) and uuid in receive_uuids(options, speakers)


def updated_receive(
    options: dict, speakers: list[dict], value: object, enabled: bool
) -> tuple[dict, bool]:
    """开关一台在线音箱的收音。关闭最后一路前报错，未变化时不写配置。"""
    uuid = speaker_uuid_for_id(speakers, value)
    if not uuid or _index_for_uuid(speakers, uuid) is None:
        raise ControlError("speaker_not_found", "找不到这台在线音箱，请刷新后重试。")
    selected = receive_uuids(options, speakers)
    if enabled:
        if uuid in selected:
            return dict(options), False
        selected.append(uuid)
    else:
        if uuid not in selected:
            return dict(options), False
        if len(selected) <= 1:
            raise ControlError("last_receiver", "至少保留一台在线的收音音箱。")
        selected = [item for item in selected if item != uuid]
    ordered = [item for item in _online_uuids(speakers) if item in selected]
    if options.get(CONF_RECEIVE_UUIDS) == ordered:
        return dict(options), False
    return {**options, CONF_RECEIVE_UUIDS: ordered}, True


def options_update_kind(previous: dict, current: dict) -> str:
    """分类条目 options 的变化：只改收音时可热更新，其余变化仍完整重载。"""
    changed = {
        key
        for key in previous.keys() | current.keys()
        if previous.get(key) != current.get(key)
    }
    return "receive" if changed == {CONF_RECEIVE_UUIDS} else "reload"


async def async_handle_entry_update(hass: Any, entry: Any, runtime: Any) -> None:
    """处理配置条目更新：只改收音则原地更新引擎，其余情况完整重载。"""
    engine = getattr(runtime, "engine", None) if runtime is not None else None
    previous = getattr(runtime, "applied_options", None) if runtime is not None else None
    if engine is not None and isinstance(previous, dict):
        current = dict(entry.options)
        if options_update_kind(previous, current) == "receive":
            runtime.applied_options = current
            await engine.async_set_receive_uuids(
                resolve_receive_uuids(
                    runtime.speakers, current.get(CONF_RECEIVE_UUIDS)
                )
            )
            return
    await hass.config_entries.async_reload(entry.entry_id)


def resolve_test_speaker(speakers: list[dict], value: object) -> tuple[dict, str]:
    """逐台试音的目标解析；返回在线音箱字典与界面标签。"""
    index = speaker_index_for_selection(speakers, value)
    if index is None:
        raise ControlError("speaker_not_found", "找不到这台在线音箱，请刷新后重试。")
    return speakers[index], speaker_labels(speakers)[index]


async def async_test_speaker(runtime: Any, value: object) -> dict[str, Any]:
    """给指定在线音箱发试音，不读写任何配置。

    统一给原生按钮、旧卡片命令和面板返回同样结构；发送失败以 ok=False
    加中文 message 返回，绝不抛出云端异常给前端。
    """
    engine = getattr(runtime, "engine", None)
    if engine is None:
        return {
            "ok": False,
            "speaker_uuid": "",
            "label": "",
            "code": "not_loaded",
            "message": "小爱语音桥尚未加载完成，请稍后重试。",
        }
    try:
        speaker, label = resolve_test_speaker(runtime.speakers, value)
    except ControlError as err:
        return {
            "ok": False,
            "speaker_uuid": str(value or ""),
            "label": "",
            "code": err.code,
            "message": err.message,
        }
    uuid = str(speaker.get("uuid") or "")
    ok = False
    try:
        ok = bool(await engine.speaker.say(speaker, test_phrase(label)))
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("给 %s 发试音失败（%s）", label, type(err).__name__)
    if not ok:
        return {
            "ok": False,
            "speaker_uuid": uuid,
            "label": label,
            "code": "send_failed",
            "message": "这台音箱没有成功发声，请检查在线状态后重试。",
        }
    _LOGGER.info("逐台试音已发送：%s", label)
    return {
        "ok": True,
        "speaker_uuid": uuid,
        "label": label,
        "message": f"试音语音已发给「{label}」，请留意它发声。",
    }


__all__ = [
    "ControlError",
    "async_handle_entry_update",
    "async_test_speaker",
    "is_receiving",
    "options_update_kind",
    "receive_uuids",
    "reply_label",
    "resolve_test_speaker",
    "speaker_index_for_selection",
    "test_phrase",
    "updated_mode",
    "updated_receive",
    "updated_reply",
]
