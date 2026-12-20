"""清理旧版留下、已不再提供的实体注册表记录。"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# 0.9.0 的「听到的指令」「最后一句话」与 0.9.1 的「立刻读一次」「试听回话」。
# 0.11.0 不再创建这些实体，升级时把旧注册表记录一并删掉。
LEGACY_ENTITY_SUFFIXES = ("heard", "last", "read", "say")


def legacy_unique_ids(entry_id: str) -> set[str]:
    """只返回属于该配置条目的旧实体 unique_id。"""
    return {f"{entry_id}_{suffix}" for suffix in LEGACY_ENTITY_SUFFIXES}


def async_remove_legacy_entities(hass: HomeAssistant, entry: ConfigEntry) -> int:
    """幂等删除该条目的四个旧实体；失败只记日志，不影响语音桥启动。

    不使用一次性迁移标记：每次加载都检查注册表，因此升级失败或之前
    因故未清理干净的记录，会在下一次重载时继续清掉。
    """
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        obsolete = legacy_unique_ids(entry.entry_id)
        # 直接遍历实体表，不依赖按 config_entry_id 建的二级索引：旧记录即使
        # 索引缺失或元数据不完整，只要 platform + unique_id 精确匹配就清理。
        all_entries = list(registry.entities.values())
        matched = [
            registered
            for registered in all_entries
            if registered.platform == DOMAIN and registered.unique_id in obsolete
        ]
        _LOGGER.debug(
            "旧版实体清理检查：条目 %s，注册表 %d 条，命中 %d 条",
            entry.entry_id,
            len(all_entries),
            len(matched),
        )
        removed = 0
        for registered in matched:
            try:
                registry.async_remove(registered.entity_id)
                removed += 1
            except Exception:  # noqa: BLE001
                _LOGGER.exception(
                    "删除旧版实体 %s 失败，下次重载时重试", registered.entity_id
                )
        return removed
    except Exception:  # noqa: BLE001
        _LOGGER.exception("清理旧版实体失败（语音桥本体仍会继续工作）")
        return 0
