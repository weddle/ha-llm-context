"""Exercise the upstream and forked GPT Realtime paths with synthetic HA runs and a local socket."""

import asyncio
import json
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from homeassistant.components.assist_pipeline.pipeline import (
    KEY_ASSIST_PIPELINE,
    PipelineEvent,
    PipelineEventType,
)
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context
from homeassistant.helpers import chat_session

from custom_components.llm_context import DOMAIN, ContextProvider

if find_spec("custom_components.gemini_live") is None:
    pytest.skip(
        "Add ha-gemini-live to PYTHONPATH for adapter tests", allow_module_level=True
    )
package = import_module("custom_components.gemini_live")
stt = import_module(f"{package.__name__}.stt")
config_flow = import_module(f"{package.__name__}.config_flow")
const = import_module(f"{package.__name__}.const")
runtime = import_module(f"{package.__name__}.runtime")


class Socket:
    """A deterministic Realtime peer. Keep instructions and event types only."""

    def __init__(self):
        self.closed = False
        self.incoming = asyncio.Queue()
        self.updates = []
        self.items = []
        self.events = []

    async def close(self):
        self.closed = True

    async def send_json(self, frame):
        kind = frame["type"]
        self.events.append(kind)
        if kind == "conversation.item.create":
            self.items.append(frame["item"])
            if "id" in frame["item"]:
                self.incoming.put_nowait(
                    {"type": "conversation.item.added", "item": frame["item"]}
                )
        if kind == "session.update":
            self.updates.append(frame["session"])
            self.incoming.put_nowait(
                {"type": "session.updated", "session": frame["session"]}
            )
        if kind == "response.create":
            for event in (
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "Test request",
                },
                {
                    "type": "response.output_audio_transcript.delta",
                    "delta": "Synthetic answer",
                },
                {"type": "response.output_audio.delta", "delta": "AAAAAA=="},
                {
                    "type": "response.done",
                    "response": {"status": "completed", "output": []},
                },
            ):
                self.incoming.put_nowait(event)

    async def receive(self):
        return SimpleNamespace(
            type=WSMsgType.TEXT, data=json.dumps(await self.incoming.get())
        )


@pytest.fixture
async def voice(hass, monkeypatch):
    assert (
        json.loads(Path(package.__file__).with_name("manifest.json").read_text())[
            "version"
        ]
        == "1.0.14"
    )
    sockets = []

    async def connect(*args, **kwargs):
        socket = Socket()
        sockets.append(socket)
        return socket

    client = SimpleNamespace(ws_connect=connect)
    monkeypatch.setattr(stt, "async_get_clientsession", lambda _hass: client)
    monkeypatch.setattr(
        import_module(f"{package.__name__}.conversation"),
        "async_get_clientsession",
        lambda _hass: client,
    )
    settings = {
        stt.CONF_API_KEY: "offline-test",
        stt.CONF_VOICE: const.OPENAI_DEFAULT_VOICE,
        stt.CONF_MODEL: const.OPENAI_DEFAULT_MODEL,
        CONF_LLM_HASS_API: [DOMAIN],
        stt.CONF_ENCOURAGE_WEB_SEARCH: False,
        stt.CONF_SUPPORT_BARGE_IN: False,
    }
    entry = SimpleNamespace(entry_id="test", title="Test", data=settings, options={})
    entity = stt.GPTRealtimeSTT(entry)
    entity.hass = hass
    entity.entity_id = "stt.offline"
    manager = runtime.LiveSessionManager()
    hass.data[stt.DOMAIN] = {
        entry.entry_id: {
            stt.GEMINI_SESSION_MANAGER_KEY: manager,
            stt.GEMINI_TURN_STORE_KEY: runtime.TurnStore(),
        }
    }
    runs = {}
    debug = {}
    hass.data[KEY_ASSIST_PIPELINE] = SimpleNamespace(
        pipeline_runs=SimpleNamespace(_pipeline_runs={"test": runs}),
        pipeline_debug={"test": debug},
    )

    async def silence():
        yield bytes(3200)

    async def speak(conversation, device, user=None):
        # In HA the STT start event immediately precedes async_process_audio_stream.
        run_id = str(len(debug))
        events = [
            PipelineEvent(
                PipelineEventType.RUN_START, {"conversation_id": conversation}
            ),
            PipelineEvent(PipelineEventType.STT_START, {"engine": entity.entity_id}),
        ]
        runs[run_id] = SimpleNamespace(
            id=run_id,
            pipeline=SimpleNamespace(id="test"),
            _device_id=device,
            context=Context(user_id=user),
        )
        debug[run_id] = SimpleNamespace(events=events)
        async with asyncio.timeout(5):
            result = await entity.async_process_audio_stream(
                SimpleNamespace(language="en"), silence()
            )
            events.append(PipelineEvent(PipelineEventType.STT_END))
            assert result.result == stt.SpeechResultState.SUCCESS
            assert result.text == "Test request"
            if task := manager._active_turn_tasks.get(conversation):
                await task

    try:
        yield SimpleNamespace(
            settings=settings, sockets=sockets, speak=speak, entity=entity
        )
    finally:
        await manager.async_close_all()


