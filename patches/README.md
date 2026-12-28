# Optional Core patch for official OpenAI Conversation

This [patch](home-assistant-2026.12.3-turn-context.patch) targets [Home Assistant Core 2026.12.3](https://github.com/home-assistant/core/tree/88cf139e2cae5a6b00e7c4ee747b0cf28178b572) and its OpenAI SDK 3.26.0. The five original files in the 2026.12.3 wheel matched the Git blobs in that revision. The custom GPT Realtime integration works on stock Core without this patch.

The patch is for a separate Core build. HACS installing Context Provider does not apply or maintain it. Avoid editing files in a running HA installation. Check the patch against every Core upgrade and rebuild from a clean checkout. To revert, return to an unmodified build.

## Changes

| Core file | Change |
| --- | --- |
| [helpers/llm.py][api] | Define optional source methods, a per-request participation flag and collection from the authorized API instance. Existing sources opt out. |
| [conversation/chat_log.py][chat] | Include source registration, profile and configuration revision in the eligible chat cache key. Keep observations outside the opening prompt. Move HA's fallback clock to fresh input if there is no date/time tool. |
| [homeassistant/llm.py][control] | Qualify the read policy and live lookup description only on participating requests. Keep inventory, tool implementations, permissions and conditional checks. |
| [openai_conversation/conversation.py][agent] | Opt in the official conversation entity. For a multi-API selection containing registered Device control, skip missing registrations. This applies to any absent registration in that list. HA still authorizes all loaded APIs. |
| [openai_conversation/entity.py][wire] | Insert one request-local developer message immediately before the last user message. Leave the ordinary HA transcript and user attachments alone. Reuse the same input when handling tools. |

Only agents that explicitly request the new input use it. Local intent handling, other LLM agents and standalone AI tasks do not opt in. Adding another agent requires an adapter for its own request format. No new agent entity or Assist pipeline stage is registered.

## Contract

A selected `llm.API` may implement two methods. Neither method adds a tool.

- `turn_context_scope(ctx)` returns `None` for a nonparticipant, or `(stable_key, enabled)`. This synchronous metadata lookup must be cheap, side-effect free and free of observations. It may run during cache selection before authorization. A disabled scope still invalidates previously shared guidance when configuration changes.
- `await async_get_turn_context(ctx)` returns trusted text for the request. It runs only on an authorized source with an enabled scope. Empty or absent values contribute nothing. The combined provider output is capped at 4,096 characters. The standard HA clock, when required by Core, is separate.

An agent passes `enable_turn_context=True` to `ChatLog.async_provide_llm_data` and calls `await chat_log.async_get_turn_context()` once per new user request. It inserts the result in its outgoing request without writing another user message into HA history. Avoid debug logging and keep user-controlled content out of privileged messages. The model may still repeat supplied information in its answer.

## Reproduce offline

Use a Python 3.14 virtual environment in the Context Provider checkout. The following commands copy the installed, pinned Core package to a temporary directory. Neither your virtual environment's copy of Core nor a running HA installation is patched. The optional `FORK` checkout enables the GPT Realtime tests in the same run.

```sh
python -m pip install -r requirements-adapters-test.txt
PROVIDER="$PWD"
FORK=/absolute/path/to/ha-gemini-live
PATCH="$PROVIDER/patches/home-assistant-2026.12.3-turn-context.patch"
BUILD="$(mktemp -d)"
CORE="$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent)')"
cp -R "$CORE" "$BUILD/homeassistant"
(
    cd "$BUILD" &&
    git apply --check "$PATCH" &&
    git apply "$PATCH" &&
    git apply --reverse --check "$PATCH"
) && PYTHONPATH="$BUILD:$PROVIDER:$FORK" python -m pytest -q
```

The official entity tests in [test_patched_core.py](../tests/test_patched_core.py) record arguments to a local Responses client. They cover two requests in one chat, a changed reading, stable opening instructions and tools, a blank or failed observation, a simulated command and follow-up, a device switch, profile changes, reload, removal and zero tools. No request is made to a model. Use `git apply --check "$PATCH"` from a clean Core checkout to check compatibility with a source build. Use `git apply --reverse --check "$PATCH"` before reversing an applied patch with `git apply --reverse "$PATCH"`.

[api]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/helpers/llm.py#L100-L148
[chat]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/conversation/chat_log.py#L779-L900
[control]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/homeassistant/llm.py#L66-L94
[agent]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/openai_conversation/conversation.py#L72-L94
[wire]: https://github.com/home-assistant/core/blob/88cf139e2cae5a6b00e7c4ee747b0cf28178b572/homeassistant/components/openai_conversation/entity.py#L539-L559
