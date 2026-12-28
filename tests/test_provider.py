"""Real template, registry, LLM, config-flow and lifecycle tests."""

import asyncio
import json

import probatio
import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import llm, selector

from custom_components.llm_context import CONF_TEMPLATE, DOMAIN
from custom_components.llm_context.config_flow import DEFAULT_TEMPLATE


async def test_setup_options_and_unload(hass, configure, context):
    entry = await configure("before")
    ctx = context()
    apis = [a for a in llm.async_get_apis(hass) if a.id == DOMAIN]
    assert len(apis) == 1 and apis[0].name == "Context Provider"
    assert entry.options[CONF_TEMPLATE] == "before"
    assert (await llm.async_get_api(hass, DOMAIN, ctx)).api_prompt == "before"
    duplicate = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert duplicate["type"] is FlowResultType.ABORT
    options = hass.config_entries.options
    form = await options.async_init(entry.entry_id)
    schema = form["data_schema"]
    assert isinstance(schema.schema[CONF_TEMPLATE], selector.TemplateSelector)
    assert next(iter(schema.schema)).description["suggested_value"] == "before"
    update = await options.async_configure(
        form["flow_id"], {CONF_TEMPLATE: "{{ request_language }}"}
    )
    assert update["type"] is FlowResultType.CREATE_ENTRY
    assert (await llm.async_get_api(hass, DOMAIN, ctx)).api_prompt == "en"
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert (await llm.async_get_api(hass, DOMAIN, ctx)).api_prompt == "en"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert all(a.id != DOMAIN for a in llm.async_get_apis(hass))


async def test_setup_rejects_invalid_syntax(hass):
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    schema = form["data_schema"]
    assert isinstance(schema.schema[CONF_TEMPLATE], selector.TemplateSelector)
    with pytest.raises(probatio.Invalid):
        schema({CONF_TEMPLATE: "{% if %}"})
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_defaults_do_not_send_ids(hass, configure, satellite, context):
    entry = await configure(DEFAULT_TEMPLATE)
    show = satellite(entry, "Room speaker", "Office", "Upper")
    api = await llm.async_get_api(hass, DOMAIN, context(show.id, "nl", "private-user"))
    assert '"Office"' in api.api_prompt and '"Upper"' in api.api_prompt
    assert '"nl"' in api.api_prompt
    assert show.id not in api.api_prompt and "private-user" not in api.api_prompt


async def test_native_helpers_and_mutable_state(hass, configure, context, satellite):
    entry = await configure("""
    {{ [origin_device_name, origin_device_id, origin_area_id, origin_area_name,
        origin_floor_id, origin_floor_name, request_language, request_user_id,
        area_name(origin_device_id), floor_name(origin_device_id),
        device_attr(origin_device_id, "name"), states("zone.home"),
        state_attr("weather.home","temperature"), now().year] | to_json }}
    """)
    show = satellite(entry, "Crown", "Kitchen", "Ground", "Kitchen Show")
    ctx = context(show.id, "es", "example-user")
    hass.states.async_set("zone.home", "2")
    hass.states.async_set("weather.home", "rainy", {"temperature": 14})
    first = await llm.async_get_api(hass, DOMAIN, ctx)
    assert first.llm_context is ctx and first.tools == []
    values = json.loads(first.api_prompt)
    assert values[:-1] == [
        "Kitchen Show",
        show.id,
        show.area_id,
        "Kitchen",
        "ground",
        "Ground",
        "es",
        "example-user",
        "Kitchen",
        "Ground",
        "Crown",
        "2",
        14,
    ]
    assert isinstance(values[-1], int)
    hass.states.async_set("zone.home", "3")
    dr.async_get(hass).async_update_device(show.id, name_by_user="New name")
    second = await llm.async_get_api(hass, DOMAIN, ctx)
    assert json.loads(second.api_prompt)[0] == "New name"
    assert json.loads(second.api_prompt)[-3] == "3"
    assert first is not second and json.loads(first.api_prompt) == values


async def test_missing_origin_and_registries(hass, configure, context, satellite):
    entry = await configure("""{{ [origin_device_id, origin_device_name,
    origin_area_name, origin_floor_name, request_language, request_user_id] | to_json }}""")
    loose = satellite(entry, "Unassigned")
    dot = satellite(entry, "Dot", "Study")
    for identifier, name, area in [
        (loose.id, "Unassigned", None),
        (dot.id, "Dot", "Study"),
        ("removed", None, None),
        (None, None, None),
    ]:
        result = await llm.async_get_api(hass, DOMAIN, context(identifier, None))
        assert json.loads(result.api_prompt) == [
            identifier,
            name,
            area,
            None,
            None,
            None,
        ]