async def test_bridge_selector(hass, configure, controls):
    await configure("Test")
    ids = [controls, DOMAIN]
    schema = config_flow._provider_schema(
        const.PROVIDER_OPENAI, config={CONF_LLM_HASS_API: ids}, hass=hass
    )
    select = schema.schema[CONF_LLM_HASS_API]
    assert select.config["multiple"]
    labels = {option["value"]: option["label"] for option in select.config["options"]}
    assert labels[DOMAIN] == "Context Provider" and labels[controls] == "Device control"
    assert select(ids) == ids


async def test_voice_session_refresh(hass, configure, controls, voice, satellite):
    entry = await configure(
        "Room={{ origin_area_name }} count={{ states('zone.home') }}"
    )
    show = satellite(entry, "Show", "Kitchen")
    voice.settings[CONF_LLM_HASS_API] = [controls, DOMAIN]
    hass.states.async_set("zone.home", "2")
    await voice.speak("first", show.id)
    [original] = voice.sockets
    [session] = original.updates
    instructions = session["instructions"]
    assert "Room=Kitchen count=2" in instructions
    assert "Always call the appropriate tool" in instructions
    assert "You MUST use the provided tool" in instructions
    names = {t["name"] for t in session["tools"]}
    assert {"homeassistant__GetLiveContext", "intent__HassTurnOn"} <= names
    assert original.events[0] == "session.update"
    assert "conversation.item.create" not in original.events
    await voice.speak("first", show.id)
    assert voice.sockets == [original] and len(original.updates) == 1
    assert original.events.count("response.create") == 2
    hass.states.async_set("zone.home", "3")
    await voice.speak("first", show.id)
    if hasattr(
        import_module(f"{package.__name__}.openai").OpenAIRealtimeSession,
        "async_update_instructions",
    ):
        assert not original.closed and len(voice.sockets) == 1
        assert len(original.updates) == 2
    else:
        assert original.closed and len(voice.sockets) == 2
    assert "Room=Kitchen count=3" in voice.sockets[-1].updates[-1]["instructions"]
    previous = len(voice.sockets)
    await voice.speak("second", show.id)
    assert len(voice.sockets) == previous + 1
    assert "Room=Kitchen count=3" in voice.sockets[-1].updates[0]["instructions"]


async def test_prompt_alone_on_simultaneous_runs(voice, configure, satellite):
    entry = await configure("Origin={{ origin_area_name }}/{{ request_user_id }}")
    a = satellite(entry, "Show", "Kitchen")
    b = satellite(entry, "Dot", "Study")
    voice.settings[stt.CONF_SYSTEM_INSTRUCTION] = "House guide. {{ 7*6 }}"
    await asyncio.gather(
        voice.speak("a", a.id, "alpha"), voice.speak("b", b.id, "beta")
    )
    assert len(voice.sockets) == 2
    for socket in voice.sockets:
        [session] = socket.updates
        assert {t["name"] for t in session["tools"]} == {stt.END_CONVERSATION_TOOL_NAME}
        assert session["instructions"].startswith("House guide. {{ 7*6 }}")
        assert "Always call the appropriate tool" not in session["instructions"]
    prompts = [socket.updates[0]["instructions"] for socket in voice.sockets]
    assert sum("Origin=Kitchen/alpha" in p and "beta" not in p for p in prompts) == 1
    assert sum("Origin=Study/beta" in p and "alpha" not in p for p in prompts) == 1


