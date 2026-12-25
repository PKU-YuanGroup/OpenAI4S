"""Property tests for how a provider's reply is read back, stream or not.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| OpenAI stream reassembly of tool-call fragments | ``test_openai_stream_reassembles_what_the_blocking_reply_says`` | 9ce6c4638, cb5f8280f, 1cdde7e34 |
| Anthropic stream reconstruction of content blocks | ``test_anthropic_stream_rebuilds_the_blocking_content`` | cb5f8280f, 1cdde7e34 |
| the same for a server-run call (``server_tool_use``, ``mcp_tool_use``) whose input streams in fragments | ``test_anthropic_stream_rebuilds_a_streamed_server_tool_input`` | cb5f8280f |
| tool arguments read the same on every wire, never crash | ``test_tool_arguments_parse_totally_and_agree_across_wires`` | 6a685409f, 9ce6c4638, cb5f8280f |
| a stream failure is classified by where it happened | ``test_stream_failures_are_classified_by_where_they_happened`` | c8d9ae6f1, 4e3186f23 |
"""

from __future__ import annotations

import json
import string
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import LLMConfig
from openai4s.http_deadline import HTTPExchangeDeadline
from openai4s.llm import transport
from openai4s.llm.models import LLMError, TransportError
from openai4s.llm.providers.anthropic import _chat_anthropic
from openai4s.llm.providers.openai import _chat_openai
from openai4s.llm.tooling import (
    MAX_JSON_NESTING,
    TOO_DEEP_ARGUMENTS,
    _normalized_tool_call,
)

# --- strategies ------------------------------------------------------------

_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=40,
)
_NAMES = st.sampled_from(["lookup", "read_text_file", "list_dir", "web_fetch", "q"])
_JSON_SCALAR = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-(10**6), 10**6),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    _TEXT,
)
_JSON = st.recursive(
    _JSON_SCALAR,
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(_TEXT, children, max_size=3),
    ),
    max_leaves=8,
)
_ARGUMENT_OBJECT = st.dictionaries(_TEXT, _JSON, max_size=4)


def _cuts(text: str, data: st.DataObject) -> list[str]:
    """``text`` split at arbitrary positions (empty pieces allowed)."""
    points = sorted(
        data.draw(st.lists(st.integers(0, len(text)), max_size=4), label="cuts")
    )
    pieces, last = [], 0
    for point in points:
        pieces.append(text[last:point])
        last = point
    pieces.append(text[last:])
    return pieces


def _cfg(provider: str, model: str) -> LLMConfig:
    return LLMConfig(
        provider=provider,
        api_key="test-key",
        base_url="https://provider.invalid/v1",
        model=model,
    )


def _no_blocking(*_args: Any) -> dict:
    raise AssertionError("a stream that opened must not fall back to blocking")


def _no_stream(*_args: Any) -> None:
    raise AssertionError("a blocking call must not stream")


def _call_view(call: dict) -> tuple:
    return (
        call["id"],
        call["wire_id"],
        call["name"],
        call["raw_arguments"],
        call["arguments"],
        call["parse_error"],
    )


# --- OpenAI Chat ------------------------------------------------------------

# One tool call's wire arguments: an object, a zero-argument call ("" or
# whitespace), or text that never formed JSON.
_OPENAI_ARGUMENTS = st.one_of(
    _ARGUMENT_OBJECT.map(
        lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    ),
    st.sampled_from(["", " ", '{"a":', "[1, 2]", "nul"]),
)


@st.composite
def _openai_reply(draw):
    count = draw(st.integers(0, 4))
    calls = [
        {
            "id": f"call_{draw(st.text(string.ascii_letters, min_size=1, max_size=6))}{n}",
            "name": draw(_NAMES),
            "arguments": draw(_OPENAI_ARGUMENTS),
        }
        for n in range(count)
    ]
    return {
        "content": draw(_TEXT),
        "reasoning": draw(_TEXT),
        "calls": calls,
        # A relay that leaves out tool_calls[].index (9ce6c4638).
        "indexed": draw(st.booleans()),
        "finish": draw(st.sampled_from(["stop", "tool_calls", "length"])),
    }


