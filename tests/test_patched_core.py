"""Invoke the native OpenAI conversation entity against an in-process fake."""

import copy
from types import SimpleNamespace

import pytest
from homeassistant.components import conversation
from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT
from homeassistant.core import Context
from homeassistant.helpers import llm

from custom_components.llm_context import DOMAIN

if not hasattr(llm.APIInstance, "async_get_turn_context"):
    pytest.skip("Requires the optional Core patch", allow_module_level=True)

from homeassistant.components.openai_conversation import entity
from homeassistant.components.openai_conversation.conversation import (
    OpenAIConversationEntity,
)


@pytest.fixture
async def chat(hass, controls, request):
    sent = []

    async def create(**kwargs):
        sent.append(copy.deepcopy(kwargs))

        async def stream():
            if getattr(request, "param", None) == "command" and len(sent) == 1:
                yield entity.ResponseOutputItemAddedEvent.model_construct(
                    item=entity.ResponseFunctionToolCall.model_construct(
                        call_id="test-call",
                        name="intent__HassTurnOn",
                        arguments='{"name":"desk"}',
                    )
                )
                yield entity.ResponseFunctionCallArgumentsDoneEvent.model_construct()
                return
            yield entity.ResponseOutputItemAddedEvent.model_construct(
                item=entity.ResponseOutputMessage.model_construct()
            )
            yield entity.ResponseTextDeltaEvent.model_construct(
                delta="Synthetic answer"
            )

        return stream()

    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(responses=SimpleNamespace(create=create))
    )
    settings = {CONF_LLM_HASS_API: [controls, DOMAIN], CONF_PROMPT: "Be brief."}
    agent = OpenAIConversationEntity(
        entry,
        SimpleNamespace(
            subentry_id="demo",
            data=settings,
            title="Test",
            subentry_type="conversation",
        ),
    )
    agent.hass = hass
    agent.entity_id = "conversation.demo"
    log = conversation.ChatLog(hass, "test")

    async def send(device=None, text="How many?"):
        message = conversation.ConversationInput(
            text=text,
            context=Context(),
            conversation_id="test",
            device_id=device,
            satellite_id=None,
            language="en",
            agent_id=agent.entity_id,
        )
        log.async_add_user_content(conversation.UserContent(content=message.text))
        result = await agent._async_handle_message(message, log)
        assert result.response.speech["plain"]["speech"] == "Synthetic answer"
        return sent[-1]

    send.requests = sent
    return send, log, settings


async def test_native_two_turns(hass, chat, configure, controls, satellite):
    entry = await configure("Stable")
    show = satellite(entry, "Show", "Study")
    dot = satellite(entry, "Dot", "Kitchen")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "native",
            "rich_devices": [show.id],
            "lean_template": "{{origin_area_name}}",
            "rich_template": "reading={{states('zone.home')}}",
        },
    )
    send, log, settings = chat
    hass.states.async_set("zone.home", "1")
    first = await send(show.id)
    api = log.llm_api
    hass.states.async_set("zone.home", "2")
    second = await send(show.id)
    assert api is log.llm_api
    assert first["tools"] == second["tools"]
    assert first["input"][0] == second["input"][0]
    assert first["input"][-2]["content"].endswith("Study\nreading=1")
    assert second["input"][-2]["content"].endswith("Study\nreading=2")
    assert [item["role"] for item in second["input"]] == [
        "developer",
        "user",
        "assistant",
        "developer",
        "user",
    ]
    assert second["input"][-1]["content"] == "How many?"
    assert "reading=1" not in str(second) and "reading=" not in str(log.as_dict())
    assert "You MUST use" not in first["input"][0]["content"]
    assert "intent__HassTurnOn" in str(first["tools"])
    third = await send(dot.id)
    assert "reading=" not in str(third)
    assert "You MUST use" in third["input"][0]["content"]
    settings[CONF_LLM_HASS_API] = [DOMAIN, controls]
    assert "reading=2" in str(await send(show.id))
    assert await hass.config_entries.async_unload(entry.entry_id)
    fallback = await send(show.id)
    assert "Stable" not in str(fallback) and "reading=" not in str(fallback)
    assert "intent__HassTurnOn" in str(fallback["tools"])
    assert "You MUST use" in fallback["input"][0]["content"]