async def test_failed_context_keeps_controls(voice, configure, controls):
    await configure("{{ 1/0 }}")
    voice.settings[CONF_LLM_HASS_API] = [DOMAIN, controls]
    voice.settings[stt.CONF_SYSTEM_INSTRUCTION] = "Use the house guide."
    await voice.speak("missing", None)
    [session] = voice.sockets[0].updates
    assert session["instructions"].startswith("Use the house guide.")
    assert "You MUST use the provided tool" in session["instructions"]
    assert "1/0" not in session["instructions"]
    assert "intent__HassTurnOn" in {t["name"] for t in session["tools"]}


async def test_repeat_inside_one_ha_chat(
    hass, voice, configure, satellite, monkeypatch
):
    """A fresh API request and a fresh WebSocket are separate decisions."""
    entry = await configure("A stable guide for {{ origin_device_name }}.")
    show = satellite(entry, "Show")
    renders = []
    original = ContextProvider.async_get_api_instance

    async def observe(self, llm_context):
        result = await original(self, llm_context)
        renders.append(result.api_prompt)
        return result

    monkeypatch.setattr(ContextProvider, "async_get_api_instance", observe)
    with chat_session.async_get_chat_session(hass, context=None) as chat:
        await voice.speak(chat.conversation_id, show.id)
    with chat_session.async_get_chat_session(
        hass, chat.conversation_id, context=None
    ) as followup:
        assert followup is chat
        await voice.speak(followup.conversation_id, show.id)
    assert renders == ["A stable guide for Show."] * 2
    [socket] = voice.sockets
    assert len(socket.updates) == 1 and socket.events.count("response.create") == 2
    assert not socket.closed
    chat.async_cleanup()
    await hass.async_block_till_done()
    assert socket.closed


async def test_stock_core_uses_separate_stt_turns(voice):
    """The pinned release gates in-stream interruption on two Core APIs."""
    voice.settings[stt.CONF_SUPPORT_BARGE_IN] = True
    assert not stt.supports_tts_interruption()
    assert not voice.entity._effective_support_barge_in()


def _require_fork():
    if not getattr(stt.GPTRealtimeSTT, "supports_turn_context", False):
        pytest.skip("Requires the fork's turn-context adapter")


@pytest.mark.parametrize("reverse", [False, True])
async def test_turn_delivery(hass, configure, controls, voice, satellite, reverse):
    _require_fork()
    entry = await configure("Guide")
    show = satellite(entry, "Show", "Office")
    dot = satellite(entry, "Dot", "Bedroom")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Guide",
            "profile": "native",
            "rich_devices": [show.id],
            "lean_template": "{{ origin_area_name }}",
            "rich_template": "{{ ('value=' ~ states('zone.home')) if has_value('zone.home') else missing.variable }}",
        },
    )
    voice.settings[CONF_LLM_HASS_API] = (
        [DOMAIN, controls] if reverse else [controls, DOMAIN]
    )
    for value in ["0", "2", "unavailable", "3"]:
        hass.states.async_set("zone.home", value)
        await voice.speak("same", show.id)
    [ws] = voice.sockets
    [first] = ws.updates
    assert "You MUST use the provided tool" not in first["instructions"]
    assert "Always call the appropriate tool" not in first["instructions"]
    assert "always call the intent tools" in first["instructions"]
    assert "value=" not in str(first)
    assert [i["role"] for i in ws.items] == ["system"] * 4
    texts = [i["content"][0]["text"] for i in ws.items]
    assert texts[0].endswith("Office\nvalue=0")
    assert texts[1].endswith("Office\nvalue=2")
    assert "No current observations" in texts[2] and "value=" not in texts[2]
    assert texts[3].endswith("Office\nvalue=3")
    assert ws.events.count("response.create") == 4
    assert all(
        ws.events[i + 1] == "input_audio_buffer.append"
        for i, e in enumerate(ws.events)
        if e == "conversation.item.create"
    )
    await voice.speak("same", dot.id)
    assert ws.closed
    new = voice.sockets[-1]
    assert (
        new.items == []
        and "You MUST use the provided tool" in new.updates[0]["instructions"]
    )
    assert "Guide" not in new.updates[0]["instructions"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await voice.speak("same", dot.id)
    assert voice.sockets[-1].items == []
    assert "intent__HassTurnOn" in str(voice.sockets[-1].updates[0]["tools"])


async def test_typed_turn_uses_same_source(hass, configure, voice, controls):
    _require_fork()
    from homeassistant.components import conversation

    entry = await configure("Stable")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "static",
            "lean_agents": ["conversation.demo"],
            "lean_template": "Typed value={{ states('zone.home') }}",
        },
    )
    mod = import_module(f"{package.__name__}.conversation")
    voice.settings[CONF_LLM_HASS_API] = [controls, DOMAIN]
    voice.settings[stt.CONF_SYSTEM_INSTRUCTION] = "My own instructions about Gemini."
    agent = mod.GPTRealtimeConversationAgent(hass, voice.entity.entry)
    agent.entity_id = "conversation.demo"
    log = conversation.ChatLog(hass, "typed")
    for value in ("1", "2"):
        hass.states.async_set("zone.home", value)
        text = f"Ask {value} about Gemini"
        request = conversation.ConversationInput(
            text=text,
            context=Context(),
            conversation_id="typed",
            device_id=None,
            satellite_id=None,
            language="en",
            agent_id=agent.entity_id,
        )
        log.async_add_user_content(conversation.UserContent(content=text))
        result = await agent._async_handle_message(request, log)
        assert result.response.speech["plain"]["speech"] == "Synthetic answer"
    [ws] = voice.sockets
    assert len(ws.updates) == 1
    assert ws.updates[0]["instructions"].startswith("My own instructions about Gemini.")
    assert [i["role"] for i in ws.items] == ["system", "user"] * 2
    assert ws.items[0]["content"][0]["text"].endswith("Typed value=1")
    assert ws.items[2]["content"][0]["text"].endswith("Typed value=2")
    assert ws.items[3]["content"][0]["text"] == "Ask 2 about Gemini"
    assert "Typed value" not in str(log.as_dict())