@given(reply=_openai_reply(), data=st.data())
@example(
    # Two parallel calls from a relay that omits the index: they were read as
    # one call named by the last name, arguments `{"a":1}{"b":2}`.
    reply={
        "content": "",
        "reasoning": "",
        "calls": [
            {"id": "call_a0", "name": "lookup", "arguments": '{"a":1}'},
            {"id": "call_b1", "name": "list_dir", "arguments": ""},
        ],
        "indexed": False,
        "finish": "tool_calls",
    },
    data=None,
).via("9ce6c4638")
def test_openai_stream_reassembles_what_the_blocking_reply_says(reply, data):
    """A streamed Chat reply, cut into any fragments, reads as its blocking twin.

    Each tool call's first fragment carries its id and name (as OpenAI sends
    them), its arguments arrive in arbitrary pieces, ``index`` is present or
    absent for the whole reply, and text and reasoning deltas are cut
    anywhere. The streamed result names the same calls with the same raw and
    parsed arguments as the blocking reply holding the same message, and the
    reasoning the callback saw is the reasoning returned.

    Generalises: 9ce6c4638, cb5f8280f, 1cdde7e34.
    """

    def split(text: str) -> list[str]:
        if data is None:
            return [text]
        return _cuts(text, data)

    events: list[dict] = []
    for piece in split(reply["reasoning"]):
        if piece:
            events.append({"choices": [{"delta": {"reasoning_content": piece}}]})
    for piece in split(reply["content"]):
        if piece:
            events.append({"choices": [{"delta": {"content": piece}}]})
    for position, call in enumerate(reply["calls"]):
        pieces = split(call["arguments"])
        for number, piece in enumerate(pieces):
            fragment: dict[str, Any] = {"function": {"arguments": piece}}
            if reply["indexed"]:
                fragment["index"] = position
            if number == 0:
                fragment["id"] = call["id"]
                fragment["type"] = "function"
                fragment["function"]["name"] = call["name"]
            events.append({"choices": [{"delta": {"tool_calls": [fragment]}}]})
    events.append({"choices": [{"delta": {}, "finish_reason": reply["finish"]}]})

    def post_sse(url, payload, headers, timeout, on_event):
        for event in events:
            if on_event(event):
                return

    cfg = _cfg("chatgpt", "test-model")
    thought: list[str] = []
    streamed = _chat_openai(
        [{"role": "user", "content": "go"}],
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        on_delta=lambda _piece: None,
        on_reasoning=thought.append,
        post_json=_no_blocking,
        post_sse=post_sse,
    )

    message: dict[str, Any] = {"role": "assistant", "content": reply["content"]}
    if reply["reasoning"]:
        message["reasoning_content"] = reply["reasoning"]
    if reply["calls"]:
        message["tool_calls"] = [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for call in reply["calls"]
        ]
    body = {"choices": [{"message": message, "finish_reason": reply["finish"]}]}
    blocking = _chat_openai(
        [{"role": "user", "content": "go"}],
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        post_json=lambda *_args: body,
        post_sse=_no_stream,
    )

    assert [_call_view(c) for c in streamed["tool_calls"]] == [
        _call_view(c) for c in blocking["tool_calls"]
    ]
    assert streamed["content"] == blocking["content"]
    assert streamed["finish_reason"] == blocking["finish_reason"]
    assert (streamed["reasoning"] or "") == reply["reasoning"]
    assert "".join(thought) == reply["reasoning"]


# --- Anthropic Messages -----------------------------------------------------

_SHALLOW_OBJECT = st.dictionaries(
    _TEXT,
    st.recursive(
        _JSON_SCALAR,
        lambda children: st.lists(children, max_size=2),
        max_leaves=4,
    ),
    max_size=3,
)


@st.composite
def _anthropic_block(draw, position: int):
    kind = draw(
        st.sampled_from(
            ["text", "tool_use", "thinking", "redacted_thinking", "result", "other"]
        )
    )
    if kind == "text":
        return {"type": "text", "text": draw(_TEXT)}
    if kind == "tool_use":
        return {
            "type": "tool_use",
            "id": f"toolu_{position}",
            "name": draw(_NAMES),
            "input": draw(_SHALLOW_OBJECT),
        }
    if kind == "thinking":
        return {
            "type": "thinking",
            "thinking": draw(_TEXT),
            "signature": draw(st.text(string.ascii_letters, min_size=1, max_size=8)),
        }
    if kind == "redacted_thinking":
        return {"type": "redacted_thinking", "data": draw(_TEXT)}
    if kind == "result":
        # A server-tool result block arrives whole in its start event.
        return {
            "type": "web_search_tool_result",
            "tool_use_id": f"srvtoolu_{position}",
            "content": [{"type": "web_search_result", "url": draw(_TEXT)}],
        }
    # A block type added after the adapter was written.
    return {"type": "future_block", "payload": draw(_SHALLOW_OBJECT)}


