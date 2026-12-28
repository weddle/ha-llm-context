# Context Provider for Home Assistant

**Context Provider** is a selectable, zero-tool Home Assistant LLM API. You choose the facts to share in three HA template editors. A compatible agent can use a supplied reading in its first answer, keep Device control for commands and look up anything missing. The component adds no network service, runtime dependency or model call.

This branch targets **Home Assistant Core 2026.12.3**. The conversation agent determines how observations reach the model.

| Agent | Stable guidance | Per-turn observations |
| --- | --- | --- |
| [GPT Realtime in the Gemini Live fork](https://github.com/weddle/ha-gemini-live/tree/feature/turn-context) on stock Core | Session instructions | One system item before each HA voice or text turn |
| Official OpenAI Conversation with the [optional Core patch](patches/README.md) | HA opening prompt | One temporary developer message before the current user message |
| Stock Core agents using `api_prompt`, including upstream [ha-gemini-live v1.0.14](https://github.com/matt123p/ha-gemini-live/tree/8cb29eaac0184cfdf6063576327b551e55aa9e2d) | Yes, subject to agent caching | No |
| HA's built-in local sentence matching or a direct device-to-model connection | No | No |

The GPT Realtime setup needs no Core patch, new conversation agent, satellite firmware or display change. Other providers retain their existing behavior. Agent-specific instructions and tool choice still matter. No model is guaranteed to skip a lookup.

## Try it on one satellite

1. Use this branch's [source ZIP](https://github.com/weddle/ha-llm-context/archive/refs/heads/feature/turn-context.zip). Copy only `custom_components/llm_context` under your HA configuration directory's `custom_components`. For GPT Realtime use the [matching fork branch](https://github.com/weddle/ha-gemini-live/tree/feature/turn-context) for `custom_components/gemini_live`. Keep a backup of any prior custom component. Restart HA after changing files.
2. Go to **Settings → Devices & services → Add integration → Context Provider**. Existing users can choose **Configure**. Set **Default profile** to **Native**, select the Show in **Rich · devices**, and leave the Dot and agent lists empty. This leaves unknown origins on Native too.
3. Put a fixed fact such as `Spare batteries are in the utility drawer.` in **Stable guidance**, or use `{{ '' }}` for no extra guidance. Keep the default **Lean observations** for room and local time. Paste the [sample Rich template](examples/observations.jinja) into **Additional Rich observations** after checking every entity ID and removing unwanted fields.
4. In **Gemini Live → GPT Realtime → Configure → LLM APIs**, keep **Device control** and add **Context Provider**. Keep the matching GPT Realtime STT, conversation and TTS entities in the Assist pipeline. For the patched official agent, select both APIs on its OpenAI Conversation subentry instead. Administrative access is unnecessary.
5. Start a new chat. Ask about a supplied reading, then ask about one you left out. Check that actions still work. If you wrote a custom instruction requiring a tool for every reading, revise that rule explicitly. The adapters preserve user-authored instructions.

For HACS, this repository is a custom repository of type **Integration** at `https://github.com/weddle/ha-llm-context`. The default branch or latest release may lack these features. Use the feature ZIP for this build. To remove the component, deselect it in each agent first, then remove the config entry. The component never applies the optional Core patch.

## Profiles and precedence

| Profile | Shared through `api_prompt` | Additional input on participating agents |
| --- | --- | --- |
| Native | Empty | None. The ordinary lookup policy stays in force. |
| Static only | Stable guidance | None. This is the default for new and existing entries. |
| Lean | Stable guidance | Lean observations |
| Rich | Stable guidance | Lean observations followed by the additional Rich template |

**Device selection wins over conversation agent selection, then the default applies.** Within a group the first matching row in the table wins. Agent overrides use HA conversation entity IDs. The GPT voice path resolves the entry's companion conversation entity. Missing device or agent IDs skip that group. A profile controls shared data only. The Assist pipeline still selects the model and its permissions.

Native leaves the selected API registered. HA may still add an empty API heading when combining APIs. For an entirely separate setup, give the Dot a different pipeline or agent with only Device control selected.

## GPT Realtime delivery modes

Choose **Realtime observation delivery** in Context Provider. This setting is independent of the sharing profile. Use **Lean**, leave all overrides empty and keep Device control selected for one shared configuration. Keep the current GPT Realtime model. No Core patch is needed.

| Delivery | Input required | Realtime behavior |
| --- | --- | --- |
| Full (default) | Existing free-form Lean and Rich templates | Send the full rendered text every turn. |
| Incremental | Complete flat JSON objects | Start with a snapshot, then send changes, the supplied `time` field and removals. |
| Hybrid | Same JSON as Incremental | Also send a complete snapshot every five turns, normally turns 1, 6, 11 and so on. |

To try Hybrid, replace the default Lean text with the [shared JSON example](examples/realtime-json.jinja). Adjust the sample entity IDs. Leave Rich blank or supply a second flat object with distinct keys. Each template renders the entire current set every turn. The fork computes differences in memory on each connection. Full remains a useful baseline for short inputs where metadata may cost more than the values saved.

- Use strings, finite numbers and booleans. Zero and false are valid. Omit a key or return null, an empty string, unknown or unavailable to withdraw a value. Decide expiry in the template. There is no automatic sensor TTL. The key `time` is resent whenever supplied, even within the same minute.
- Invalid JSON, duplicate keys, nested objects, lists, failed rendering and oversize input clear the structured snapshot. The next valid reading starts again in full. An empty snapshot invalidates every field. Never put secrets or untrusted content into these templates.
- Each delta references the preceding revision. An acknowledged snapshot of `{"time":"14:35","weather":"cloudy","light":"off"}` followed by changed time, unavailable weather and a light turning on yields `{"revision":2,"base":1,"delta":{"time":"14:36","light":"on"},"remove":["weather"]}`.
- Reconnects, missing item acknowledgment, observed truncation or deletion, failed responses and tool results force a fresh snapshot on the next input. Tool continuations keep the current reading. An accepted command can precede actual hardware confirmation. The socket reader tracks returned item IDs without adding a blocking wait.
- Acknowledgment confirms receipt only. Silent history eviction and model mistakes remain possible. Hybrid bounds the normal interval between snapshots. Measure answer quality and total tokens before preferring deltas. No live savings have been verified.
- Use matching builds of both integrations. With multiple active observation sources the fork falls back to complete text. Other consumers of the provider hook receive complete values. Switch delivery back to Full to disable differences.

## Writing templates

Keep the opening guidance stable for a conversation. Use live functions in the observation fields. The [Rich example](examples/observations.jinja) omits unavailable states, keeps valid zero and off values, and sends no device or user IDs. Its zone count covers tracked people only. A minimal example for **Additional Rich observations** follows.

```jinja
{% if has_value('input_boolean.night_mode') %}
Night mode = {{ states('input_boolean.night_mode') | to_json }}
{% endif %}
```

| Variable | Source |
| --- | --- |
| `origin_device_id`, `origin_device_name` | Caller-supplied HA device ID and registry name, preferring the user's override |
| `origin_area_id`, `origin_area_name` | Effective area, including inherited area |
| `origin_floor_id`, `origin_floor_name` | Floor assigned to that area |
| `request_language` | Request language |
| `request_agent_id` | Conversation agent ID, where available |
| `request_user_id` | Optional user ID on the HA context. This cannot identify the speaker. |

Missing fields are Jinja `none`. HA helpers including `area_name()`, `floor_name()`, `has_value()`, `states()`, `state_attr()` and `now()` remain available. The standalone HA template editor needs sample values for the request-specific variables. Use `{{ '' }}` in Lean to omit the default room and time. Existing [routine](examples/routines.jinja) and [snapshot](examples/snapshot.jinja) examples work as ordinary prompts. Move changing fields out of the ordinary prompt for agents using the new path.

## What happens on a follow-up

An HA conversation may span multiple requests. Each reopening of the satellite microphone through HA starts another STT run, even without a wake word.

| Event | GPT Realtime fork | Patched official OpenAI agent |
| --- | --- | --- |
| First turn | Send session instructions and tools. Read observations when the first nonempty audio chunk or text is about to go out. | Build HA's opening prompt and tools. Insert this reading before the user input in the outgoing request. |
| Tool call in that turn | Send the result and continue without another observation. | Reuse the same request-local reading for tool continuations. |
| Next question, same device, state changed | Reuse the compatible session. Append a fresh system item before input. | Reuse the eligible opening prompt and tools. Insert only the new observation. |
| Observation error, blank output or more than 4,096 characters | Send a no-current-observations marker or an empty structured snapshot. | Omit the temporary message. Device control remains available. |
| Profile or origin change | Use a new session for changed sharing scope or caller. | Rebuild the cached prompt and tools. HA retains its ordinary conversation transcript. |

The fork takes the reading after it owns the conversation lock. A listening window that never sends audio creates no observation item. A nonempty buffer of silent PCM still counts as input. Continuous server-side voice activity detection with in-stream interruption is excluded. The [upstream behavior notes](VERIFICATION.md) cover the original 1.0.14 release.

Use a supplied reading for a direct first answer. Use tools for missing or ambiguous facts, explicit verification, conditions and actions. Prefer a newer live result within the turn. A successful command only confirms acceptance. A device may still be reporting its old state on the next turn. The adapters do not wait for hardware, fabricate success or poll every device. If confirmation matters, request a live check.

Moving changing values to the end keeps more of the prefix reusable. Realtime adds one WebSocket message with no extra acknowledgment wait or generation. Earlier system items remain in that provider's history and consume context. The native adapter keeps prior observation messages out of the HA log and subsequent requests. Actual cache hits, cost, latency and model tool choices require separate measurement.

## Sharing and failure behavior

- HA templates can read entities hidden from Assist. Include only trusted, allowlisted facts everyone using this assistant may hear. Never include secrets, arbitrary message bodies or untrusted text. Both destinations use a privileged model message. Quoting a value helps formatting and does not establish trust.
- Rendered data goes to selected models and may appear in provider history, responses or traces. Neither template selection nor the integration's pipeline-origin inference is an access-control boundary. Keep independent conversations on distinct IDs. Changing a profile cannot erase previously shared data or spoken replies.
- The editor checks syntax. A render failure omits the affected field or observation set and logs a generic warning. The provider keeps no rendered-value cache. A missing provider cannot inject observations. With Device control also selected, the two adapters can retain the available controls.
- A changing **Stable guidance** template can still cause instruction updates on GPT Realtime. HA agents can cache that template across follow-ups. Start a new conversation after changing stable guidance on legacy agents.

## Development

Use Python 3.14. Dependencies below are for offline tests only.

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python -m pytest -q
ruff check .
ruff format --check .
```

For the adapter suites, also install `requirements-adapters-test.txt` in this environment. Set `PYTHONPATH` to a checkout of the GPT Realtime fork to include voice and typed integration tests. The upstream 1.0.14 checkout also runs the compatibility tests. The [Core patch notes](patches/README.md) explain how to run the official agent tests. Optional suites skip when their corresponding code is absent. Tests use temporary HA registries, synthetic audio, an in-process WebSocket stand-in and a fake OpenAI Responses stream. Network sockets are disabled.

```sh
PYTHONPATH="$PWD:/absolute/path/to/ha-gemini-live" python -m pytest -q
```
