"""仪表盘控制卡片的纯逻辑部分（不依赖 Home Assistant 运行时）。"""

from __future__ import annotations

from typing import Any

from .const import (
    CONF_MODE,
    CONF_INTERVAL,
    CONF_RECEIVE_UUIDS,
    CONF_REPLY_DID,
    CONF_SPEAKERS,
    DEFAULT_INTERVAL,
    MODE_DESCRIPTIONS,
    MODE_LABELS,
    MODE_SELECT,
    MODES,
    POLL_BUDGET_PER_SECOND,
    normalize_mode,
    resolve_receive_uuids,
    speaker_labels,
    speaker_uuid_for_id,
)


class PanelError(ValueError):
    """可直接回给前端的校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_panel_settings(
    speakers: list[dict],
    mode: object,
    receive_uuids: object,
    reply_uuid: object,
) -> tuple[str, list[str], str]:
    """校验面板提交的三项设置，返回规范化后的 mode / 收音 / 回话。

    收音与回话各自独立：回话音箱不必在收音集合里。
    """
    if not isinstance(mode, str) or mode not in MODES:
        raise PanelError("invalid_mode", "工作模式无效，请重新选择。")
    if not isinstance(receive_uuids, (list, tuple)):
        raise PanelError("invalid_receiver", "收音音箱列表无效，请刷新后重试。")
    if not receive_uuids:
        raise PanelError("no_receivers", "至少保留一台在线的收音音箱。")
    selected: list[str] = []
    for raw in receive_uuids:
        if not isinstance(raw, str):
            raise PanelError("invalid_receiver", "收音音箱列表无效，请刷新后重试。")
        uuid = speaker_uuid_for_id(speakers, raw)
        if not uuid:
            raise PanelError("invalid_receiver", "所选收音音箱当前不在线，请刷新后重试。")
        if uuid not in selected:
            selected.append(uuid)
    ordered = [s["uuid"] for s in speakers if s.get("uuid") in selected]
    if not ordered:
        raise PanelError("no_receivers", "至少保留一台在线的收音音箱。")
    reply = speaker_uuid_for_id(speakers, reply_uuid)
    if not reply:
        raise PanelError("invalid_reply", "请选择一台在线的回话音箱。")
    return mode, ordered, reply


def build_entry_payload(entry: Any, runtime: Any, version: str) -> dict:
    """给前端的一份配置快照；不包含账号、token 或云端密钥。"""
    engine = runtime.engine
    configured = list(entry.data.get(CONF_SPEAKERS) or [])
    if not configured:
        configured = list(runtime.speakers)
    labels = speaker_labels(configured)
    online = {str(s.get("uuid")): s for s in runtime.speakers if s.get("uuid")}

    mode = normalize_mode(
        engine.mode
        if engine is not None
        else entry.options.get(CONF_MODE, entry.data.get(CONF_MODE, MODE_SELECT))
    )
    receive_uuids = (
        list(engine.receive_uuids)
        if engine is not None
        else resolve_receive_uuids(runtime.speakers, entry.options.get(CONF_RECEIVE_UUIDS))
    )
    reply_value = (
        engine.reply_did
        if engine is not None
        else (
            entry.options.get(CONF_REPLY_DID)
            or entry.data.get(CONF_REPLY_DID)
            or ""
        )
    )
    reply_uuid = speaker_uuid_for_id(runtime.speakers, reply_value)
    if not reply_uuid and runtime.speakers:
        reply_uuid = str(runtime.speakers[0].get("uuid") or "")

    rows = []
    for speaker, label in zip(configured, labels):
        uuid = str(speaker.get("uuid") or "")
        live = online.get(uuid)
        rows.append(
            {
                "uuid": uuid,
                "name": str((live or speaker).get("name") or uuid),
                "label": label,
                "hardware": str((live or speaker).get("hw") or ""),
                "online": live is not None,
                "monitoring": live is not None and uuid in receive_uuids,
                "replying": live is not None and uuid == reply_uuid,
                "testable": live is not None,
            }
        )

    counters = {"heard": 0, "acted": 0, "spoke": 0}
    if engine is not None:
        counters.update({k: int(v) for k, v in engine.counters.items() if k in counters})
    interval = getattr(
        engine,
        "interval",
        entry.options.get(
            CONF_INTERVAL, entry.data.get(CONF_INTERVAL, DEFAULT_INTERVAL)
        ),
    )
    return {
        "entry_id": entry.entry_id,
        "version": version,
        "loaded": engine is not None,
        "engine_token": f"{id(engine)}-{getattr(engine, 'started_ms', 0)}" if engine else "",
        "mode": mode,
        "modes": [
            {
                "value": value,
                "label": MODE_LABELS[value],
                "description": MODE_DESCRIPTIONS[value],
            }
            for value in MODES
        ],
        "receive_uuids": receive_uuids,
        "reply_uuid": reply_uuid,
        "online_count": len(runtime.speakers),
        "configured_count": len(configured),
        "speakers": rows,
        "counters": counters,
        "last_text": getattr(engine, "last_text", "") or "",
        "polling": {
            "budget_per_second": float(POLL_BUDGET_PER_SECOND),
            "interval": float(interval),
        },
    }


def test_phrase(label: str) -> str:
    """逐台试音时直接念出可区分的界面名称。"""
    name = (label or "这台音箱").strip()
    return f"{name}，试音正常。"


__all__ = [
    "PanelError",
    "build_entry_payload",
    "test_phrase",
    "validate_panel_settings",
]