@st.composite
def _anthropic_reply(draw):
    count = draw(st.integers(0, 5))
    blocks = [draw(_anthropic_block(n)) for n in range(count)]
    return blocks


def _anthropic_events(blocks: list[dict], data) -> list[dict]:
    def split(text: str) -> list[str]:
        return [text] if data is None else _cuts(text, data)

    events: list[dict] = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}}
    ]
    for index, block in enumerate(blocks):
        kind = block["type"]
        if kind == "text":
            start = {"type": "text", "text": ""}
            deltas = [{"type": "text_delta", "text": p} for p in split(block["text"])]
        elif kind in ("tool_use", "server_tool_use", "mcp_tool_use"):
            # All three stream their input as input_json_delta fragments.
            start = {**block, "input": {}}
            raw = (
                json.dumps(block["input"], ensure_ascii=False) if block["input"] else ""
            )
            deltas = [
                {"type": "input_json_delta", "partial_json": p} for p in split(raw)
            ]
        elif kind == "thinking":
            start = {"type": "thinking", "thinking": ""}
            deltas = [
                {"type": "thinking_delta", "thinking": p}
                for p in split(block["thinking"])
            ] + [{"type": "signature_delta", "signature": block["signature"]}]
        else:
            start, deltas = block, []
        events.append(
            {"type": "content_block_start", "index": index, "content_block": start}
        )
        events.extend(
            {"type": "content_block_delta", "index": index, "delta": delta}
            for delta in deltas
        )
        events.append({"type": "content_block_stop", "index": index})
    stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop},
            "usage": {"output_tokens": 5},
        }
    )
    events.append({"type": "message_stop"})
    return events


@given(blocks=_anthropic_reply(), data=st.data())
@example(
    # A redacted_thinking block became an empty text block, and a tool input
    # that never parsed was stored as a string where the wire wants an object.
    blocks=[
        {"type": "redacted_thinking", "data": "opaque"},
        {"type": "tool_use", "id": "toolu_1", "name": "q", "input": {}},
    ],
    data=None,
).via("cb5f8280f")
def test_anthropic_stream_rebuilds_the_blocking_content(blocks, data):
    """The streamed reconstruction of any content is the blocking content.

    The reply's ``wire_state`` is replayed verbatim as the next request's
    assistant content, so for any sequence of text, thinking (with its
    signature), tool_use, redacted_thinking, server-tool result and unknown
    blocks, with every delta cut anywhere, the stream rebuilds exactly the
    blocks the blocking response carries, the same text and the same
    normalized calls, and a stop reason is always set; every piece of thinking
    reaches the reasoning listener as it streams.

    Generalises: cb5f8280f, 1cdde7e34.
    """

    _assert_anthropic_parity(blocks, data)


@pytest.mark.parametrize("kind", ["server_tool_use", "mcp_tool_use"])
@given(blocks=_anthropic_reply(), data=st.data(), server_input=_SHALLOW_OBJECT)
@example(blocks=[], data=None, server_input={"query": "x"})
@example(blocks=[], data=None, server_input={})
def test_anthropic_stream_rebuilds_a_streamed_server_tool_input(
    kind, blocks, data, server_input
):
    """The same rule for a server-run call whose input streams in fragments.

    A ``server_tool_use`` (or ``mcp_tool_use``) block streams its input as
    ``input_json_delta`` like ``tool_use``; the stream used to keep it as an
    unknown block, so the rebuilt block had an empty ``input`` and a stray
    ``input_json`` list. It is the server's call: no normalized call is
    added for it, as in the blocking reply.

    Generalises: cb5f8280f.
    """

    server = {
        "type": kind,
        "id": "srvtoolu_9",
        "name": "web_search",
        "input": server_input,
    }
    _assert_anthropic_parity([*blocks, server], data)


