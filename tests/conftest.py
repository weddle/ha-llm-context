"""Run only local HA Core components with fresh registries and no network."""

from types import SimpleNamespace

import pytest
from homeassistant import bootstrap, config_entries, loader, setup
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import llm

from custom_components.llm_context import CONF_TEMPLATE, DOMAIN


@pytest.fixture
async def hass(tmp_path):
    instance = HomeAssistant(str(tmp_path))
    instance.config.skip_pip = True
    loader.async_setup(instance)
    instance.config_entries = config_entries.ConfigEntries(instance, {})
    try:
        assert DOMAIN in await loader.async_get_custom_components(instance)
        assert await bootstrap.async_load_base_functionality(instance)
        assert await setup.async_setup_component(instance, "homeassistant", {})
        yield instance
    finally:
        await instance.async_stop(force=True)


@pytest.fixture
async def controls(hass):
    """Register real intent handlers without starting an HTTP server."""
    hass.http = SimpleNamespace(register_view=lambda view: None)
    hass.config.components.add("http")
    assert await setup.async_setup_component(hass, "intent", {})
    hass.states.async_set("light.desk", "off")
    return llm.LLM_API_ASSIST


@pytest.fixture
def configure(hass):
    async def create(source):
        manager = hass.config_entries.flow
        form = await manager.async_init(DOMAIN, context={"source": "user"})
        result = await manager.async_configure(
            form["flow_id"], user_input={CONF_TEMPLATE: source}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        entry = result["result"]
        assert entry.state is config_entries.ConfigEntryState.LOADED
        return entry

    return create


@pytest.fixture
def context():
    def make(device=None, language="en", user=None):
        return llm.LLMContext(
            platform="gemini_live",
            assistant="conversation",
            device_id=device,
            language=language,
            context=Context(user_id=user) if user else None,
        )

    return make


@pytest.fixture
def satellite(hass):
    def add(entry, device_name, area_name=None, floor_name=None, alias=None):
        floor = fr.async_get(hass).async_create(floor_name) if floor_name else None
        area = None
        if area_name:
            area = ar.async_get(hass).async_create(
                area_name, floor_id=floor.floor_id if floor else None
            )
        registry = dr.async_get(hass)
        device = registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("esphome", device_name)},
            name=device_name,
        )
        return registry.async_update_device(
            device.id, area_id=area.id if area else None, name_by_user=alias
        )

    return add
