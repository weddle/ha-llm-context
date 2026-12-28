"""Exercise the unmodified matt123p bridge with synthetic HA runs and a local socket."""

import asyncio
import json
from importlib import import_module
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

package = pytest.importorskip(
    "custom_components.gemini_live",
    reason="Add the matt123p v1.0.14 checkout root to PYTHONPATH for the bridge tests",
    exc_type=ModuleNotFoundError,
)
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
        self.events = []

    async def close(self):
        self.closed = True

    async def send_json(self, frame):
        kind = frame["type"]
        self.events.append(kind)
        if kind == "session.update":
            self.updates.append(frame["session"])
            self.incoming.put_nowait({"type": "session.updated"})
        if kind == "response.create":
            for event in (
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "Test request",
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
    assert original.closed and len(voice.sockets) == 2
    assert "Room=Kitchen count=3" in voice.sockets[-1].updates[0]["instructions"]
    await voice.speak("second", show.id)
    assert len(voice.sockets) == 3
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