def _assert_anthropic_parity(blocks: list[dict], data) -> None:
    events = _anthropic_events(blocks, data)

    def post_sse(url, payload, headers, timeout, on_event):
        for event in events:
            if on_event(event):
                return

    cfg = _cfg("claude", "claude-sonnet-4-5")
    thought: list[str] = []
    streamed = _chat_anthropic(
        [{"role": "user", "content": "go"}],
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        on_delta=lambda _piece: None,
        on_reasoning=thought.append,
        post_json=_no_blocking,
        post_sse=post_sse,
    )
    stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    body = {"content": blocks, "stop_reason": stop, "usage": {"input_tokens": 3}}
    blocking = _chat_anthropic(
        [{"role": "user", "content": "go"}],
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        post_json=lambda *_args: body,
        post_sse=_no_stream,
    )

    assert streamed["wire_state"] == blocking["wire_state"]
    assert streamed["content"] == blocking["content"]
    assert [_call_view(c) for c in streamed["tool_calls"]] == [
        _call_view(c) for c in blocking["tool_calls"]
    ]
    assert streamed["finish_reason"] == blocking["finish_reason"]
    assert streamed["provider_finish_reason"]
    # Every piece of thinking reaches the listener while it streams; the
    # line breaks between blocks are presentation, not content.
    thinking = [b.get("thinking") or "" for b in blocks if b["type"] == "thinking"]
    assert "".join(thought).replace("\n", "") == "".join(thinking).replace("\n", "")


# --- tool arguments ---------------------------------------------------------


def _nested_text(depth: int, shape: str) -> str:
    """``{"path": <depth containers around 1>}`` written without recursing."""
    if shape == "list":
        inner = "[" * depth + "1" + "]" * depth
    else:
        inner = '{"k":' * depth + "1" + "}" * depth
    return '{"path":' + inner + "}"


def _nested(depth: int, shape: str) -> Any:
    value: Any = 1
    for _ in range(depth):
        value = [value] if shape == "list" else {"k": value}
    return {"path": value}


# Descriptors, not values: a value thousands of levels deep cannot even be
# printed by Hypothesis's own reporter.
_ARGUMENT_CASE = st.one_of(
    st.tuples(st.just("object"), _ARGUMENT_OBJECT),
    st.tuples(
        st.just("deep"),
        st.one_of(
            st.integers(MAX_JSON_NESTING - 3, MAX_JSON_NESTING + 3),
            st.sampled_from([600, 3_000]),
        ),
        st.sampled_from(["list", "dict"]),
    ),
    st.tuples(st.just("blank")),
    st.tuples(
        st.just("not_object"),
        # null is the zero-argument spelling above, and a Python str is the
        # text spelling, so the decoded non-objects are numbers, booleans
        # and arrays.
        st.one_of(
            st.booleans(),
            st.integers(-(10**6), 10**6),
            st.floats(allow_nan=False, allow_infinity=False, width=32),
            st.lists(_JSON_SCALAR, max_size=3),
        ),
    ),
    st.tuples(st.just("text"), st.text(max_size=30)),
)


def _spellings(case: tuple) -> list[Any]:
    """The ways the wires carry one call's arguments: as an object or as text."""
    kind = case[0]
    if kind == "object":
        return [case[1], json.dumps(case[1], ensure_ascii=False)]
    if kind == "deep":
        _kind, depth, shape = case
        spellings: list[Any] = [_nested_text(depth, shape)]
        if depth < 900:  # deeper objects are not built: nothing could walk them
            spellings.append(_nested(depth, shape))
        return spellings
    if kind == "blank":
        # A zero-argument call: OpenAI relays send "" or null, Anthropic {}.
        return [None, "", "  ", "\n\t", {}]
    if kind == "not_object":
        return [case[1], json.dumps(case[1])]
    text = case[1]
    try:
        decoded = json.loads(text)
    except (RecursionError, ValueError):
        return [text]
    if decoded is None or isinstance(decoded, str):
        # Not these arguments as an object (see _ARGUMENT_CASE): None is a
        # field left null, the zero-argument call, and a str is a text to
        # parse in its own right.
        return [text]
    return [text, decoded]


