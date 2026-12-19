"""模式开关：选择性接管 / 全部接管 / 静默接管。

在界面上就是一个下拉框，改完立即写回配置条目并重载集成，
不需要重启 Home Assistant。旧条目的 observe 读取时归一为 silent。
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_MODE,
    DOMAIN,
    MODE_LABELS,
    MODE_SELECT,
    MODE_UI_LABELS,
    MODES,
    normalize_mode,
    speaker_labels,
)
from . import XiaoaiRuntime


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ModeSelect(runtime)])


class ModeSelect(SelectEntity):
    _attr_has_entity_name = True
    _attr_name = "工作模式"
    _attr_icon = "mdi:account-voice"
    _attr_should_poll = False

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        self.runtime = runtime
        self._attr_unique_id = f"{runtime.entry.entry_id}_mode"
        # 设备页下拉框直接显示中文标签，而不是 observe / select / all。
        self._attr_options = list(MODE_UI_LABELS.values())
        self._attr_device_info = {
            "identifiers": {(DOMAIN, runtime.entry.entry_id)},
            "name": "小爱语音桥",
            "manufacturer": "xiaomi",
            "model": "小爱音箱",
        }

    @property
    def current_option(self) -> str:
        mode = normalize_mode(self.runtime.entry.options.get(CONF_MODE, MODE_SELECT))
        return MODE_UI_LABELS[mode]

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "labels": MODE_LABELS,
            "speakers": speaker_labels(self.runtime.speakers),
        }

    async def async_select_option(self, option: str) -> None:
        if option in MODES:
            mode = normalize_mode(option)
        elif option in MODE_UI_LABELS.values():
            mode = next(m for m, label in MODE_UI_LABELS.items() if label == option)
        else:
            raise ValueError(f"不支持的模式: {option}")
        options = {**self.runtime.entry.options, CONF_MODE: mode}
        # 只写选项：条目上的 update 监听器会负责重载，这里再调一次会双载
        self.hass.config_entries.async_update_entry(self.runtime.entry, options=options)
