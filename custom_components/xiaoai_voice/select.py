"""语音桥原生下拉框：工作模式、用哪台音箱回答。

工作模式的“静默接管”仍照常执行识别到的指令，只是不发声、不回话。
回话音箱单独选择，不必和收音的音箱相同。两者改完都由配置条目 update
listener 负责重载一次，实体本身不重复触发 reload。
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_MODE,
    CONF_REPLY_DID,
    DOMAIN,
    MODE_LABELS,
    MODE_SELECT,
    MODE_UI_LABELS,
    normalize_mode,
    speaker_labels,
    speaker_uuid_for_id,
)
from .control_logic import (
    ControlError,
    reply_label,
    updated_mode,
    updated_reply,
)
from . import XiaoaiRuntime


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    entities = [ModeSelect(runtime), ReplySpeakerSelect(runtime)]
    async_add_entities(entities)


class _Base(SelectEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        self.runtime = runtime
        self._attr_device_info = {
            "identifiers": {(DOMAIN, runtime.entry.entry_id)},
            "name": "小爱语音桥",
            "manufacturer": "xiaomi",
            "model": "小爱音箱",
        }


class ModeSelect(_Base):
    _attr_name = "工作模式"
    _attr_icon = "mdi:account-voice"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_mode"
        # 设备页下拉框直接显示中文标签，而不是 observe / select / all。
        self._attr_options = list(MODE_UI_LABELS.values())

    @property
    def current_option(self) -> str:
        mode = normalize_mode(
            self.runtime.entry.options.get(CONF_MODE, MODE_SELECT)
        )
        return MODE_UI_LABELS[mode]

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "labels": MODE_LABELS,
            "speakers": speaker_labels(self.runtime.speakers),
        }

    async def async_select_option(self, option: str) -> None:
        try:
            options, changed = updated_mode(self.runtime.entry.options, option)
        except ControlError as err:
            raise HomeAssistantError(err.message) from err
        if not changed:
            return
        # 只写选项：条目上的 update 监听器会负责重载，这里不能再调一次 reload。
        self.hass.config_entries.async_update_entry(
            self.runtime.entry, options=options
        )


class ReplySpeakerSelect(_Base):
    """选择用哪台在线音箱播报回答；选项是带序号的界面标签。"""

    _attr_name = "用哪台音箱回答"
    _attr_icon = "mdi:speaker-wireless"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_reply"

    @property
    def options(self) -> list[str]:
        return speaker_labels(self.runtime.speakers)

    @property
    def current_option(self) -> str | None:
        return reply_label(self.runtime.entry.options, self.runtime.speakers)

    @property
    def extra_state_attributes(self) -> dict:
        options = self.runtime.entry.options
        raw = options.get(CONF_REPLY_DID)
        return {
            "reply_uuid": speaker_uuid_for_id(self.runtime.speakers, raw),
            "speakers": self.options,
        }

    async def async_select_option(self, option: str) -> None:
        try:
            options, changed = updated_reply(
                self.runtime.entry.options, self.runtime.speakers, option
            )
        except ControlError as err:
            raise HomeAssistantError(err.message) from err
        if not changed:
            return
        self.hass.config_entries.async_update_entry(
            self.runtime.entry, options=options
        )