@given(case=_ARGUMENT_CASE)
@example(case=("deep", 600, "list")).via("6a685409f")
@example(case=("blank",)).via("9ce6c4638")
@example(case=("text", "null"))
@example(case=("text", '""'))
def test_tool_arguments_parse_totally_and_agree_across_wires(case):
    """Any tool-call arguments become a call object or a named error, on every wire.

    Whatever a model sends as arguments -- an object, a zero-argument call
    (``""``, ``null`` or ``{}``), a scalar, text that is not JSON, or JSON
    nested thousands of levels deep -- normalizing it never raises; exactly
    one of ``arguments`` (an object) and ``parse_error`` is set; JSON deeper
    than ``MAX_JSON_NESTING`` is refused by name; and the Chat spelling (a
    JSON string) and the Anthropic spelling (the decoded object) of the same
    arguments read alike, so a session that switches wires replays the same
    call.

    Generalises: 6a685409f, 9ce6c4638, cb5f8280f.
    """

    readings = []
    for spelling in _spellings(case):
        call = _normalized_tool_call(
            provider="openai", ordinal=0, name="lookup", arguments=spelling
        )
        assert (call["arguments"] is None) != (call["parse_error"] is None)
        assert call["arguments"] is None or isinstance(call["arguments"], dict)
        assert isinstance(call["raw_arguments"], str)
        if call["arguments"] is not None:
            assert json.loads(call["raw_arguments"]) == call["arguments"]
        error = call["parse_error"]
        readings.append(
            (
                call["arguments"],
                error if error == TOO_DEEP_ARGUMENTS else error is not None,
            )
        )
    assert all(reading == readings[0] for reading in readings), readings
    if case[0] == "deep":
        too_deep = case[1] + 1 > MAX_JSON_NESTING
        assert readings[0][1] == (TOO_DEEP_ARGUMENTS if too_deep else False)
    if case[0] == "blank":
        assert readings[0] == ({}, False)


# --- stream failure classification -----------------------------------------


class _Lines:
    """An SSE body that delivers ``events`` and then raises ``failure``."""

    def __init__(self, events: list[dict], failure: BaseException | None):
        self._chunks = [f"data: {json.dumps(e)}\n\n".encode() for e in events]
        self._failure = failure
        self.headers: dict[str, str] = {}

    def read1(self, _size: int = -1) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        if self._failure is not None:
            failure, self._failure = self._failure, None
            raise failure
        return b""

    def close(self) -> None:
        self._chunks = []


_READ_FAILURES = st.sampled_from(
    [
        ConnectionResetError("reset by peer"),
        OSError("socket closed"),
        ValueError("chunked encoding"),
        RuntimeError("anything"),
    ]
)
_HANDLER_FAILURES = st.sampled_from(
    [
        KeyError("choices"),
        TypeError("bad"),
        ValueError("LLM event stream read error"),
        RuntimeError("connection reset"),
        ZeroDivisionError("x"),
    ]
)


@given(
    delivered=st.integers(0, 3),
    where=st.sampled_from(["read", "handler"]),
    read_failure=_READ_FAILURES,
    handler_failure=_HANDLER_FAILURES,
)
@example(
    delivered=1,
    where="handler",
    read_failure=OSError("x"),
    handler_failure=KeyError("choices"),
).via("4e3186f23")
def test_stream_failures_are_classified_by_where_they_happened(
    delivered, where, read_failure, handler_failure
):
    """A stream that breaks is typed by where it broke, never by its words.

    For any number of events delivered first: an exception raised by the
    body's read is a stream read error (``llm_stream_interrupted``, offered a
    continuation), and an exception raised by the caller's own event handler
    is a non-retryable transport error naming the handler, never classified
    as the upstream interrupting the stream -- whatever its message says.
    ``output_committed`` is exactly whether an event reached the handler.

    Generalises: c8d9ae6f1, 4e3186f23.
    """

    from openai4s.llm.models import StreamReadError, llm_failure_code

    events = [{"n": n} for n in range(delivered + (1 if where == "handler" else 0))]
    response = _Lines(events, read_failure if where == "read" else None)
    seen: list[dict] = []

    def on_event(event: dict) -> None:
        seen.append(event)
        if where == "handler" and len(seen) == delivered + 1:
            raise handler_failure

    state = transport.CallState(max_attempts=1, retry_budget=0.0)
    with pytest.raises(LLMError) as raised:
        transport._consume(
            response,
            on_event,
            provider="chatgpt",
            exchange=HTTPExchangeDeadline(5.0),
            call_state=state,
        )
    error = raised.value
    assert isinstance(error, TransportError)
    if where == "read":
        assert isinstance(error, StreamReadError)
        assert llm_failure_code(error) == "llm_stream_interrupted"
        assert error.output_committed is (delivered > 0)
    else:
        assert not isinstance(error, StreamReadError)
        assert llm_failure_code(error) != "llm_stream_interrupted"
        assert "handler" in str(error)
        assert error.retryable is False
        assert error.output_committed is True
