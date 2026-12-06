"""Anthropic Messages provider adapter."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Any

from ..messages import _anthropic_messages
from ..models import LLMError, TransportError, status_is_retryable, well_formed_text
from ..reasoning import apply_anthropic
from ..tooling import (
    _apply_anthropic_tools,
    _assistant_message,
    _normalized_tool_call,
    nests_too_deep,
    request_salt,
)
from ..transport import bind_call_context, emit_reasoning, streaming_refused
from ..usage import RawUsage

_ANTHROPIC_VERSION = "2023-06-01"


def _chat_anthropic(
    messages,
    cfg,
    base,
    model,
    max_tokens,
    temperature,
    stop,
    on_delta=None,
    *,
    tools=None,
    tool_choice=None,
    parallel_tool_calls=None,
    post_json,
    post_sse,
    on_reasoning=None,
) -> dict:
    url = f"{base.rstrip('/')}/v1/messages"
    # Anthropic takes a top-level `system` string, not a system message.
    system_txt, conv = _anthropic_messages(messages)
    payload: dict[str, Any] = {
        "model": model,
        "messages": conv,
        "max_tokens": max_tokens or cfg.max_tokens,
    }
    if not _sampling_removed(model):
        payload["temperature"] = cfg.temperature if temperature is None else temperature
    if system_txt:
        payload["system"] = system_txt
    if stop:
        payload["stop_sequences"] = stop
    _apply_anthropic_tools(payload, tools or [], tool_choice, parallel_tool_calls)
    # G-44: effort, or a thinking budget for the models that take one.
    apply_anthropic(payload, cfg, model, tool_choice=tool_choice)
    headers = {
        "Content-Type": "application/json",
        "x-api-key": cfg.api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
    }
    want_stream = on_delta is not None and os.environ.get(
        "OPENAI4S_LLM_STREAM", "1"
    ) not in ("0", "false", "no", "off")
    salt = request_salt(messages)
    if want_stream:
        try:
            return _chat_anthropic_stream(
                url,
                dict(payload),
                headers,
                cfg,
                on_delta,
                post_sse=post_sse,
                on_reasoning=on_reasoning,
                salt=salt,
            )
        except _StreamStartError:
            post_json = bind_call_context(post_json, max_attempts=1)
    body = post_json(url, payload, headers, cfg.timeout_s)
    try:
        blocks = body["content"]
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    except (KeyError, TypeError) as e:
        raise LLMError(f"Unexpected Anthropic-wire response: {body}") from e
    calls: list[dict] = []
    for ordinal, block in enumerate(b for b in blocks if b.get("type") == "tool_use"):
        calls.append(
            _normalized_tool_call(
                provider="anthropic",
                ordinal=ordinal,
                name=block.get("name"),
                arguments=block.get("input", {}),
                wire_id=block.get("id"),
                provider_meta={"block": block},
                request=salt,
            )
        )
    provider_finish = body.get("stop_reason")
    wire_state = {"anthropic_content": blocks}
    return {
        "content": text,
        "reasoning": None,
        "usage": body.get("usage", {}),
        "finish_reason": "tool_calls" if calls else provider_finish,
        "provider_finish_reason": provider_finish,
        "tool_calls": calls,
        "assistant_message": _assistant_message(text, calls, wire_state),
        "wire_state": wire_state,
        "raw": body,
    }


# `claude-<family>-<major>[-<minor>]`, anywhere in the id so platform prefixes
# (`anthropic.claude-opus-5-5`) still match. The minor is one or two digits so
# a date suffix (`claude-sonnet-4-20250514`) is not read as a version.
_CLAUDE_MODEL = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?!\d)")


def _sampling_removed(model: Any) -> bool:
    """Opus 4.7+ and Claude 5-generation models 400 on any `temperature`."""
    match = _CLAUDE_MODEL.search(str(model or "").lower())
    if match is None:
        return False
    family, major, minor = match[1], int(match[2]), int(match[3] or 0)
    return major >= 5 or (family == "opus" and major == 4 and minor >= 7)


class _StreamStartError(Exception):
    """An endpoint explicitly refused streaming before semantic output."""


def _streamed_input(raw_input: str) -> Any:
    """A block's input rebuilt from its ``input_json_delta`` fragments.

    ``{}`` for no fragments; ``None`` for text that never formed JSON or
    nests too deep to walk.
    """
    try:
        parsed = json.loads(raw_input) if raw_input else {}
    except (ValueError, RecursionError):
        return None
    if nests_too_deep(parsed):
        return None  # too deep to walk: refused like invalid JSON
    return parsed


def _chat_anthropic_stream(
    url,
    payload,
    headers,
    cfg,
    on_delta,
    *,
    post_sse,
    on_reasoning=None,
    salt: Callable[[], str] | None = None,
) -> dict:
    payload["stream"] = True
    headers = {**headers, "Accept": "text/event-stream"}
    state: dict[str, Any] = {
        "blocks": {},
        "usage": {},
        "finish": None,
        "terminal": False,
        "usage_final": False,
        "output_committed": False,
    }

    def _block(index: int) -> dict[str, Any]:
        return state["blocks"].setdefault(index, {"type": "text", "text": []})

    def _emit(piece: str) -> None:
        if not piece:
            return
        try:
            on_delta(piece)
        except LLMError:
            raise
        except Exception:  # noqa: BLE001 - a UI callback must not kill the stream
            pass

    def _on_event(evt: dict) -> bool | None:
        event_type = evt.get("type")
        if event_type == "error" or evt.get("error"):
            error = evt.get("error")
            detail = error.get("message") if isinstance(error, dict) else error
            code = (
                error.get("type") or error.get("code")
                if isinstance(error, dict)
                else None
            )
            status = (
                {"overloaded_error": 503, "rate_limit_error": 429}.get(code)
                if isinstance(code, str)
                else None
            )
            raise TransportError(
                f"Anthropic stream error: {detail or evt}",
                provider=cfg.provider,
                operation="post_sse",
                status=status,
                error_code=code if isinstance(code, str) else None,
                retryable=status_is_retryable(status),
                output_committed=bool(state["output_committed"]),
            )
        if event_type == "ping":
            return
        if event_type == "message_start":
            message = evt.get("message") or {}
            state["usage"].update(message.get("usage") or {})
            state["output_committed"] |= bool(message.get("usage"))
            return
        if event_type == "content_block_start":
            # Even an initially empty block establishes an ordered content
            # identity. Replaying it would retain state from a prior attempt.
            state["output_committed"] = True
            index = int(evt.get("index", 0))
            raw = evt.get("content_block") or {}
            kind = raw.get("type")
            if kind == "tool_use":
                state["blocks"][index] = {
                    "type": "tool_use",
                    "id": raw.get("id"),
                    "name": raw.get("name"),
                    "input_json": [],
                }
            elif kind == "thinking":
                initial = raw.get("thinking") or ""
                state["blocks"][index] = {
                    "type": "thinking",
                    "thinking": [initial],
                }
                # G-59: a new thinking block starts a new line of thought.
                emit_reasoning(on_reasoning, "\n" + initial)
            elif kind in (None, "text"):
                initial = raw.get("text") or ""
                state["blocks"][index] = {"type": "text", "text": [initial]}
                _emit(initial)
            else:
                # Anything else — `redacted_thinking`, a server-tool block, a
                # type added after this was written — is carried through
                # unchanged. The reply's `wire_state` becomes the next turn's
                # assistant content verbatim (see `_anthropic_messages`), so
                # coercing an unrecognized block into `{"type": "text",
                # "text": ""}` is not a lossy render: it is a request Anthropic
                # rejects, one turn after the turn that produced it. The
                # blocking path keeps these blocks intact; so must this one.
                state["blocks"][index] = dict(raw)
            return
        if event_type == "content_block_delta":
            state["output_committed"] = True
            index = int(evt.get("index", 0))
            delta = evt.get("delta") or {}
            kind = delta.get("type")
            block = _block(index)
            if kind == "text_delta":
                piece = delta.get("text") or ""
                block.setdefault("text", []).append(piece)
                _emit(piece)
            elif kind == "input_json_delta":
                block.setdefault("input_json", []).append(
                    delta.get("partial_json") or ""
                )
            elif kind == "thinking_delta":
                piece = delta.get("thinking") or ""
                block.setdefault("thinking", []).append(piece)
                emit_reasoning(on_reasoning, piece)
            elif kind == "signature_delta" and delta.get("signature"):
                block["signature"] = delta["signature"]
            return
        if event_type == "message_delta":
            state["output_committed"] = True
            delta = evt.get("delta") or {}
            if delta.get("stop_reason") is not None:
                state["finish"] = delta["stop_reason"]
            state["usage"].update(evt.get("usage") or {})
            # Latched, like every other flag here: `message_delta` repeats, and
            # a later one without `usage` used to clear a measurement an
            # earlier one had legitimately established.
            state["usage_final"] |= (
                bool(evt.get("usage")) and delta.get("stop_reason") is not None
            )
            return
        if event_type == "message_stop":
            state["output_committed"] = True
            state["terminal"] = True
            return True

    timeout = cfg.timeout_s
    try:
        post_sse(url, payload, headers, timeout, _on_event)
    except LLMError as exc:
        exc.usage = RawUsage(state["usage"], final=state["usage_final"])
        if isinstance(exc, TransportError):
            exc.output_committed |= bool(state["output_committed"])
        if (
            isinstance(exc, TransportError)
            and not state["output_committed"]
            and streaming_refused(exc)
        ):
            raise _StreamStartError() from exc
        raise
    if not state["terminal"]:
        error = LLMError("Anthropic stream ended before message_stop")
        error.usage = RawUsage(state["usage"], final=state["usage_final"])
        raise error

    blocks: list[dict[str, Any]] = []
    # Arguments to normalize, per tool_use block, paired with that block's
    # position in `blocks`. They live beside the wire block and never inside
    # it: the block is replayed to Anthropic verbatim, so it may carry only
    # fields the Messages API accepts.
    tool_arguments: list[tuple[int, Any]] = []
    for index in sorted(state["blocks"]):
        acc = dict(state["blocks"][index])
        kind = acc.get("type")
        if kind == "tool_use":
            raw_input = "".join(acc.pop("input_json", []))
            parsed = _streamed_input(raw_input)
            # `input` is an object on this wire. Fragments that never formed
            # valid JSON still reach the normalized call — which carries a
            # `parse_error` field for exactly this — while the wire block keeps
            # a shape the next request can actually carry.
            acc["input"] = parsed if isinstance(parsed, dict) else {}
            tool_arguments.append(
                (len(blocks), acc["input"] if isinstance(parsed, dict) else raw_input)
            )
        elif kind == "thinking":
            acc["thinking"] = "".join(acc.get("thinking", []))
        elif kind == "text":
            # A delta that arrived without its `content_block_start` lands on
            # the default text accumulator; drop the stray key rather than
            # replaying it as part of the block.
            acc.pop("input_json", None)
            # A surrogate pair split across two deltas is joined back; a
            # lone half becomes U+FFFD. Thinking is left as it streamed:
            # its signature covers the text.
            acc["text"] = well_formed_text("".join(acc.get("text", [])))
        elif "input_json" in acc:
            # A server-run call (`server_tool_use`, `mcp_tool_use`) streams
            # its input as `input_json_delta` like `tool_use`, and is replayed
            # verbatim, so its input is rebuilt the same way. The server ran
            # it: it is no call for this client to answer.
            raw_input = "".join(acc.pop("input_json"))
            if raw_input:
                parsed = _streamed_input(raw_input)
                acc["input"] = parsed if isinstance(parsed, dict) else {}
        blocks.append(acc)

    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    calls: list[dict] = []
    for ordinal, (position, arguments) in enumerate(tool_arguments):
        block = blocks[position]
        calls.append(
            _normalized_tool_call(
                provider="anthropic",
                ordinal=ordinal,
                name=block.get("name"),
                arguments=arguments,
                wire_id=block.get("id"),
                provider_meta={"block": block},
                request=salt,
            )
        )
    # Parity with the OpenAI stream's `or "stop"`: a reply whose finish reason
    # is None is indistinguishable from one the loop never finished reading.
    provider_finish = state["finish"] or "end_turn"
    wire_state = {"anthropic_content": blocks}
    return {
        "content": text,
        "reasoning": None,
        "usage": RawUsage(state["usage"], final=state["usage_final"]),
        "finish_reason": "tool_calls" if calls else provider_finish,
        "provider_finish_reason": provider_finish,
        "tool_calls": calls,
        "assistant_message": _assistant_message(text, calls, wire_state),
        "wire_state": wire_state,
        "raw": None,
    }
