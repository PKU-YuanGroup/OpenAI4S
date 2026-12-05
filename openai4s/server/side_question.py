"""G-47: ask a side question without interrupting the session.

``POST /frames/{id}/side-question`` (``side_question_routes.py``) answers one
question from the session's current context in a single model call:

* it reads the session's provider history as it stands (a running turn
  included) and renders the recent part as plain text, so the request is
  legal on every wire whatever tool calls the history holds, and it offers
  the model no tools;
* it writes nothing: no transcript row, no Action Ledger group, no change to
  the running turn's history or execution queue;
* it is metered like any daemon-owned call (the session's quota gate before,
  ``_record_overhead_usage`` after) and runs under the session's own model
  configuration, so in team mode the member's own key rule applies;
* it cannot loop: one call, and one side question per session at a time
  (``409 side_question_busy``);
* with no usable model it is refused with a reason (``409 no_model``), and
  the composer shows the action disabled with that reason.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Mapping

from openai4s.server.errors import GatewayError

#: Longest question accepted (a side question, not a document).
MAX_QUESTION_CHARS = 4_000
#: How much of the session's recent history the call sees.
CONTEXT_CHARS = 60_000
#: Per-message excerpt length inside that window.
_MESSAGE_CHARS = 6_000
#: The answer is meant to be short.
MAX_ANSWER_TOKENS = 1_024

SYSTEM_PROMPT = (
    "You answer a side question about an ongoing research session. Use only "
    "the session transcript you are given and general knowledge. Do not take "
    "actions, call tools or propose code to run; the session's agent keeps "
    "working and is not told about this question. Answer briefly and say so "
    "when the transcript does not contain the answer. Answer in the language "
    "of the question."
)

_BUSY: set[str] = set()
_BUSY_LOCK = threading.Lock()


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, Mapping) and part.get("type") == "image":
                parts.append("[image]")
        return "\n".join(parts)
    return ""


def render_transcript(
    messages: list[Mapping[str, Any]], limit: int = CONTEXT_CHARS
) -> str:
    """The recent history as plain text, newest kept, the system prompt left out."""

    lines: list[str] = []
    for message in messages:
        role = str(message.get("role") or "")
        if role == "system":
            continue
        text = _text_of(message.get("content")).strip()
        if role == "assistant":
            calls = [
                str(call.get("name") or "tool")
                for call in message.get("tool_calls") or ()
                if isinstance(call, Mapping)
            ]
            if calls:
                text = (
                    (text + "\n" if text else "") + "[called: " + ", ".join(calls) + "]"
                )
        elif role == "tool":
            role = "tool result (" + str(message.get("name") or "tool") + ")"
        if not text:
            continue
        if len(text) > _MESSAGE_CHARS:
            text = text[: _MESSAGE_CHARS - 1] + "…"
        lines.append(f"### {role}\n{text}")
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) > limit and kept:
            break
        kept.append(line)
        used += len(line)
    omitted = len(lines) - len(kept)
    head = [f"[{omitted} earlier messages are not shown]"] if omitted else []
    return "\n\n".join(head + list(reversed(kept)))


def request_messages(history: list[Mapping[str, Any]], question: str) -> list[dict]:
    transcript = render_transcript(history) or "(the session has no messages yet)"
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "Session transcript so far:\n\n"
                + transcript
                + "\n\n---\nSide question: "
                + question
            ),
        },
    ]


def _validated_question(body: Any) -> str:
    question = body.get("question") if isinstance(body, Mapping) else None
    if not isinstance(question, str) or not question.strip():
        raise GatewayError(400, "question is required", "bad_request")
    question = question.strip()
    if len(question) > MAX_QUESTION_CHARS:
        raise GatewayError(
            413,
            f"a side question is at most {MAX_QUESTION_CHARS:,} characters",
            "message_too_large",
        )
    return question


def ask(
    runner: Any,
    root_frame_id: str,
    project_id: str,
    body: Any,
    *,
    chat_fn: Callable[..., Any],
) -> dict[str, Any]:
    """Answer one side question; nothing is stored but its metered usage."""

    question = _validated_question(body)
    with _BUSY_LOCK:
        if root_frame_id in _BUSY:
            raise GatewayError(
                409,
                "a side question in this session is still being answered",
                "side_question_busy",
            )
        _BUSY.add(root_frame_id)
    try:
        state = runner._existing_state(root_frame_id)  # noqa: SLF001
        if state is None:
            state = runner._state(root_frame_id, project_id)  # noqa: SLF001
        try:
            llm_cfg = runner._llm_cfg(state)  # noqa: SLF001
        except GatewayError:
            raise
        except Exception as error:  # noqa: BLE001 - no usable model
            raise GatewayError(
                409, "no model is configured for this session", "no_model"
            ) from error
        if not str(getattr(llm_cfg, "api_key", "") or "") and not _keyless(llm_cfg):
            raise GatewayError(
                409, "no model is configured for this session", "no_model"
            )
        runner.enforce_llm_quota(root_frame_id)
        history = [
            dict(message) for message in list(getattr(state, "messages", []) or [])
        ]
        from openai4s.llm.models import LLMError, MissingCredentialError

        try:
            reply = chat_fn(
                request_messages(history, question),
                llm_cfg,
                max_tokens=MAX_ANSWER_TOKENS,
                # Streamed with the chunks dropped, so a reasoning model that
                # thinks for minutes is not timed out waiting for a header.
                on_delta=lambda *_args, **_kwargs: None,
            )
        except MissingCredentialError as error:
            raise GatewayError(
                409, "no model is configured for this session", "no_model"
            ) from error
        except LLMError as error:
            # Fixed words: the provider's own text is never forwarded.
            raise GatewayError(
                502,
                "the model could not answer the side question; try again",
                "side_question_failed",
            ) from error
        usage = reply.get("usage") if isinstance(reply, Mapping) else None
        if usage:
            runner._record_overhead_usage(  # noqa: SLF001
                root_frame_id, usage, "side_question"
            )
        answer = str((reply or {}).get("content") or "").strip()
        return {
            "ok": True,
            "frame_id": root_frame_id,
            "question": question,
            "answer": answer,
            "model": str(getattr(llm_cfg, "model", "") or ""),
            "usage": _plain_usage(usage),
        }
    finally:
        with _BUSY_LOCK:
            _BUSY.discard(root_frame_id)


def _keyless(llm_cfg: Any) -> bool:
    try:
        from openai4s.llm.resolve import keyless_endpoint

        return bool(
            keyless_endpoint(
                str(getattr(llm_cfg, "provider", "") or ""),
                str(getattr(llm_cfg, "model", "") or ""),
                str(getattr(llm_cfg, "base_url", "") or ""),
            )
        )
    except Exception:  # noqa: BLE001
        return False


def _plain_usage(usage: Any) -> dict[str, int]:
    if not isinstance(usage, Mapping):
        return {}
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return json.loads(json.dumps(out))


__all__ = [
    "MAX_QUESTION_CHARS",
    "SYSTEM_PROMPT",
    "ask",
    "render_transcript",
    "request_messages",
]
