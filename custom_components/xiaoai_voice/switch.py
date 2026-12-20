"""每台在线音箱一个原生收音开关：关掉后不再轮询它的对话记录。"""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import XiaoaiRuntime
from .const import DOMAIN, speaker_labels
from .control_logic import (
    ControlError,
    is_receiving,
    updated_receive,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    # 只为当前在线的每台音箱建开关；掉线设备不生成不可用的磁贴。
    entities = [
        ReceiveSwitch(runtime, str(speaker["uuid"]), label)
        for speaker, label in zip(runtime.speakers, speaker_labels(runtime.speakers))
        if speaker.get("uuid")
    ]
    async_add_entities(entities)


class ReceiveSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:microphone"

    def __init__(self, runtime: XiaoaiRuntime, uuid: str, label: str) -> None:
        self.runtime = runtime
        self._uuid = uuid
        self._attr_name = f"收音 · {label}"
        self._attr_unique_id = f"{runtime.entry.entry_id}_receive_{uuid}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, runtime.entry.entry_id)},
            "name": "小爱语音桥",
            "manufacturer": "xiaomi",
            "model": "小爱音箱",
        }

    def _online(self) -> bool:
        return (
            self.runtime.engine is not None
            and any(str(s.get("uuid")) == self._uuid for s in self.runtime.speakers)
        )

    @property
    def available(self) -> bool:
        return self._online()

    async def async_added_to_hass(self) -> None:
        self.runtime.listeners.append(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._handle_update in self.runtime.listeners:
            self.runtime.listeners.remove(self._handle_update)

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        if not self._online():
            return False
        return is_receiving(
            self.runtime.entry.options, self.runtime.speakers, self._uuid
        )

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "speaker_uuid": self._uuid,
            "receive_uuids": [
                str(s.get("uuid"))
                for s in self.runtime.speakers
                if is_receiving(
                    self.runtime.entry.options,
                    self.runtime.speakers,
                    s.get("uuid"),
                )
            ],
        }

    async def _async_set(self, enabled: bool) -> None:
        if not self._online():
            raise HomeAssistantError("这台音箱当前不可用，请刷新或检查它是否在线。")
        try:
            options, changed = updated_receive(
                self.runtime.entry.options,
                self.runtime.speakers,
                self._uuid,
                enabled,
            )
        except ControlError as err:
            raise HomeAssistantError(err.message) from err
        if not changed:
            return
        # 只改 receive_uuids 一项；条目 update listener 会原地更新轮询任务。
        self.hass.config_entries.async_update_entry(
            self.runtime.entry, options=options
        )

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)
