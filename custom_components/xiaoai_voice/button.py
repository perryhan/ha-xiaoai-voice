"""按钮：立刻读一次、让回话音箱试说一句、每台在线音箱单独试音。"""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, speaker_labels
from .control_logic import async_test_speaker
from . import XiaoaiRuntime

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = [
        ReadOnceButton(runtime),
        TestVoiceButton(runtime),
    ]
    entities.extend(
        TestSpeakerButton(runtime, str(speaker["uuid"]), label)
        for speaker, label in zip(runtime.speakers, speaker_labels(runtime.speakers))
        if speaker.get("uuid")
    )
    async_add_entities(entities)


class _Base(ButtonEntity):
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

    @property
    def engine(self):
        return self.runtime.engine


class ReadOnceButton(_Base):
    _attr_name = "立刻读一次"
    _attr_icon = "mdi:refresh"
    _attr_unique_id_suffix = "read"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_{self._attr_unique_id_suffix}"

    async def async_press(self) -> None:
        if not self.engine:
            return
        for spk in self.runtime.speakers:
            try:
                records = await self.runtime.mina.conversation(spk.get("hw") or "", spk["uuid"], limit=1)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("读取 %s 失败：%s", spk.get("name"), err)
                continue
            if records:
                _LOGGER.info("%s 最新一句：%s", spk.get("name"), records[0].get("query"))
            else:
                _LOGGER.info("%s 没有记录", spk.get("name"))


class TestVoiceButton(_Base):
    _attr_name = "试听回话"
    _attr_icon = "mdi:volume-high"
    _attr_unique_id_suffix = "say"

    def __init__(self, runtime: XiaoaiRuntime) -> None:
        super().__init__(runtime)
        self._attr_unique_id = f"{runtime.entry.entry_id}_{self._attr_unique_id_suffix}"

    async def async_press(self) -> None:
        if not self.engine:
            return
        spk = self.engine._reply_speaker(self.runtime.speakers[0])  # noqa: SLF001
        await self.engine.speaker.say(spk, "语音桥自检正常。")


class TestSpeakerButton(_Base):
    """指定某台在线音箱说一句带名字的试音，不修改任何设置。"""

    _attr_icon = "mdi:volume-high"

    def __init__(self, runtime: XiaoaiRuntime, uuid: str, label: str) -> None:
        super().__init__(runtime)
        self._uuid = uuid
        self._attr_name = f"试音 · {label}"
        self._attr_unique_id = f"{runtime.entry.entry_id}_test_{uuid}"

    @property
    def available(self) -> bool:
        return (
            self.runtime.engine is not None
            and any(str(s.get("uuid")) == self._uuid for s in self.runtime.speakers)
        )

    @property
    def extra_state_attributes(self) -> dict:
        return {"speaker_uuid": self._uuid}

    async def async_press(self) -> None:
        result = await async_test_speaker(self.runtime, self._uuid)
        if not result.get("ok"):
            raise HomeAssistantError(
                result.get("message") or "试音失败，请检查音箱是否在线后重试。"
            )