async def test_overlapping_satellites(hass, configure, context, satellite):
    entry = await configure(
        "{{ origin_device_name }}|{{ origin_area_name }}|{{ origin_floor_name }}|{{ request_language }}|{{ request_user_id }}"
    )
    show = satellite(entry, "Crown", "Kitchen", "Ground")
    dot = satellite(entry, "Dot", "Office", "Upper")

    async def ask(i):
        device, lang, expected = (
            (show, "en", "Crown|Kitchen|Ground|en")
            if i % 2
            else (dot, "de", "Dot|Office|Upper|de")
        )
        ctx = context(device.id, lang, f"user-{i}")
        result = await llm.async_get_api(hass, DOMAIN, ctx)
        await asyncio.sleep(0)
        assert result.api_prompt == f"{expected}|user-{i}"
        assert result.llm_context is ctx and result.tools == []

    await asyncio.gather(*(ask(i) for i in range(100)))


@pytest.mark.parametrize(
    "source,expected",
    [
        ("{{ 7 * 6 }}", "42"),
        ("{{ false }}", "False"),
        ("{{ none }}", "None"),
        ("{{ states('sensor.missing') }}", "unknown"),
        ("{{ '' }}", ""),
    ],
)
async def test_text_is_always_text(hass, configure, context, source, expected):
    await configure(source)
    assert (await llm.async_get_api(hass, DOMAIN, context())).api_prompt == expected


async def test_failed_render_is_local_and_recovers(hass, configure, context, caplog):
    entry = await configure(
        "{{ 'secret-text' if request_user_id else missing.variable }}"
    )
    assert (
        await llm.async_get_api(hass, DOMAIN, context(user="private-user"))
    ).api_prompt == "secret-text"
    result = await llm.async_get_api(hass, DOMAIN, context())
    assert result.api_prompt == "" and result.tools == []
    assert "omitting context" in caplog.text
    assert "secret-text" not in caplog.text and "private-user" not in caplog.text
    assert (
        await llm.async_get_api(hass, DOMAIN, context(user="other"))
    ).api_prompt == "secret-text"
    hass.config_entries.async_update_entry(entry, options={CONF_TEMPLATE: "{{"})
    assert (await llm.async_get_api(hass, DOMAIN, context())).api_prompt == ""


@pytest.mark.parametrize("source", ["The bin goes out Tuesdays.", "{{ 1/0 }}"])
async def test_zero_tools_merge(hass, controls, configure, context, satellite, source):
    entry = await configure(source)
    ctx = context(satellite(entry, "Crown", "Kitchen", "Downstairs").id)
    native = await llm.async_get_api(hass, controls, ctx)
    assert "You MUST use the provided tool" in native.api_prompt
    assert "Kitchen" in native.api_prompt
    tools = [t.name for t in native.tools]
    assert "homeassistant__GetLiveContext" in tools and "intent__HassTurnOn" in tools
    for ids in ([controls, DOMAIN], [DOMAIN, controls]):
        merged = await llm.async_get_api(hass, ids, ctx)
        assert [t.name for t in merged.tools] == tools
        assert native.api_prompt in merged.api_prompt
        assert ("Tuesdays" in merged.api_prompt) == ("Tuesdays" in source)


async def test_child_inherits_area(hass, configure, context, satellite):
    entry = await configure(
        "{{ origin_device_name }} in {{ origin_area_name }} on {{ origin_floor_name }}"
    )
    parent = satellite(entry, "Parent", "Library", "Upstairs")
    child = dr.async_get(hass).async_get_or_create_child(
        config_entry_id=entry.entry_id,
        parent_device_id=parent.id,
        identifiers={("esphome", "child")},
        name="Satellite",
    )
    assert child.area_id is None
    api = await llm.async_get_api(hass, DOMAIN, context(child.id))
    assert api.api_prompt == "Satellite in Library on Upstairs"


async def test_native_chat_log_caches_for_same_agent_and_origin(
    hass, configure, context, satellite
):
    from homeassistant.components.conversation.chat_log import ChatLog

    entry = await configure(
        "count={{ states('zone.home') }} room={{ origin_area_name }}"
    )
    show = satellite(entry, "Show", "Kitchen")
    dot = satellite(entry, "Dot", "Study")
    log = ChatLog(hass, "synthetic")

    async def get_prompt(device):
        ctx = context(device.id)
        ctx.agent_id = "conversation.synthetic"
        await log.async_provide_llm_data(
            ctx, DOMAIN, "Language={{ llm_context.language }}"
        )
        return log.content[0].content

    hass.states.async_set("zone.home", "1")
    first = await get_prompt(show)
    assert "count=1 room=Kitchen" in first and "Language=en" in first
    hass.states.async_set("zone.home", "2")
    assert await get_prompt(show) == first
    assert "count=2 room=Study" in await get_prompt(dot)
