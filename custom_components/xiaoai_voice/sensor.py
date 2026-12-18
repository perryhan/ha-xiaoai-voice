"""观测实体：听到的条数、最后一次内容、token 剩余寿命。"""

from __future__ import annotations

import time

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_MODE, CONF_SPEAKERS, DOMAIN
from . import XiaoaiRuntime


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            HeardCountSensor(runtime),
            LastTextSensor(runtime),
            TokenAgeSensor(runtime),
        ]
    )


class _Base(SensorEntity):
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

    async def async_added_to_hass(self) -> None:
        self.runtime.listeners.append(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._handle_update in self.runtime.listeners:
            self.runtime.listeners.remove(self._handle_update)

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def _speakers(self) -> list[str]:
        return [s.get("name") or s.get("uuid", "") for s in self.runtime.speakers]

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "speakers": self._speakers,
            "mode": self.runtime.entry.options.get(CONF_MODE),
            "commands": self.runtime.command_count,
            "configured": [
                s.get("name") or s.get("uuid") for s in self.runtime.entry.data.get(CONF_SPEAKERS, [])
            ],
        }


class HeardCountSensor(_Base):
    _attr_icon = "mdi:ear-hearing"
    _attr_native_unit_of_measurement = "条"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_heard"
        self._attr_name = "听到的指令"

    @property
    def native_value(self):
        return self.runtime.seen_count


class LastTextSensor(_Base):
    _attr_icon = "mdi:message-text"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_last"
        self._attr_name = "最后一句话"

    @property
    def native_value(self):
        return self.runtime.last_text or "（还没听到）"

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        attrs["timestamp"] = self.runtime.last_seen_ms
        return attrs


class TokenAgeSensor(_Base):
    _attr_icon = "mdi:key-clock"
    _attr_native_unit_of_measurement = "小时"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_token_age"
        self._attr_name = "登录凭证时长"

    @property
    def native_value(self):
        saved = max(
            self.runtime.mini.mina_saved or 0, self.runtime.mini.miot_saved or 0
        )
        if not saved:
            return None
        return round((time.time() - saved) / 3600, 1)

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        attrs["mina"] = round((time.time() - (self.runtime.mini.mina_saved or 0)) / 3600, 1)
        attrs["miot"] = round((time.time() - (self.runtime.mini.miot_saved or 0)) / 3600, 1)
        return attrs
