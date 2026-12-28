"""Exercise the examples against the installed Home Assistant template engine."""

from pathlib import Path

from homeassistant.helpers import llm

from custom_components.llm_context import DOMAIN

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


async def test_routines(hass, configure, satellite, context):
    entry = await configure((EXAMPLES / "routines.jinja").read_text())
    show = satellite(entry, "Show", "Kitchen")
    for device in (show.id, None):
        api = await llm.async_get_api(hass, DOMAIN, context(device))
        assert "Tuesday" in api.api_prompt
        assert ("compost" in api.api_prompt) is bool(device)
        assert "Local day is" in api.api_prompt


async def test_snapshot(hass, configure, satellite, context):
    entry = await configure((EXAMPLES / "snapshot.jinja").read_text())
    show = satellite(entry, 'Kitchen "Show"', "Kitchen", "Ground")
    ctx = context(show.id, "en", "private-user")
    hass.states.async_set("zone.home", "unknown")
    hass.states.async_set("weather.home", "unavailable")
    missing = (await llm.async_get_api(hass, DOMAIN, ctx)).api_prompt
    assert 'Room = "Kitchen"' in missing and 'Floor = "Ground"' in missing
    assert 'Speaker = "Kitchen \\"Show\\""' in missing
    assert show.id not in missing and "private-user" not in missing
    for unwanted in (
        "Tracked people",
        "Weather",
        "Night mode",
        "None",
        "unknown",
        "unavailable",
    ):
        assert unwanted not in missing
    hass.states.async_set("zone.home", "0")
    hass.states.async_set(
        "weather.home", "sunny", {"temperature": 0, "temperature_unit": "C"}
    )
    hass.states.async_set("input_boolean.night_mode", "off")
    actual = (await llm.async_get_api(hass, DOMAIN, ctx)).api_prompt
    assert 'home zone = "0"' in actual and 'Weather condition = "sunny"' in actual
    assert 'Outdoor temperature = 0.0 "C"' in actual and 'Night mode = "off"' in actual


async def test_rich_observations(hass, configure, satellite, context):
    entry = await configure("Fixed instructions")
    show = satellite(entry, "Show", "Kitchen")
    ctx = context(show.id, "en", "private-user")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Fixed instructions",
            "profile": "rich",
            "rich_template": (EXAMPLES / "observations.jinja").read_text(),
        },
    )
    source = (await llm.async_get_api(hass, DOMAIN, ctx)).api
    hass.states.async_set("zone.home", "unknown")
    hass.states.async_set("weather.home", "unavailable")
    result = await source.async_get_turn_context(ctx)
    assert "Kitchen" in result and "Local date and time" in result
    for missing in ("unknown", "unavailable", show.id, "private-user", "Night mode"):
        assert missing not in result
    hass.states.async_set("zone.home", "0")
    hass.states.async_set(
        "weather.home", "snowy", {"temperature": 0, "temperature_unit": "C"}
    )
    hass.states.async_set("input_boolean.night_mode", "off")
    result = await source.async_get_turn_context(ctx)
    assert "home zone = 0" in result and 'Weather condition = "snowy"' in result
    assert 'Outdoor temperature = 0.0 "C"' in result and 'Night mode = "off"' in result


async def test_json_delivery_flow(hass, configure, context):
    import json

    entry = await configure("Stable")
    manager = hass.config_entries.options
    form = await manager.async_init(entry.entry_id)
    await manager.async_configure(
        form["flow_id"],
        {
            "template": "Stable",
            "profile": "rich",
            "delivery": "hybrid",
            "lean_template": (EXAMPLES / "realtime-json.jinja").read_text(),
            "rich_template": '{"extra": false, "counter": 0, "missing":"unknown"}',
        },
    )
    ctx = context()
    source = (await llm.async_get_api(hass, DOMAIN, ctx)).api
    assert source.turn_context_delivery(ctx) == "hybrid"
    data = json.loads(await source.async_get_turn_context(ctx))
    assert set(data) == {"time", "extra", "counter"}
    assert data["extra"] is False and data["counter"] == 0
    hass.states.async_set(
        "sensor.example_outdoor_temperature", "0", {"unit_of_measurement": "°C"}
    )
    hass.states.async_set("input_boolean.example_night_mode", "off")
    data = json.loads(await source.async_get_turn_context(ctx))
    assert data["night_mode"] == "off" and data["outdoor"] == "0 °C"
