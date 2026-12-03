"""R3-RUN-6: a tool call nested too deep to walk is refused, and the turn goes on.

A model can answer with a tool call whose arguments nest hundreds of levels
(``{"path": [[[[ ... ]]]]}``). Two things then failed, and each ended the whole
turn as "internal error" with nothing the model could act on:

* everything that walks the arguments after they are decoded. The ledger
  copies each reply before it stores it, and a copy recurses twice per level,
  so about 450 levels (under 1 kB of brackets) was enough on every
  interpreter;
* the decoder itself. ``json.loads`` raises ``RecursionError``, which is not a
  ``ValueError``: at about 1,000 levels on Python 3.10 and 3.11, tens of
  thousands on 3.12 and 3.13, about a million on 3.14.

Now JSON from a model may nest ``MAX_JSON_NESTING`` levels. A call past that
is answered like one whose arguments are not JSON at all: the call carries a
``parse_error`` the model reads as the tool's result, and the next action
runs. A reply whose own structure nests deeper is refused by the transport as
a provider error with a name, not an internal one.
"""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pytest

from openai4s import llm
from openai4s.agent.actions import NativeToolCall
from openai4s.agent.ledger import redact_tool_call
from openai4s.agent.loop import Agent
from openai4s.config import LLMConfig, get_config
from openai4s.llm import transport
from openai4s.llm.models import LLMError, TransportError
from openai4s.llm.tooling import (
    MAX_JSON_NESTING,
    _parse_tool_arguments,
    _tool_result_object,
    nests_too_deep,
)
from openai4s.tools.native import ToolSpec

# Deep enough to stop every walker, shallow enough for every decoder CI runs.
WALKABLE_BY_NO_ONE = 600
# Past the decoder of every interpreter CI runs (measured on 3.10 to 3.14).
DECODABLE_BY_NO_ONE = 1_000_000
# The deepest event that fits one line of a stream. Python 3.14 may still
# decode it; every earlier interpreter refuses.
DEEPEST_STREAM_EVENT = 400_000
# Decoded from Python 3.12 on, refused by the decoder before; no walker follows it.
DECODABLE_BY_SOME = 5_000
TOO_DEEP_REPLY = f"LLM response nests deeper than {MAX_JSON_NESTING} levels"

_LOOKUP = ToolSpec(
    "lookup",
    "Look up a scientific fact.",
    {
        "type": "object",
        "properties": {"query": {}},
        "required": ["query"],
    },
)


def _nested(levels: int, core: str = '"x"') -> str:
    """A JSON object whose one value is ``levels - 1`` arrays deep."""
    return '{"query":' + "[" * (levels - 1) + core + "]" * (levels - 1) + "}"


@pytest.mark.parametrize("levels", [WALKABLE_BY_NO_ONE, DECODABLE_BY_NO_ONE])
def test_arguments_nested_too_deep_are_a_parse_error_not_an_exception(levels):
    raw = _nested(levels)
    kept, arguments, parse_error = _parse_tool_arguments(raw)
    assert arguments is None
    assert parse_error == f"tool arguments nest deeper than {MAX_JSON_NESTING} levels"
    assert kept == raw  # exact, like every other argument string


def test_the_limit_is_counted_in_containers():
    at_the_limit = _nested(MAX_JSON_NESTING)
    assert _parse_tool_arguments(at_the_limit)[2] is None
    assert not nests_too_deep(json.loads(at_the_limit))
    one_more = _nested(MAX_JSON_NESTING + 1)
    assert _parse_tool_arguments(one_more)[2] is not None
    assert nests_too_deep(json.loads(one_more))
    # Width is not depth: a long flat list is as shallow as a short one.
    assert not nests_too_deep({"rows": [[n, str(n)] for n in range(50_000)]})


def test_decoded_arguments_nested_too_deep_are_refused_without_being_written_out():
    """The wires that hand over an object (Anthropic, Gemini), not a string."""
    deep: dict = {"query": []}
    node = deep["query"]
    for _ in range(WALKABLE_BY_NO_ONE):
        node.append([])
        node = node[0]
    kept, arguments, parse_error = _parse_tool_arguments(deep)
    assert (kept, arguments) == ("{}", None)
    assert "nest deeper" in parse_error


def test_a_tool_result_too_deep_to_decode_is_passed_on_as_text():
    text = '{"a":' * DECODABLE_BY_NO_ONE + "1" + "}" * DECODABLE_BY_NO_ONE
    assert _tool_result_object(text) == {"output": text}
    walkable = '{"a":' * WALKABLE_BY_NO_ONE + "1" + "}" * WALKABLE_BY_NO_ONE
    assert _tool_result_object(walkable) == {"output": walkable}


@pytest.mark.parametrize(
    "levels", [WALKABLE_BY_NO_ONE, DECODABLE_BY_SOME, DECODABLE_BY_NO_ONE]
)
def test_the_ledger_redacts_such_a_call_as_text(levels):
    """The ledger decodes the raw arguments again, to redact secrets in them.

    Its own walk follows 600 levels from Python 3.12 on (a comprehension no
    longer costs a frame) and not before, so the middle depth is the one that
    holds the depth check there.
    """
    raw = _nested(levels, core='{"api_key":"sk-not-a-real-key"}')
    _raw, arguments, parse_error = _parse_tool_arguments(raw)
    call = NativeToolCall(
        id="call-1",
        wire_id="call-1",
        name="lookup",
        ordinal=0,
        raw_arguments=raw,
        arguments=arguments,
        parse_error=parse_error,
        provider_meta={},
    )
    canonical, stored_raw = redact_tool_call(call)
    assert canonical["parse_error"] == parse_error
    assert isinstance(stored_raw, str) and "sk-not-a-real-key" not in stored_raw


