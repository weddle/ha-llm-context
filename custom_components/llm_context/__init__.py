"""Provide a request-scoped prompt through Home Assistant's LLM API."""

import json
import logging
import math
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
CONF_PROFILE = "profile"
CONF_DELIVERY = "delivery"
CONF_LEAN = "lean_template"
CONF_RICH = "rich_template"
DEFAULT_LEAN = """{% if origin_area_name %}Room = {{ origin_area_name | to_json }}
{% endif %}Local date and time = {{ now().strftime('%Y-%m-%d %H:%M') }}"""
MAX_OBSERVATION_CHARS = 4096
PROFILES = ("native", "static", "lean", "rich")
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
        "request_agent_id": ctx.agent_id,
        "request_user_id": ctx.context.user_id if ctx.context else None,
    }


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate fields before JSON decoding silently overwrites them."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _snapshot(parts: list[str]) -> str:
    """Merge complete flat objects. Missing or unavailable fields expire."""
    fields: dict[str, object] = {}
    for part in parts:
        if not part:
            continue
        obj = json.loads(part, object_pairs_hook=_unique_fields)
        if not isinstance(obj, dict) or fields.keys() & obj.keys():
            raise ValueError
        for key, value in obj.items():
            if not key.strip() or isinstance(value, (dict, list)):
                raise ValueError
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError
            fields[key] = value
    return json.dumps(
        {
            key: value
            for key, value in fields.items()
            if value is not None
            and not (
                isinstance(value, str)
                and value.strip().lower() in ("", "unknown", "unavailable")
            )
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


@dataclass(kw_only=True, slots=True)
class ContextProvider(llm.API):
    """Supply context without adding tools or retaining rendered text."""

    entry: ConfigEntry

    def _profile(self, ctx: llm.LLMContext) -> str:
        """The narrowest scope wins. Within a scope prefer less disclosure."""
        options = self.entry.options
        for kind, key in (("devices", ctx.device_id), ("agents", ctx.agent_id)):
            if key:
                for profile in PROFILES:
                    if key in options.get(f"{profile}_{kind}", ()):
                        return profile
        return options.get(CONF_PROFILE, "static")

    def _render(self, source: str, ctx: llm.LLMContext) -> str:
        return Template(source, self.hass).async_render(
            _variables(self.hass, ctx), parse_result=False, strict=True
        )

    @override
    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Only stable guidance goes into the ordinary HA API prompt."""
        prompt = ""
        if self._profile(llm_context) in ("static", "lean", "rich"):
            try:
                prompt = self._render(self.entry.options[CONF_TEMPLATE], llm_context)
            except TemplateError, KeyError, TypeError:
                _LOGGER.warning(
                    "Could not render Context Provider template, omitting context"
                )
        return llm.APIInstance(
            api=self, api_prompt=prompt, llm_context=llm_context, tools=[]
        )

    def turn_context_scope(self, ctx: llm.LLMContext) -> tuple[str, bool]:
        """Identify the configuration without exposing values, even on opt-out."""
        profile = self._profile(ctx)
        revision = self.entry.modified_at.isoformat()
        key = f"{self.entry.entry_id}:{revision}:{profile}"
        return key, profile in ("lean", "rich")

    def turn_context_delivery(self, ctx: llm.LLMContext) -> str:
        """Suggest a transport mode while always rendering a complete snapshot."""
        return self.entry.options.get(CONF_DELIVERY, "full")

    async def async_get_turn_context(self, ctx: llm.LLMContext) -> str | None:
        """Optional consumer hook. None disables it, empty clears old observations."""
        # A ChatLog can outlive the API's registration, including across reloads.
        if not any(api is self for api in llm.async_get_apis(self.hass)):
            return None
        profile = self._profile(ctx)
        if profile not in ("lean", "rich"):
            return None
        options = self.entry.options
        sources = [options.get(CONF_LEAN, DEFAULT_LEAN)]
        if profile == "rich":
            sources.append(options.get(CONF_RICH, ""))
        try:
            parts = [self._render(source, ctx).strip() for source in sources if source]
            result = "\n".join(part for part in parts if part)
            if self.turn_context_delivery(ctx) in ("incremental", "hybrid"):
                if len(result) > MAX_OBSERVATION_CHARS:
                    raise ValueError
                result = _snapshot(parts)
        except TemplateError, KeyError, TypeError, ValueError, RecursionError:
            _LOGGER.warning("Could not render turn observations, omitting context")
            return ""
        if len(result) > MAX_OBSERVATION_CHARS:
            _LOGGER.warning("Turn observations exceeded the limit, omitting context")
            return ""
        return result


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Register one selectable API until this config entry is unloaded."""
    api = ContextProvider(hass=hass, id=DOMAIN, name=NAME, entry=entry)
    entry.async_on_unload(llm.async_register_api(hass, api))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Allow HA to run the entry's registered cleanup callback."""
    return True
