"""观测实体：听到的条数、最后一次内容、token 剩余寿命。"""

from __future__ import annotations

import time

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_MODE,
    CONF_REPLY_DID,
    CONF_SPEAKERS,
    DOMAIN,
    MODE_SELECT,
    MODE_UI_LABELS,
    find_speaker_by_id,
    normalize_mode,
    speaker_labels,
)
from . import XiaoaiRuntime


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            SpeakerCountSensor(runtime),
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
        return speaker_labels(self.runtime.speakers)

    @property
    def _monitored(self) -> list[dict]:
        """Current receivers from the running engine; older test stubs default to all online."""
        engine = self.runtime.engine
        receivers = getattr(engine, "receivers", None) if engine is not None else None
        return list(receivers) if receivers is not None else list(self.runtime.speakers)

    @property
    def _monitored_speakers(self) -> list[str]:
        """Filter the full online labels so duplicate names keep their original numbering."""
        monitored_ids = {str(s.get("uuid")) for s in self._monitored}
        return [
            label
            for speaker, label in zip(self.runtime.speakers, self._speakers)
            if str(speaker.get("uuid")) in monitored_ids
        ]

    @property
    def _reply_speaker(self) -> str:
        speakers = self.runtime.speakers
        want = str(
            self.runtime.entry.options.get(CONF_REPLY_DID)
            or self.runtime.entry.data.get(CONF_REPLY_DID)
            or ""
        ).strip()
        if not want:
            return "跟随发起指令的音箱"
        for speaker, label in zip(speakers, self._speakers):
            if find_speaker_by_id([speaker], want):
                return label
        return "跟随发起指令的音箱"

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "speakers": self._speakers,
            "mode": normalize_mode(self.runtime.entry.options.get(CONF_MODE)),
            "commands": self.runtime.command_count,
            "configured": [
                label
                for label in speaker_labels(self.runtime.entry.data.get(CONF_SPEAKERS, []))
            ],
            "reply_speaker": self._reply_speaker,
        }


class SpeakerCountSensor(_Base):
    """概览：当前在线并被接管的音箱数量、名称和负责回话的那一台。"""

    _attr_icon = "mdi:speaker-multiple"
    _attr_native_unit_of_measurement = "台"

    def __init__(self, runtime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_speakers"
        self._attr_name = "接管音箱"

    @property
    def native_value(self):
        return len(self._monitored)

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        mode = normalize_mode(self.runtime.entry.options.get(CONF_MODE, MODE_SELECT))
        attrs.update(
            {
                "monitored_speakers": self._monitored_speakers,
                "reply_speaker": self._reply_speaker,
                "mode_label": MODE_UI_LABELS.get(mode, mode),
            }
        )
        return attrs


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
