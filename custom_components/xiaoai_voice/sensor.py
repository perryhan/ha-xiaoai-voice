"""观测实体：接管音箱、登录账号、凭证寿命；听写内容默认停用。"""

from __future__ import annotations

import logging
import time

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_DIAGNOSTIC_SENSORS_PRUNED,
    CONF_MODE,
    CONF_REPLY_DID,
    CONF_SPEAKERS,
    CONF_USER_ID,
    DOMAIN,
    MODE_SELECT,
    MODE_UI_LABELS,
    find_speaker_by_id,
    normalize_mode,
    speaker_labels,
)
from . import XiaoaiRuntime

_LOGGER = logging.getLogger(__name__)


def async_disable_legacy_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """One-time migration: hide the two old always-on diagnostic sensors.

    Disabled entities stay in the registry so existing history is kept and a
    user can opt back in. The option marker prevents later reloads from
    overriding a user's decision to re-enable them.
    """
    if entry.options.get(CONF_DIAGNOSTIC_SENSORS_PRUNED):
        return False
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        legacy_ids = {
            f"{entry.entry_id}_heard",
            f"{entry.entry_id}_last",
        }
        for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
            if registered.platform != DOMAIN or registered.unique_id not in legacy_ids:
                continue
            if registered.disabled_by is not None:
                continue
            registry.async_update_entity(
                registered.entity_id,
                disabled_by=er.RegistryEntryDisabler.INTEGRATION,
            )
    except Exception:  # noqa: BLE001
        # 注册表迁移失败不应拖垮语音桥；不写标记，下次重载重试。
        _LOGGER.exception("停用旧版诊断传感器失败，将在下次重载重试")
        return False
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_DIAGNOSTIC_SENSORS_PRUNED: True},
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    async_disable_legacy_diagnostics(hass, entry)
    async_add_entities(
        [
            SpeakerCountSensor(runtime),
            AccountSensor(runtime),
            TokenAgeSensor(runtime),
            HeardCountSensor(runtime),
            LastTextSensor(runtime),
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
    _attr_entity_registry_enabled_default = False

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_heard"
        self._attr_name = "听到的指令"

    @property
    def native_value(self):
        return self.runtime.seen_count


class LastTextSensor(_Base):
    _attr_icon = "mdi:message-text"
    _attr_entity_registry_enabled_default = False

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


class AccountSensor(_Base):
    """当前登录的小米账号 ID，用来确认授权的是哪个账号。"""

    _attr_icon = "mdi:account-circle"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_account"
        self._attr_name = "小米账号"

    @property
    def native_value(self):
        return str(
            self.runtime.entry.data.get(CONF_USER_ID)
            or getattr(self.runtime.mini, "user_id", "")
            or ""
        ) or None