# -- the wires ----------------------------------------------------------------


def _cfg(provider: str) -> LLMConfig:
    return LLMConfig(
        provider=provider,
        api_key="test-key",
        base_url="https://model.invalid/v1",
        model="test-model",
    )


def _openai_body(arguments: str) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": arguments},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {},
    }


@pytest.mark.parametrize("levels", [WALKABLE_BY_NO_ONE, DECODABLE_BY_NO_ONE])
def test_an_openai_reply_carries_the_call_with_its_parse_error(monkeypatch, levels):
    raw = _nested(levels)
    monkeypatch.setattr(transport, "post_json", lambda *_a, **_k: _openai_body(raw))
    reply = llm.chat(
        [{"role": "user", "content": "look it up"}],
        _cfg("chatgpt"),
        tools=[_LOOKUP],
    )
    (call,) = reply["tool_calls"]
    assert call["arguments"] is None and "nest deeper" in call["parse_error"]


def _anthropic_stream(partial_json: str) -> list[dict]:
    return [
        {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "lookup",
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": partial_json},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]


@pytest.mark.parametrize("levels", [WALKABLE_BY_NO_ONE, DECODABLE_BY_NO_ONE])
def test_an_anthropic_stream_keeps_a_wire_block_the_next_request_can_carry(
    monkeypatch, levels
):
    events = _anthropic_stream(_nested(levels))

    def post_sse(url, payload, headers, timeout, on_event):
        for event in events:
            on_event(event)

    monkeypatch.setattr(transport, "post_sse", post_sse)
    reply = llm.chat(
        [{"role": "user", "content": "look it up"}],
        _cfg("claude"),
        tools=[_LOOKUP],
        on_delta=lambda _text: None,
    )
    (call,) = reply["tool_calls"]
    assert call["arguments"] is None and "nest deeper" in call["parse_error"]
    (block,) = reply["wire_state"]["anthropic_content"]
    assert block["input"] == {}


# -- the transport: a reply whose own structure is too deep --------------------


class _Reply(io.BytesIO):
    """What the open seam hands back for a whole-body read."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.headers: dict = {}


class _Stream:
    """What the open seam hands back for an event stream: its lines."""

    def __init__(self, body: bytes):
        self._lines = body.splitlines(keepends=True)

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        pass


def _gemini_body(levels: int) -> bytes:
    """A Gemini reply: its tool call's arguments are part of the body itself."""
    args = "[" * levels + "]" * levels
    return (
        '{"candidates":[{"content":{"parts":[{"functionCall":'
        '{"name":"lookup","args":{"query":' + args + "}}}]}}]}"
    ).encode()


@pytest.mark.parametrize("levels", [WALKABLE_BY_NO_ONE, DECODABLE_BY_NO_ONE])
def test_a_reply_nested_too_deep_is_a_named_provider_error(monkeypatch, levels):
    monkeypatch.setattr(
        transport, "_urlopen", lambda *_a, **_k: _Reply(_gemini_body(levels))
    )
    with pytest.raises(LLMError) as refused:
        transport.post_json("https://model.invalid/v1/x", {}, {}, 5, max_attempts=1)
    assert str(refused.value) == TOO_DEEP_REPLY


@pytest.mark.parametrize("levels", [WALKABLE_BY_NO_ONE, DEEPEST_STREAM_EVENT])
def test_a_stream_event_nested_too_deep_is_a_named_provider_error(monkeypatch, levels):
    stream = b"data: " + _gemini_body(levels) + b"\n\n"
    monkeypatch.setattr(
        transport,
        "_urlopen",
        lambda *_a, **_k: _Stream(stream),
    )
    seen: list[dict] = []
    with pytest.raises(LLMError) as refused:
        transport.post_sse(
            "https://model.invalid/v1/x", {}, {}, 5, seen.append, max_attempts=1
        )
    assert seen == []  # the handler never saw a structure it could not walk
    # What the model sent, by name. Not a read failure: that one offers the
    # user a continuation, which would only ask for the same reply again.
    assert str(refused.value) == TOO_DEEP_REPLY
    assert not isinstance(refused.value, TransportError)


# -- the turn -----------------------------------------------------------------


def test_the_call_is_answered_with_its_error_and_the_run_goes_on(
    tmp_path: Path, monkeypatch
):
    """The whole path, from the bytes of a provider reply to a finished run.

    Only the transport is replaced: the adapter, the action router, the ledger
    and the kernel are the real ones.
    """
    bodies = [
        _openai_body(_nested(WALKABLE_BY_NO_ONE)),
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": (
                            "```python\nprint('still here')\n"
                            "host.submit_output({'after': True}, ['Ran a cell'])\n```"
                        ),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {},
        },
    ]
    requests: list[dict] = []

    def post_json(url, payload, headers, timeout, **_kwargs):
        requests.append(payload)
        return bodies[len(requests) - 1]

    monkeypatch.setattr(transport, "post_json", post_json)
    monkeypatch.setattr(
        transport,
        "post_sse",
        lambda *_a, **_k: pytest.fail("this run does not stream"),
    )
    cfg = dataclasses.replace(get_config(), llm=_cfg("chatgpt"))
    result = Agent(cfg=cfg, use_skills=False, allow_delegate=False, max_turns=4).run(
        "List the workspace, then say you are still here."
    )
    assert result["stop_reason"] == "submitted", result
    assert result["submitted_output"]["output"] == {"after": True}
    # The model was told why its call did nothing, as that call's result.
    answered = [m for m in requests[1]["messages"] if m.get("role") == "tool"]
    assert len(answered) == 1 and "nest deeper" in answered[0]["content"]
