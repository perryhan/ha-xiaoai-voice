"""两个按钮：立刻读一次对话记录、让回话音箱试说一句。"""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from . import XiaoaiRuntime

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: XiaoaiRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ReadOnceButton(runtime), TestVoiceButton(runtime)])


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
