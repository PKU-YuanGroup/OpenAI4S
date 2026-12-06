"""OpenAI-compatible Chat Completions provider adapter."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from ..messages import _openai_messages
from ..models import LLMError, TransportError, status_is_retryable, well_formed_text
from ..reasoning import apply_chat, chat_effort
from ..resolve import keyless_endpoint
from ..tooling import (
    _apply_chat_tools,
    _assistant_message,
    _normalized_tool_call,
    request_salt,
)
from ..transport import (
    _BROWSER_UA,
    bind_call_context,
    emit_reasoning,
    streaming_refused,
)
from ..usage import RawUsage


def _chat_openai(
    messages,
    cfg,
    base,
    model,
    max_tokens,
    temperature,
    stop,
    on_delta=None,
    *,
    post_json,
    post_sse,
    tools=None,
    tool_choice=None,
    parallel_tool_calls=None,
    on_reasoning=None,
) -> dict:
    url = f"{base.rstrip('/')}/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": _openai_messages(messages),
    }
    limit = max_tokens or cfg.max_tokens
    # Resolve effort before sampling: GPT-5.1/5.2/5.4 default to `none`, which
    # accepts temperature even though their token limit uses the newer key.
    # G-44: the session's or instance's choice, else the legacy environment.
    effort = chat_effort(cfg)
    if _openai_reasoning_model(model):
        # OpenAI reasoning models reject `max_tokens`.
        payload["max_completion_tokens"] = limit
    else:
        payload["max_tokens"] = limit
    if _openai_temperature_supported(model, effort):
        payload["temperature"] = cfg.temperature if temperature is None else temperature
    if stop:
        payload["stop"] = stop
    # Some OpenAI-compatible proxies (e.g. apiany.org, behind Cloudflare) reject
    # urllib's default UA and expose reasoning models — allow env overrides.
    apply_chat(payload, cfg, effort)
    if cfg.provider == "ollama":
        # Ollama accepts function schemas, but not OpenAI's tool-selection or
        # parallel-control fields. Do not silently promise forced selection.
        if tool_choice not in (None, "auto", "none"):
            raise LLMError("Ollama does not support forced tool_choice")
        _apply_chat_tools(
            payload, [] if tool_choice == "none" else tools or [], None, None
        )
    else:
        _apply_chat_tools(payload, tools or [], tool_choice, parallel_tool_calls)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": os.environ.get("OPENAI4S_LLM_USER_AGENT", _BROWSER_UA),
    }
    if cfg.api_key and not (
        cfg.provider == "ollama" and keyless_endpoint(cfg.provider, model, base)
    ):
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    # Real token streaming: when a delta callback is supplied AND streaming isn't
    # explicitly disabled, POST with `stream:true` and forward each token to
    # on_delta as it arrives, so prose renders live instead of one blob per turn.
    # Only a structured refusal of `stream` allows one compatibility POST.
    want_stream = on_delta is not None and os.environ.get(
        "OPENAI4S_LLM_STREAM", "1"
    ) not in ("0", "false", "no", "off")
    salt = request_salt(messages)
    if want_stream:
        try:
            return _chat_openai_stream(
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
        choice = body["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError) as e:
        raise LLMError(f"Unexpected OpenAI-wire response: {body}") from e
    content = msg.get("content") or ""
    calls: list[dict] = []
    for ordinal, raw_call in enumerate(msg.get("tool_calls") or ()):
        function = raw_call.get("function") or {}
        calls.append(
            _normalized_tool_call(
                provider="openai",
                ordinal=ordinal,
                name=function.get("name"),
                arguments=function.get("arguments", ""),
                wire_id=raw_call.get("id"),
                provider_meta={"type": raw_call.get("type", "function")},
                request=salt,
            )
        )
    provider_finish = choice.get("finish_reason")
    wire_state = {"openai_message": msg}
    return {
        "content": content,
        "reasoning": msg.get("reasoning_content"),
        "usage": body.get("usage", {}),
        "finish_reason": "tool_calls" if calls else provider_finish,
        "provider_finish_reason": provider_finish,
        "tool_calls": calls,
        "assistant_message": _assistant_message(content, calls, wire_state),
        "wire_state": wire_state,
        "raw": body,
    }


# o-series and gpt-5 family ids (gpt-5, gpt-5-mini, gpt-5.1, o3-mini, ...),
# except gpt-5-chat, which is a non-reasoning chat model.
_OPENAI_REASONING_MODEL = re.compile(r"(?:o\d+|gpt-5(?!-chat))(?:$|[-.])")


def _openai_reasoning_model(model: Any) -> bool:
    return bool(_OPENAI_REASONING_MODEL.match(str(model or "").strip().lower()))


# Kimi K3.1 (Ark's `kimi-k3.1-pro`, dated `kimi-k3-1-pro-YYMMDD`) accepts only
# its default sampling: an explicit temperature other than 1 is HTTP 400
# "`temperature` only 1 is allowed for this model", so every turn failed.
_FIXED_SAMPLING_MODEL = re.compile(r"kimi-k3[.-]1(?:$|[-.])")


def _openai_temperature_supported(model: Any, effort: str | None) -> bool:
    if _FIXED_SAMPLING_MODEL.match(str(model or "").strip().lower()):
        return False
    if not _openai_reasoning_model(model):
        return True
    model_id = str(model).strip().lower()
    # Versioned GPT-5 models allow sampling with explicit `none`; Codex and
    # Pro variants do not support that mode. Only the base 5.1/5.2/5.4 models
    # default to `none`; newer versions default to enabled reasoning.
    # https://developers.openai.com/api/docs/guides/latest-model?model=gpt-5.4
    if effort:
        return (
            effort == "none"
            and bool(re.match(r"gpt-5\.[1-9]\d*(?:$|-)", model_id))
            and not re.search(r"-(?:codex|pro)(?:$|-)", model_id)
        )
    return bool(re.fullmatch(r"gpt-5\.[124](?:-\d{4}-\d{2}-\d{2})?", model_id))


class _StreamStartError(Exception):
    """An endpoint explicitly refused streaming before semantic output."""


# HTTP-equivalent statuses for error events delivered inside an otherwise
# successful SSE response.  This is deliberately an exact allowlist: provider
# messages are arbitrary prose and must never become classification input.
_STREAM_ERROR_STATUS = {
    "RequestBurstTooFast": 429,
    "ServerOverloaded": 429,
    "TooManyRequests": 429,
    "rate_limit": 429,
    "rate_limit_exceeded": 429,
    "too_many_requests": 429,
    "invalid_api_key": 401,
    "unauthorized": 401,
    "authentication_error": 401,
    "server_error": 500,
    "internal_server_error": 500,
    "service_unavailable": 503,
    "overloaded_error": 503,
}


def _fragment_index(fragment: dict, calls: dict[int, dict]) -> int:
    """The streamed tool call a ``tool_calls`` delta fragment belongs to.

    OpenAI keys the fragments by ``index``; some compatible relays leave it
    out. Reading a missing index as 0 merged parallel calls into one -- each
    name overwrote the last and the arguments concatenated into
    ``{"a":1}{"b":2}`` -- so the whole batch reached the engine as one
    malformed call, and two such replies stopped the turn. Without an index,
    a known call ``id`` rejoins that call, a new ``id`` opens the next call,
    and an unidentified fragment continues the latest one.
    """
    raw = fragment.get("index")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            return len(calls)
    if not calls:
        return 0
    latest = max(calls)
    call_id = fragment.get("id")
    if call_id:
        for index, call in calls.items():
            if call.get("id") == call_id:
                return index
    if call_id and calls[latest].get("id") not in (None, call_id):
        return latest + 1
    return latest


def _chat_openai_stream(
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
    # Ask for a usage row on the terminal chunk (ignored by proxies that don't
    # grok it; harmless when unsupported).
    payload["stream_options"] = {"include_usage": True}
    headers = {**headers, "Accept": "text/event-stream"}
    parts: list[str] = []
    reasoning: list[str] = []
    state: dict[str, Any] = {
        "usage": {},
        "finish": None,
        "terminal": False,
        "usage_final": False,
        "tool_calls": {},
        "output_committed": False,
    }

    def _on_event(evt: dict) -> bool | None:
        if evt.get("error") or evt.get("type") == "error":
            error = evt.get("error")
            if isinstance(error, dict):
                detail = error.get("message") or str(error)
                raw_code = error.get("code")
                raw_type = error.get("type")
                provider_code = raw_code if type(raw_code) is str else None
                provider_type = raw_type if type(raw_type) is str else None
                # An SSE connection can answer HTTP 200 and carry the real
                # failure in an error event.  Infer an HTTP-equivalent status
                # only from this closed set of provider signals -- never from
                # message prose.  The raw code remains private diagnostic
                # evidence; public surfaces use models.llm_failure_code().
                status = next(
                    (
                        _STREAM_ERROR_STATUS[value]
                        for value in (provider_code, provider_type)
                        if value in _STREAM_ERROR_STATUS
                    ),
                    None,
                )
                if status is not None:
                    raise TransportError(
                        f"OpenAI stream error: {detail}",
                        provider=cfg.provider,
                        operation="post_sse",
                        status=status,
                        error_code=provider_code or provider_type,
                        retryable=status_is_retryable(status),
                        output_committed=bool(state["output_committed"]),
                    )
            else:
                detail = error or evt.get("message") or str(evt)
            raise LLMError(f"OpenAI stream error: {detail}")
        if evt.get("usage"):
            state["usage"] = evt["usage"]
            state["output_committed"] = True
        choices = evt.get("choices") or []
        if not choices:
            if state["terminal"] and evt.get("usage"):
                state["usage_final"] = True
                return True
            return
        ch = choices[0]
        delta = ch.get("delta") or {}
        piece = delta.get("content")
        if piece:
            parts.append(piece)
            state["output_committed"] = True
            try:
                on_delta(piece)
            except LLMError:
                raise
            except Exception:  # noqa: BLE001 — a UI callback must never kill the stream
                pass
        rc = delta.get("reasoning_content") or delta.get("reasoning")
        if rc:
            state["output_committed"] = True
            reasoning.append(rc)
            # G-59: what the model is thinking, while it has no text yet.
            emit_reasoning(on_reasoning, rc)
        for fragment in delta.get("tool_calls") or ():
            state["output_committed"] = True
            index = _fragment_index(fragment, state["tool_calls"])
            acc = state["tool_calls"].setdefault(
                index, {"id": None, "type": "function", "name": "", "arguments": []}
            )
            if fragment.get("id"):
                acc["id"] = fragment["id"]
            if fragment.get("type"):
                acc["type"] = fragment["type"]
            function = fragment.get("function") or {}
            if function.get("name"):
                acc["name"] = function["name"]
            if function.get("arguments"):
                acc["arguments"].append(function["arguments"])
        if ch.get("finish_reason"):
            state["output_committed"] = True
            state["finish"] = ch["finish_reason"]
            state["terminal"] = True
            if evt.get("usage"):
                state["usage_final"] = True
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
        error = LLMError("OpenAI stream ended before a terminal finish_reason")
        error.usage = RawUsage(state["usage"], final=False)
        raise error
    # A surrogate pair split across two deltas is joined back here; a lone
    # half becomes U+FFFD (``well_formed_text``), so the reply encodes.
    content = well_formed_text("".join(parts))
    calls: list[dict] = []
    openai_calls: list[dict] = []
    for ordinal, index in enumerate(sorted(state["tool_calls"])):
        acc = state["tool_calls"][index]
        raw_arguments = "".join(acc["arguments"])
        calls.append(
            _normalized_tool_call(
                provider="openai",
                ordinal=ordinal,
                name=acc["name"],
                arguments=raw_arguments,
                wire_id=acc["id"],
                provider_meta={"type": acc["type"], "index": index},
                request=salt,
            )
        )
        openai_calls.append(
            {
                "id": acc["id"],
                "type": acc["type"],
                "function": {"name": acc["name"], "arguments": raw_arguments},
            }
        )
    provider_finish = state["finish"] or "stop"
    wire_state = {
        "openai_message": {
            "role": "assistant",
            "content": content or None,
            "tool_calls": openai_calls,
        }
    }
    return {
        "content": content,
        "reasoning": well_formed_text("".join(reasoning)) or None,
        "usage": RawUsage(state["usage"], final=state["usage_final"]),
        "finish_reason": "tool_calls" if calls else provider_finish,
        "provider_finish_reason": provider_finish,
        "tool_calls": calls,
        "assistant_message": _assistant_message(content, calls, wire_state),
        "wire_state": wire_state,
        "raw": None,
    }