async def test_native_no_stale_observations(hass, chat, configure):
    entry = await configure("Stable")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "lean",
            "lean_template": "{{ 'test reading' if is_state('zone.home','1') else missing.variable }}",
        },
    )
    send, log, _ = chat
    hass.states.async_set("zone.home", "1")
    assert "test reading" in str(await send())
    hass.states.async_set("zone.home", "2")
    after = await send()
    assert "test reading" not in str(after) and "test reading" not in str(log.as_dict())
    assert after["input"][-2]["role"] == "assistant"
    assert "intent__HassTurnOn" in str(after["tools"])


async def test_native_profile_change_and_reload(hass, chat, configure):
    entry = await configure("Original guide")
    send, log, _ = chat

    def set_profile(profile):
        hass.config_entries.async_update_entry(
            entry,
            options={
                "template": "Original guide",
                "profile": profile,
                "lean_template": "Room reading",
            },
        )

    assert "Original guide" in str(await send())
    set_profile("native")
    assert "Original guide" not in str(await send())
    set_profile("lean")
    assert "Room reading" in str(await send())
    previous = log.llm_api
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert "Room reading" in str(await send())
    assert previous is not log.llm_api
    set_profile("native")
    after = await send()
    assert "Room reading" not in str(after)
    assert "Original guide" not in str(after)
    assert "You MUST use" in after["input"][0]["content"]


async def test_native_zero_tools_and_unselected_provider(
    hass, chat, configure, controls
):
    entry = await configure("Stable")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "rich",
            "rich_template": "Synthetic observation",
        },
    )
    send, _, settings = chat
    settings[CONF_LLM_HASS_API] = [DOMAIN]
    message = await send()
    assert message["input"][-2]["content"].endswith("Synthetic observation")
    assert "Current time is" not in message["input"][0]["content"]
    assert "Current time is" in message["input"][-2]["content"]
    assert not message.get("tools")
    settings[CONF_LLM_HASS_API] = [controls]
    control_only = await send()
    assert "Synthetic observation" not in str(control_only)
    assert "You MUST use" in control_only["input"][0]["content"]
    settings[CONF_LLM_HASS_API] = []
    plain = await send()
    assert "Synthetic observation" not in str(plain)
    assert not plain.get("tools")


@pytest.mark.parametrize("chat", ["command"], indirect=True)
async def test_command_then_followup(hass, configure, chat, monkeypatch):
    """A tool continuation keeps the initial reading. The next question sees HA again."""
    entry = await configure("Guide")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Guide",
            "profile": "lean",
            "lean_template": "desk={{ states('light.desk') }}",
        },
    )

    async def simulate_device(self, tool_input):
        assert tool_input.tool_name == "intent__HassTurnOn"
        hass.states.async_set("light.desk", "on")
        return llm.ToolResult(data={"accepted": True})

    monkeypatch.setattr(llm.APIInstance, "async_call_tool", simulate_device)
    send, log, _ = chat
    await send(text="Turn on the desk light.")
    initial, continuation = send.requests
    assert initial["input"][-2]["content"].endswith("desk=off")
    assert str(continuation["input"]).count("desk=off") == 1
    assert "desk=on" not in str(continuation)
    assert continuation["input"][-1]["type"] == "function_call_output"
    assert "accepted" in continuation["input"][-1]["output"]
    followup = await send(text="Is it on now?")
    assert followup["input"][-2]["content"].endswith("desk=on")
    assert "desk=off" not in str(followup) and "desk=" not in str(log.as_dict())
