"""Provide a request-scoped prompt through Home Assistant's LLM API."""

import logging
from dataclasses import dataclass
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import llm
from homeassistant.helpers.template import Template

DOMAIN = "llm_context"
NAME = "Context Provider"
CONF_TEMPLATE = "template"
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


def _variables(hass: HomeAssistant, ctx: llm.LLMContext) -> dict[str, str | None]:
    """Use only the caller's supplied identity and the current HA registries."""
    device = dr.async_get(hass).async_get(ctx.device_id) if ctx.device_id else None
    area_id = dr.async_get_effective_area_id(hass, device) if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    floor_id = area.floor_id if area else None
    floor = fr.async_get(hass).async_get_floor(floor_id) if floor_id else None

    return {
        "origin_device_id": ctx.device_id,
        "origin_device_name": (device.name_by_user or device.name) if device else None,
        "origin_area_id": area_id,
        "origin_area_name": area.name if area else None,
        "origin_floor_id": floor_id,
        "origin_floor_name": floor.name if floor else None,
        "request_language": ctx.language,
        "request_user_id": ctx.context.user_id if ctx.context else None,
    }


@dataclass(kw_only=True, slots=True)
class ContextProvider(llm.API):
    """Supply context without adding tools or retaining rendered text."""

    entry: ConfigEntry

    @override
    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Read options on every request, including after an options change."""
        try:
            template = Template(self.entry.options[CONF_TEMPLATE], self.hass)
            prompt = template.async_render(
                _variables(self.hass, llm_context), parse_result=False, strict=True
            )
        except TemplateError, KeyError, TypeError:
            # Exception text can contain rendered values or the template itself.
            _LOGGER.warning(
                "Could not render Context Provider template, omitting context"
            )
            prompt = ""
        return llm.APIInstance(
            api=self, api_prompt=prompt, llm_context=llm_context, tools=[]
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Register one selectable API until this config entry is unloaded."""
    api = ContextProvider(hass=hass, id=DOMAIN, name=NAME, entry=entry)
    entry.async_on_unload(llm.async_register_api(hass, api))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Allow HA to run the entry's registered cleanup callback."""
    return True
