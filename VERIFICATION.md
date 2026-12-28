# Upstream baseline when the satellite listens again

These observations cover the original upstream code with the ordinary prompt field. The [feature branch guide](README.md#what-happens-on-a-follow-up) describes the implemented GPT Realtime and official OpenAI paths, including the separate per-turn message.

Checked 28 December 2026. The test target is Core **2026.12.3** and **matt123p/ha-gemini-live v1.0.14** using its GPT Realtime entities. All examples use invented household data and synthetic audio.

## One conversation, several turns

When an assistant asks “Which room?” and the satellite reopens the microphone for “The kitchen”, the answer starts a **second HA voice turn**. This can be part of the **same HA conversation** over the **same provider connection**. The wake word does not determine connection reuse. The integration asks for the context when listening starts, even before it knows what the person will say.

| Synthetic sequence | Context Provider | OpenAI WebSocket observed in the offline test |
| --- | --- | --- |
| First request, home-zone count 2 | Renders 2 | Opens A and sends instructions |
| Same conversation, next STT run, count still 2 | Renders again | Reuses A, no second setup |
| Same conversation, next STT run, count now 3 | Renders 3 | Closes A and opens B with the new instructions |
| Different HA conversation, count still 3 | Renders 3 | Opens its own connection C |

A fresh socket can lose the model’s earlier exchange. The HA conversation ID alone cannot restore it. In a second test, HA reused the very same chat session object for two turns. We counted **two API renders, one session setup and two response requests**. HA chat cleanup closed the connection.

**Listening and reconnecting are separate decisions.** In v1.0.14 the [question-only setting defaults to off](https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/const.py#L27-L34). The integration [requests another listening window](https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/runtime.py#L449-L465) unless the conversation is marked complete. With question-only enabled, the model must explicitly call `keep_listening` during that turn. The [end_conversation function](https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/stt.py#L1112-L1124) marks the chat complete. The satellite can also have its own follow-up rules. Starting another turn [clears these listening flags](https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/runtime.py#L402-L413). A healthy connection can still be reused.

### Why the next listening window counts

1. The custom integration [returns a conversation ID and a continue flag][continue]. [ESPHome forwards them][esp-end]. On a TECHO5 satellite using HA, [a requested reply][show-request] or [a configured follow-up][show-follow] opens another turn via the [HA backend][show-ha]. The direct TECHO5 realtime backend is a separate path that bypasses this component.
2. [ESPHome starts the next pipeline][esp-run]. [HA reuses a valid chat session][satellite] and passes the conversation ID and satellite device ID to the run. [The speech-to-text stage][core-stt] starts again. A separate wake word can also reuse a still-valid HA chat.
3. In [matt123p’s speech-to-text implementation][stt], the live model receives the audio directly. Each call loads the selected APIs with the current request context. The [session manager][acquire] takes a lock per conversation and compares a [signature of the entire live configuration][signature], including instructions. A single character can change the signature. [The OpenAI adapter][configure] sends the instructions on initial connection.
4. An interruption handled within one continuous audio stream would stay in the [same receive loop][interrupt]. It would not request another prompt. Stock Core 2026.12.3 fails the integration’s [interruption capability check][compat], so [this mode is disabled][gate] on the tested target. This is distinct from listening again after playback.

## Original proposal for upstream maintainers

This section describes a possible future change to **matt123p/ha-gemini-live**. The supplied Context Provider makes no changes to it.

- Keep the new HA turn and render once per turn. Use the same snapshot throughout that turn, including tool continuations. Treat live tool results as authoritative after an action. Never add the facts as synthetic user speech.
- In [runtime.py][acquire] distinguish a change in instructions from a change requiring a new connection. Keep the per-conversation lock. Reuse only within the same integration entry, conversation, device, user and permission scope. Reconnect on unsafe identity changes, tool or model changes, closed connections and other incompatible settings. Do not simply drop instructions from the signature, which would leave the previous facts active.
- Add an optional instruction-update operation to the [session interface][interface]. In [openai.py][configure], when only the prompt changes, send [OpenAI’s session.update][openai-update] with `session.type` set to `realtime` and `session.instructions` set to the **full replacement** including existing rules. Leave voice, model and tools alone. Serialize updates through one event reader at the turn boundary. Verify `session.updated` before relying on the new facts. Skip the update when identical. Bound the wait and reconnect with fresh instructions on failure. This can cost a network round trip when facts change, while preserving conversation history on success.
- A latency optimization for manual turn detection is [per-response instructions][openai-response]. This avoids a separate update acknowledgement. It requires overriding the full instructions on every applicable [response.create, including after tool outputs][create]. It does not cover automatic server-created responses. Prefer the simpler session update first.
- For Google Gemini, [gemini.py][gemini] uses a different protocol. Google documents [mid-session instruction updates][google-update] for supported models such as Gemini 4 Live and Gemini Live 1 on the relevant API. Gate on model and SDK capability. Keep the current reconnect fallback for unsupported models. The pinned [default Google model][models] is Gemini 3.1 Flash Live Preview. The GPT Realtime tests do not exercise Google’s network or SDK.
- Regression criteria for that future change include one socket and two instruction updates across the 2 → 3 case, no update for identical text, preserved earlier conversational context, no stale data after empty or failed rendering, clean handling of timeouts and late events, and no reuse across principals. Repeat for voice, typed turns, tool continuations and concurrent rooms.

## What already exists

**Core.** The [HA LLM API][docs] supports a prompt and tools. [Device control][assist] provides [room and floor guidance][location] when eligible and [a static inventory without current states][inventory]. [Its instructions][policy] require a live lookup for current values when entities are exposed. There is also a [date and time tool][time]. Agents using [HA’s chat log][native-template] can render Jinja in their own prompts. With a matching agent, user, device, APIs and extra prompt, [HA can reuse the previous prompt][cache]. We reproduced a cached count of 1 after a change to 2, then saw 2 on a switch to a different device.

**GPT Realtime in matt123p’s integration.** The [LLM API selector][selector] accepts multiple choices. The [default instructions][default] also direct the model to call tools for device states. A custom System instruction replaces that default. It is literal text on this voice path. It does not remove the separate Device control instruction. Fixed household facts can go there directly. For facts that depend on the device or HA state, [Core’s API merger][merged] keeps prompts even when a provider has zero tools. This also adds a generic heading with an empty tool list. The integration passes these prompts into [LiveConfig][live]. The [development branch checked on 28 December][head-stt] still appends this text and [compares configurations][head-runtime]. The tests use the release commit.

**[Tools for Assist 1.14.0][alternative]** is the closest HACS option found. Its [Home Control API][alternative-code] customizes the Assist prompt using Jinja and offers tool filtering. The author recommends choosing either Home Control or native Assist. Its [release manifest][alternative-manifest] includes additional dependencies. Consider this if changing the current-state policy while keeping HA action tools matters more than keeping native Device control selected. Review both the Home Control prompt and the GPT system instruction. Preserve action verification, exposure limits and live checks for security-sensitive or missing information. This alternative was source-reviewed only.

## Checks and limits

- Python 3.14.10 with real Core 2026.12.3, temporary configuration, synthetic registries and an offline WebSocket peer. **24 tests passed** with the pinned integration present. Standalone runs pass 18 tests and skip the optional bridge module.
- [Provider tests](tests/test_provider.py) exercise setup, options, unload, reload, syntax and render failures, native helpers, child devices, missing metadata, API merging in both orders, 100 concurrent lookups and Core caching. [Template tests](tests/test_examples.py) check both examples. [Realtime tests](tests/test_realtime.py) use the actual provider selector, GPT STT entity, session manager and OpenAI adapter. They verify outgoing instructions and unchanged native tools. With Context Provider alone, the tested configuration exposed only the integration’s own `end_conversation` function.
- Two overlapping synthetic runs using one STT entity and distinct conversation IDs sent the correct room and user to separate sockets. The provider holds no previous request state. [Upstream origin detection][origin] infers the latest matching active STT run from private HA data and can fall back to an unknown device. The provider cannot authenticate a speaker or correct a misidentified origin.
- A local timing sample rotated three configurations over 1,000 measured calls each after 50 warm-ups. The fixture contained one satellite, a light, a home zone, weather and a night-mode helper. Median times for `llm.async_get_api` were **0.058 ms** for Device control, **0.046 ms** for the example snapshot alone and **0.158 ms** for the combination. Five native tools remained five. The combined prompt grew from 1,471 to 1,972 characters including HA’s headings. These measurements cover local prompt construction only.
- HACS metadata, integration manifest and categories were checked locally against [HACS schemas][hacs]. A hosted HACS download, frontend interaction, model decisions, spoken latency, live memory retention, hardware and actual household data were outside the test. No external AI requests were made.

[acquire]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/runtime.py#L318-L349
[alternative]: https://github.com/skye-harris/llm_intents/blob/362e9b03ad05d4f4d4b7a92ebba75e5ba0d1e19c/README.md#L447-L457
[alternative-code]: https://github.com/skye-harris/llm_intents/blob/362e9b03ad05d4f4d4b7a92ebba75e5ba0d1e19c/custom_components/llm_intents/home_control.py#L48-L118
[alternative-manifest]: https://github.com/skye-harris/llm_intents/blob/362e9b03ad05d4f4d4b7a92ebba75e5ba0d1e19c/custom_components/llm_intents/manifest.json#L1-L21
[assist]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/llm/__init__.py#L142-L168
[cache]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/conversation/chat_log.py#L790-L818
[compat]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/compat.py#L8-L13
[configure]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/openai.py#L122-L175
[continue]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/conversation.py#L640-L651
[core-stt]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/assist_pipeline/default_pipeline.py#L454-L509
[create]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/openai.py#L183-L213
[default]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/const.py#L123-L137
[docs]: https://contributors.home-assistant.io/core/internals/llm-api/
[esp-end]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/esphome/assist_satellite.py#L433-L444
[esp-run]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/esphome/assist_satellite.py#L690-L704
[gate]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/stt.py#L621-L633
[gemini]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/gemini.py#L322-L348
[google-update]: https://aistudio.google.com/docs/live-api/session-management#context-updates
[hacs]: https://github.com/hacs/integration/blob/79c9f2a436a03dc38e5ed91defa1b8421bacd396/custom_components/hacs/utils/validate.py#L111-L142
[head-runtime]: https://github.com/matt123p/ha-gemini-live/blob/8c79b1dc4dea8c0c1da820555b377c4ddfd527df/custom_components/gemini_live/runtime.py#L343-L372
[head-stt]: https://github.com/matt123p/ha-gemini-live/blob/8c79b1dc4dea8c0c1da820555b377c4ddfd527df/custom_components/gemini_live/stt.py#L749-L773
[interface]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/live.py#L76-L98
[interrupt]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/stt.py#L1281-L1316
[inventory]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/homeassistant/llm.py#L695-L710
[live]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/stt.py#L799-L820
[location]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/intent/llm.py#L201-L245
[merged]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/helpers/llm.py#L541-L611
[models]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/const.py#L24-L25
[native-template]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/conversation/chat_log.py#L730-L746
[openai-response]: https://developers.openai.com/api/reference/resources/realtime/client-events#response.create
[openai-update]: https://developers.openai.com/api/reference/resources/realtime/client-events#session.update
[origin]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/runtime.py#L559-L640
[policy]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/homeassistant/llm.py#L66-L93
[satellite]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/assist_satellite/entity.py#L514-L540
[selector]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/config_flow.py#L468-L486
[show-follow]: https://github.com/HuskerMinion/techo5/blob/e8312479c694d3e39f222cb4b2b9aaeef1975d99/echod/internal/feature/voice/conversation.go#L1150-L1173
[show-ha]: https://github.com/HuskerMinion/techo5/blob/e8312479c694d3e39f222cb4b2b9aaeef1975d99/echod/internal/feature/voice/backend.go#L52-L57
[show-request]: https://github.com/HuskerMinion/techo5/blob/e8312479c694d3e39f222cb4b2b9aaeef1975d99/echod/internal/feature/voice/conversation.go#L918-L926
[signature]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/runtime.py#L517-L526
[stt]: https://github.com/matt123p/ha-gemini-live/blob/8cb29eaac0184cfdf6063576327b551e55aa9e2d/custom_components/gemini_live/stt.py#L714-L745
[time]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/llm/llm.py#L18-L49
