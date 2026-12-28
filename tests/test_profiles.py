"""Profile selection, stable guidance and isolated turn renderers."""

import asyncio

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import llm

from custom_components.llm_context import DOMAIN, MAX_OBSERVATION_CHARS


async def test_persisted_profile_overrides(hass, configure, context, satellite):
    entry = await configure("Stable guide")
    show = satellite(entry, "Show", "Kitchen")
    dot = satellite(entry, "Dot", "Study")
    manager = hass.config_entries.options
    form = await manager.async_init(entry.entry_id)
    data = {
        "template": "Stable guide",
        "profile": "static",
        "lean_template": "{{ origin_area_name }} / {{ request_agent_id }}",
        "rich_template": "count={{ states('zone.home') }}",
        "lean_agents": ["conversation.one"],
        "rich_devices": [show.id],
        "native_devices": [dot.id],
    }
    result = await manager.async_configure(form["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert await hass.config_entries.async_reload(entry.entry_id)
    hass.states.async_set("zone.home", "2")

    async def read(device, agent):
        ctx = context(device)
        ctx.agent_id = agent
        instance = await llm.async_get_api(hass, DOMAIN, ctx)
        assert not instance.tools
        return instance.api_prompt, await instance.api.async_get_turn_context(ctx)

    assert await read(show.id, "conversation.one") == (
        "Stable guide",
        "Kitchen / conversation.one\ncount=2",
    )
    assert await read(dot.id, "conversation.one") == ("", None)
    assert await read(None, "conversation.one") == (
        "Stable guide",
        "None / conversation.one",
    )
    assert await read(None, "conversation.other") == ("Stable guide", None)
    data["native_devices"] = [show.id]
    hass.config_entries.async_update_entry(entry, options=data)
    assert await read(show.id, "conversation.one") == ("", None)


async def test_cached_api_renders_fresh_and_rejects_unload(hass, context, configure):
    entry = await configure("Guide")
    ctx = context()
    instance = await llm.async_get_api(hass, DOMAIN, ctx)
    assert await instance.api.async_get_turn_context(ctx) is None
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Guide",
            "profile": "lean",
            "lean_template": "count={{states('zone.home')}}",
        },
    )
    for count in ("0", "1", "2"):
        hass.states.async_set("zone.home", count)
        assert await instance.api.async_get_turn_context(ctx) == f"count={count}"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await instance.api.async_get_turn_context(ctx) is None


@pytest.mark.parametrize(
    "bad",
    [
        "{{ 1/0 }}",
        "{{ missing.variable }}",
        "{{ '' }}",
        "x" * (MAX_OBSERVATION_CHARS + 1),
    ],
)
async def test_empty_failure_and_bound(hass, configure, context, bad, caplog):
    entry = await configure("Guide")
    hass.config_entries.async_update_entry(
        entry, options={"template": "Guide", "profile": "lean", "lean_template": bad}
    )
    ctx = context(user="hidden-value")
    api = await llm.async_get_api(hass, DOMAIN, ctx)
    assert await api.api.async_get_turn_context(ctx) == ""
    assert "hidden-value" not in caplog.text and bad not in caplog.text


async def test_concurrent_observations(hass, configure, context, satellite):
    entry = await configure("Guide")
    show = satellite(entry, "Show", "Kitchen")
    dot = satellite(entry, "Dot", "Study")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Guide",
            "profile": "lean",
            "lean_template": "{{origin_area_name}} {{request_user_id}}",
        },
    )
    source = (await llm.async_get_api(hass, DOMAIN, context())).api

    async def read(i):
        ctx = context((show if i % 2 else dot).id, user=f"test{i}")
        await asyncio.sleep(0)
        return await source.async_get_turn_context(ctx)

    assert await asyncio.gather(*(read(i) for i in range(100))) == [
        ("Kitchen" if i % 2 else "Study") + f" test{i}" for i in range(100)
    ]


@pytest.mark.parametrize(
    "bad", ['{"x":1,"x":2}', "broken", "[1]", '{"x":{}}', '{"x":NaN}', '{"y":3}']
)
async def test_invalid_structured_input(hass, configure, context, bad, caplog):
    entry = await configure("Stable")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "rich",
            "delivery": "hybrid",
            "lean_template": bad,
            "rich_template": '{"y": "private-value"}',
        },
    )
    ctx = context()
    source = (await llm.async_get_api(hass, DOMAIN, ctx)).api
    assert await source.async_get_turn_context(ctx) == ""
    assert "private-value" not in caplog.text