async def test_real_agent_selection_and_downgrade(hass, configure, controls, voice):
    _require_fork()
    from homeassistant.helpers import entity_registry as er

    entry = await configure("House guide")
    registered = er.async_get(hass).async_get_or_create(
        "conversation", stt.DOMAIN, f"{voice.entity.entry.entry_id}_conversation"
    )
    voice.settings[CONF_LLM_HASS_API] = [controls, DOMAIN]
    options = {
        "template": "House guide",
        "profile": "native",
        "lean_agents": [registered.entity_id],
        "lean_template": "Agent={{ request_agent_id }}",
    }
    hass.config_entries.async_update_entry(entry, options=options)
    await voice.speak("same", None)
    [ws] = voice.sockets
    assert registered.entity_id in ws.items[0]["content"][0]["text"]
    options = {**options, "lean_agents": []}
    hass.config_entries.async_update_entry(entry, options=options)
    await voice.speak("same", None)
    assert ws.closed
    assert voice.sockets[-1].items == []
    assert "House guide" not in voice.sockets[-1].updates[0]["instructions"]


@pytest.mark.parametrize("delivery", ["incremental", "hybrid"])
async def test_json_turns(hass, configure, controls, voice, delivery):
    _require_fork()
    entry = await configure("Stable")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "template": "Stable",
            "profile": "lean",
            "delivery": delivery,
            "lean_template": """{{ {'time':'14:36','temperature':71,'light':states('light.desk')} | to_json }}""",
        },
    )
    voice.settings[CONF_LLM_HASS_API] = [controls, DOMAIN]
    for state in ("off", "on", "unavailable", "on", "on", "on"):
        hass.states.async_set("light.desk", state)
        await voice.speak("shared", None)
    [ws] = voice.sockets
    assert len(ws.updates) == 1
    assert "temperature" not in ws.updates[0]["instructions"].split("Stable")[-1]
    rows = [json.loads(i["content"][0]["text"].split("\n", 1)[1]) for i in ws.items]
    assert rows[0]["snapshot"]["light"] == "off"
    assert rows[1]["delta"] == {"time": "14:36", "light": "on"}
    assert rows[2]["remove"] == ["light"]
    assert rows[3]["delta"]["light"] == "on"
    assert rows[4]["delta"] == {"time": "14:36"}
    assert ("snapshot" in rows[5]) == (delivery == "hybrid")
