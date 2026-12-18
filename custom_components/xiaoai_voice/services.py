"""对外服务：让自动化里也能让音箱说话。"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_SAY = "say"
ATTR_TEXT = "text"
ATTR_ENTITY = "entity_id"

SCHEMA_SAY = vol.Schema({vol.Required(ATTR_TEXT): cv.string, vol.Optional(ATTR_ENTITY): cv.string})


async def async_register(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_SAY):
        return

    async def _handle(call: ServiceCall) -> None:
        text = call.data[ATTR_TEXT]
        for runtime in hass.data.get(DOMAIN, {}).values():
            engine = runtime.engine
            if not engine or not runtime.speakers:
                continue
            spk = engine._reply_speaker(runtime.speakers[0])  # noqa: SLF001
            ok = await engine.speaker.say(spk, text)
            _LOGGER.info("让 %s 说「%s」 -> %s", spk.get("name"), text, ok)

    hass.services.async_register(DOMAIN, SERVICE_SAY, _handle, schema=SCHEMA_SAY)
