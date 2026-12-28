"""Configure the same native template editor at setup and in options."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.schema_config_entry_flow import (
    SchemaConfigFlowHandler,
    SchemaFlowFormStep,
    SchemaFlowStep,
)

from . import (
    CONF_DELIVERY,
    CONF_LEAN,
    CONF_PROFILE,
    CONF_RICH,
    CONF_TEMPLATE,
    DEFAULT_LEAN,
    DOMAIN,
    NAME,
    PROFILES,
)

DEFAULT_TEMPLATE = """\
{% if origin_area_name %}
Request location is {{ origin_area_name | to_json }}{% if origin_floor_name %} on {{ origin_floor_name | to_json }}{% endif %}.
{% endif %}
{% if request_language %}Request language is {{ request_language | to_json }}.{% endif %}"""

_FORM = SchemaFlowFormStep(
    probatio.Schema(
        {
            probatio.Required(
                CONF_TEMPLATE, default=DEFAULT_TEMPLATE
            ): selector.TemplateSelector(),
            probatio.Optional(CONF_PROFILE, default="static"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(PROFILES), translation_key="profile"
                )
            ),
            probatio.Optional(
                CONF_LEAN, default=DEFAULT_LEAN
            ): selector.TemplateSelector(),
            probatio.Optional(CONF_DELIVERY, default="full"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["full", "incremental", "hybrid"],
                    translation_key="delivery",
                )
            ),
            probatio.Optional(CONF_RICH): selector.TemplateSelector(),
            **{
                probatio.Optional(f"{profile}_agents"): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="conversation", multiple=True)
                )
                for profile in PROFILES
            },
            **{
                probatio.Optional(f"{profile}_devices"): selector.DeviceSelector(
                    selector.DeviceSelectorConfig(multiple=True)
                )
                for profile in PROFILES
            },
        }
    )
)


class ContextFlow(SchemaConfigFlowHandler, domain=DOMAIN):
    """Keep the template in config entry options from the first save."""

    config_flow: Mapping[str, SchemaFlowStep] = {"user": _FORM}
    options_flow: Mapping[str, SchemaFlowStep] = {"init": _FORM}

    @callback
    @override
    def async_config_entry_title(self, options: Mapping[str, Any]) -> str:
        return NAME
