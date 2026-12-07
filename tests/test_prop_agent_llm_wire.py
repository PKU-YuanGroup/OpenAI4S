"""Property tests for what a provider call leaves behind: its usage, its history.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| metering trust lost or forged by a copy | ``test_usage_evidence_travels_with_the_type`` | 09771cf40, fa8105314, cc801345c |
| the same for a measured verdict merged with, or written over by, other keys | ``test_a_measured_verdict_merged_with_keys_meters_as_its_evidence``, ``test_a_measured_verdict_written_in_place_meters_as_its_evidence`` | 09771cf40 |
| a sum of calls drops what one call carried | ``test_reviewer_usage_sum_keeps_every_call`` | 0cd800ef2 |
| a call charged that never reached the provider, or a meter that raises | ``test_charge_call_meters_exactly_the_calls_that_reached_the_provider`` | 4287ee420 |
| another wire's call metadata replayed as Gemini Part fields | ``test_gemini_replays_any_wires_call_with_part_fields_only`` | 41493a589, 974dafd15 |
"""

from __future__ import annotations

import copy
import json
import pickle
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import LLMConfig
from openai4s.llm.capabilities import normalize_usage
from openai4s.llm.messages import _gemini_contents
from openai4s.llm.providers.anthropic import _chat_anthropic
from openai4s.llm.providers.gemini import _chat_gemini
from openai4s.llm.providers.openai import _chat_openai
from openai4s.llm.providers.responses import _chat_responses
from openai4s.llm.usage import (
    MeasuredUsage,
    RawUsage,
    UsageMetrics,
    charge_call,
    copy_usage,
    measured_usage,
    unanswered_sends,
    with_unanswered_sends,
)
from openai4s.review import _sum_usage

# --- usage values ----------------------------------------------------------

_COUNTERS = (
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_read",
    "reasoning_tokens",
    "promptTokenCount",
    "candidatesTokenCount",
    "note",
)
_RAW = st.dictionaries(
    st.sampled_from(_COUNTERS),
    st.one_of(st.integers(-3, 10**6), st.none(), st.text(max_size=3)),
    max_size=6,
)
_WIRES = st.sampled_from(["chatgpt", "claude", "gemini", "openai_responses"])


@st.composite
def _usage(draw: Any) -> Any:
    """A usage value as some producer in the tree hands it on."""

    raw = draw(_RAW, label="raw")
    final = draw(st.booleans(), label="final")
    kind = draw(
        st.sampled_from(["raw", "normalized", "measured", "unattested", "none"]),
        label="kind",
    )
    if kind == "raw":
        return RawUsage(raw, final=final)
    if kind == "none":
        return normalize_usage(None, draw(_WIRES))
    if kind == "unattested":
        value: Any = UsageMetrics(raw)
    else:
        value = normalize_usage(RawUsage(raw, final=final), draw(_WIRES))
    value = with_unanswered_sends(value, draw(st.integers(0, 3), label="unanswered"))
    return measured_usage(value) if kind == "measured" else value


def _verdict(value: Any) -> tuple[dict, int]:
    return dict(measured_usage(value)), unanswered_sends(value)


def _preserving_copies(value: Any, extra: dict) -> dict[str, Any]:
    copies = {
        "copy.copy": copy.copy(value),
        "copy.deepcopy": copy.deepcopy(value),
        ".copy()": value.copy(),
        "pickle": pickle.loads(pickle.dumps(value)),
        "copy_usage": copy_usage(value),
        "copy_usage projected": copy_usage(value, extra),
        "measured_usage": measured_usage(value),
    }
    if isinstance(value, UsageMetrics):
        # Evidence, not keys: merging keys into normalized usage changes no
        # verdict. (A RawUsage's keys are its counters, so a merge is a new
        # value. A MeasuredUsage is merged in the property below.)
        copies["value | extra"] = value | extra
        copies["extra | value"] = extra | value
    else:
        copies["value | {}"] = value | {}
        copies["{} | value"] = {} | value
    return copies


def _stripping_copies(value: Any) -> dict[str, Any]:
    return {
        "dict()": dict(value),
        "{**}": {**value},
        "json": json.loads(json.dumps(value)),
    }


@given(value=_usage(), extra=_RAW)
@example(
    value=normalize_usage(
        RawUsage({"prompt_tokens": 1200, "completion_tokens": 340}, final=False),
        "chatgpt",
    ),
    extra={},
).via("09771cf40")
@example(
    value=with_unanswered_sends(
        normalize_usage(RawUsage({"input_tokens": 9}, final=True), "claude"), 2
    ),
    extra={},
).via("fa8105314")
def test_usage_evidence_travels_with_the_type(value, extra):
    """A usage value meters by its type's evidence, never by its keys.

    Every copy Python lets the type intercept (copy, deepcopy, ``.copy()``,
    pickle, ``|`` either way round, ``copy_usage``, a second ``measured_usage``)
    meters exactly as the original, the same counters and the same unanswered
    sends, whatever keys the copy adds; every copy that strips the type
    (``dict()``, ``{**x}``, a JSON round trip) meters as nothing, so no copy can
    certify counters the evidence refused.

    Generalises: 09771cf40, fa8105314, cc801345c.
    """

    original = _verdict(value)
    for how, kept in _preserving_copies(value, extra).items():
        assert _verdict(kept) == original, how
    for how, stripped in _stripping_copies(value).items():
        assert _verdict(stripped) == ({}, 0), how
    if isinstance(value, (UsageMetrics, MeasuredUsage)):
        # A typed value's verdict is its evidence's, not a key scan.
        evidence = value.evidence
        expected = (
            dict(evidence.counters) if evidence.final and evidence.attested else {}
        )
        assert original[0] == expected


@given(raw=_RAW, final=st.booleans(), wire=_WIRES, extra=_RAW)
@example(
    raw={"input_tokens": 5, "output_tokens": 2},
    final=True,
    wire="claude",
    extra={"input_tokens": -1},
)
@example(
    raw={"input_tokens": 5, "output_tokens": 2},
    final=True,
    wire="claude",
    extra={"input_tokens": None, "output_tokens": "x", "total_tokens": 10**6},
)
@example(raw={}, final=False, wire="chatgpt", extra={"prompt_tokens": 9})
def test_a_measured_verdict_merged_with_keys_meters_as_its_evidence(
    raw, final, wire, extra
):
    """A verdict merged with other keys meters as the verdict it was.

    ``|`` either way round rebuilds a ``MeasuredUsage`` around the merged
    keys; ``measured_usage`` reads its evidence, so no merged key -- None, a
    negative, text, a counter the measurement never saw -- is charged, and
    the unanswered sends it carried are kept.

    Generalises: 09771cf40.
    """

    verdict = measured_usage(normalize_usage(RawUsage(raw, final=final), wire))
    assert _verdict(verdict | extra) == _verdict(verdict)
    assert _verdict(extra | verdict) == _verdict(verdict)


@pytest.mark.parametrize("unanswered", [0, 2])
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda v: v.update(input_tokens=-1), id="update"),
        pytest.param(lambda v: v.__setitem__("total_tokens", "x"), id="setitem"),
        pytest.param(lambda v: v.__ior__({"cache_read": None}), id="|="),
        pytest.param(lambda v: v.pop("input_tokens"), id="pop"),
        pytest.param(lambda v: v.clear(), id="clear"),
    ],
)
def test_a_measured_verdict_written_in_place_meters_as_its_evidence(write, unanswered):
    """Writes ``|`` does not route through change the keys, not the verdict."""

    usage = normalize_usage(
        RawUsage({"input_tokens": 5, "output_tokens": 2}, final=True), "claude"
    )
    verdict = measured_usage(with_unanswered_sends(usage, unanswered))
    before = _verdict(verdict)
    assert before[0]["input_tokens"] == 5 and before[1] == unanswered
    write(verdict)
    assert _verdict(verdict) == before
    # and a second measurement of the written value is the same verdict again
    again = measured_usage(verdict)
    assert isinstance(again, MeasuredUsage) and _verdict(again) == before


@pytest.mark.parametrize("merged", [1.0, True, "1"], ids=["float", "bool", "text"])
def test_a_verdict_merged_with_an_equal_count_still_meters_an_int(merged):
    """A merged value equal to the count (``1.0 == True == 1``) is not it."""

    usage = normalize_usage(
        RawUsage({"input_tokens": 1, "output_tokens": 2}, final=True), "claude"
    )
    verdict = measured_usage(usage)
    for value in (
        verdict | {"input_tokens": merged},
        {"input_tokens": merged} | verdict,
    ):
        metered = measured_usage(value)
        assert dict(metered) == dict(verdict) and metered["input_tokens"] == 1
        assert all(type(count) is int for count in metered.values())


# --- a reviewer's several calls metered as one -----------------------------


@st.composite
def _call_usage(draw: Any) -> Any:
    """What one reviewer step leaves: a reply's usage, or an error's fallback."""

    kind = draw(st.sampled_from(["reply", "reply", "none", "plain"]))
    if kind == "none":
        return None
    if kind == "plain":
        return draw(_RAW)  # `getattr(error, "usage", None) or {}` and the like
    return draw(_usage())


def _keywise_sum(values: list[dict]) -> dict:
    totals: dict[str, int] = {}
    for counters in values:
        for key, count in counters.items():
            totals[key] = totals.get(key, 0) + count
    return totals


def _attested(value: Any) -> bool:
    evidence = getattr(value, "evidence", None)
    return evidence is not None and evidence.final and evidence.attested


@given(usages=st.lists(_call_usage(), max_size=4))
@example(
    usages=[
        with_unanswered_sends(
            normalize_usage(RawUsage({"input_tokens": 4}, final=True), "claude"), 1
        ),
        normalize_usage(RawUsage({"input_tokens": 5}, final=True), "claude"),
    ]
).via("0cd800ef2")
def test_reviewer_usage_sum_keeps_every_call(usages):
    """The sum of a reviewer's calls meters as the calls would, one by one.

    For any sequence of step usages, the summed usage carries every step's
    unanswered sends; its counters are the key-wise sum of every step's
    measured counters when every step is attested, and nothing when any step
    is not.

    Generalises: 0cd800ef2.
    """

    total = _sum_usage(list(usages))

    assert unanswered_sends(total) == sum(unanswered_sends(u) for u in usages)
    if len(usages) == 1 or all(_attested(u) for u in usages):
        expected = _keywise_sum([dict(measured_usage(u)) for u in usages])
    else:
        expected = {}
    assert dict(measured_usage(total)) == expected


# --- charging one call -------------------------------------------------------


class _Failure(Exception):
    pass


@st.composite
def _outcome(draw: Any) -> tuple[Any, bool]:
    """An outcome and whether it reached the provider."""

    kind = draw(
        st.sampled_from(
            ["reply", "empty-reply", "started", "not-started", "no-usage", "interrupt"]
        )
    )
    usage = draw(st.one_of(st.none(), _RAW))
    if kind == "reply":
        return {"content": "x", "usage": usage}, True
    if kind == "empty-reply":
        return draw(st.sampled_from([None, {}])), True
    error: BaseException = KeyboardInterrupt() if kind == "interrupt" else _Failure()
    if kind in ("started", "not-started"):
        error.usage = usage  # type: ignore[attr-defined]
        error.llm_not_started = kind == "not-started"  # type: ignore[attr-defined]
        if kind == "started" and draw(st.booleans()):
            del error.llm_not_started  # type: ignore[attr-defined]
    elif kind == "interrupt" and draw(st.booleans()):
        error.usage = usage  # type: ignore[attr-defined]
        return error, True
    return error, kind == "started"


@given(outcome=_outcome(), sink_raises=st.booleans())
def test_charge_call_meters_exactly_the_calls_that_reached_the_provider(
    outcome, sink_raises
):
    """A call is charged once if it reached the provider, never otherwise.

    For a reply (even an empty one) or a failure that carries usage and is
    not marked ``llm_not_started``, the sink receives that usage once; for a
    failure raised before any request left, or one with no usage at all, the
    sink is never called. Either way ``charge_call`` returns normally, even
    when the meter itself raises, because metering never changes an answer.

    Generalises: 4287ee420.
    """

    value, reached = outcome
    seen: list[Any] = []

    def sink(usage: Any) -> None:
        seen.append(usage)
        if sink_raises:
            raise RuntimeError("the meter is down")

    charge_call(sink, value)
    charge_call(None, value)

    if not reached:
        assert seen == []
    elif isinstance(value, BaseException):
        assert seen == [value.usage]  # type: ignore[attr-defined]
    else:
        assert seen == [(value or {}).get("usage")]


# --- a history recorded on one wire, replayed on Gemini ---------------------

#: Every field a Gemini ``Part`` may carry.
_GEMINI_PART_FIELDS = frozenset(
    {
        "text",
        "inlineData",
        "fileData",
        "functionCall",
        "functionResponse",
        "executableCode",
        "codeExecutionResult",
        "thought",
        "thoughtSignature",
        "videoMetadata",
        "partMetadata",
    }
)
_MIGRATION_MARKER = "skip_thought_signature_validator"

_ARG_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=12,
)
_ARG_VALUE = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-1000, 1000), _ARG_TEXT),
    lambda children: st.one_of(
        st.lists(children, max_size=2),
        st.dictionaries(_ARG_TEXT, children, max_size=2),
    ),
    max_leaves=5,
)
_CALL = st.tuples(
    st.sampled_from(["lookup", "read_text_file", "web_fetch"]),
    st.dictionaries(_ARG_TEXT, _ARG_VALUE, max_size=3),
)
_TURN = st.tuples(
    st.sampled_from(["chatgpt", "claude", "openai_responses", "legacy", "gemini"]),
    _ARG_TEXT,
    st.lists(_CALL, min_size=1, max_size=3),
    st.one_of(st.none(), st.text("abcdef0123456789", min_size=1, max_size=8)),
    st.booleans(),
)


def _cfg(provider: str, model: str) -> LLMConfig:
    return LLMConfig(
        provider=provider,
        api_key="test-key",
        base_url="https://provider.invalid/v1",
        model=model,
    )


def _no_stream(*_args: Any) -> None:
    raise AssertionError("a blocking call must not stream")


def _recorded(turn: int, spec: tuple) -> tuple[dict, str | None]:
    """The assistant message the wire records, and its native signature."""

    source, text, calls, signature, keep_wire_state = spec
    question = [{"role": "user", "content": "go"}]
    ids = [f"call_{turn}_{n}" for n in range(len(calls))]
    if source in ("chatgpt", "legacy"):
        wire_calls = [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for call_id, (name, args) in zip(ids, calls)
        ]
        if source == "legacy":
            return {
                "role": "assistant",
                "content": text,
                "tool_calls": wire_calls,
            }, None
        body = {
            "choices": [
                {
                    "message": {"content": text or None, "tool_calls": wire_calls},
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {},
        }
        cfg = _cfg("chatgpt", "gpt-4.1")
        reply = _chat_openai(
            question,
            cfg,
            cfg.base_url,
            cfg.model,
            None,
            None,
            None,
            post_json=lambda *_a: body,
            post_sse=_no_stream,
        )
        return reply["assistant_message"], None
    if source == "claude":
        blocks: list[dict] = [{"type": "text", "text": text}] if text else []
        blocks += [
            {"type": "tool_use", "id": call_id, "name": name, "input": args}
            for call_id, (name, args) in zip(ids, calls)
        ]
        body = {"content": blocks, "stop_reason": "tool_use", "usage": {}}
        cfg = _cfg("claude", "claude-sonnet-4-5")
        reply = _chat_anthropic(
            question,
            cfg,
            cfg.base_url,
            cfg.model,
            None,
            None,
            None,
            post_json=lambda *_a: body,
            post_sse=_no_stream,
        )
        return reply["assistant_message"], None
    if source == "openai_responses":
        items = [
            {
                "type": "function_call",
                "id": f"fc_{call_id}",
                "call_id": call_id,
                "name": name,
                "arguments": json.dumps(args),
                "status": "completed",
            }
            for call_id, (name, args) in zip(ids, calls)
        ]

        def post_sse(url, payload, headers, timeout, on_event):
            for index, item in enumerate(items):
                on_event(
                    {
                        "type": "response.output_item.done",
                        "output_index": index,
                        "item": item,
                    }
                )
            on_event(
                {
                    "type": "response.completed",
                    "response": {"status": "completed", "output": items},
                }
            )

        cfg = _cfg("openai_responses", "gpt-5")
        reply = _chat_responses(
            question, cfg, cfg.base_url, cfg.model, None, None, None, post_sse=post_sse
        )
        return reply["assistant_message"], None
    parts: list[dict] = [{"text": text}] if text else []
    for n, (call_id, (name, args)) in enumerate(zip(ids, calls)):
        function: dict = {"name": name, "args": args}
        if n % 2 == 0:
            function["id"] = call_id
        part: dict = {"functionCall": function}
        if signature is not None and n == 0:
            # Gemini signs the first call of a parallel set.
            part["thoughtSignature"] = signature
        parts.append(part)
    body = {
        "candidates": [
            {"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}
        ]
    }
    cfg = _cfg("gemini", "gemini-2.5-pro")
    reply = _chat_gemini(
        question,
        cfg,
        cfg.base_url,
        cfg.model,
        None,
        None,
        None,
        post_json=lambda *_a: body,
    )
    message = dict(reply["assistant_message"])
    if not keep_wire_state:
        # A history stored without its wire state replays from the calls.
        message.pop("wire_state", None)
    return message, signature


@given(
    turns=st.lists(_TURN, min_size=1, max_size=3),
    model=st.sampled_from(
        ["gemini-2.5-pro", "gemini-3-pro-preview", "gemini-3.1-flash", "Gemini-3-Pro"]
    ),
)
@example(
    turns=[("claude", "", [("lookup", {"query": "ATP"})], None, True)],
    model="gemini-2.5-pro",
).via("41493a589")
@example(
    turns=[("openai_responses", "", [("lookup", {"query": "ATP"})], None, True)],
    model="gemini-3-pro-preview",
).via("974dafd15")
def test_gemini_replays_any_wires_call_with_part_fields_only(turns, model):
    """A call recorded on any wire replays on Gemini as a well-formed Part.

    For any history whose tool turns were recorded by the OpenAI Chat,
    Anthropic, Responses or Gemini adapters (or the legacy OpenAI history
    shape), each assistant turn replays as one model turn whose parts carry
    only Gemini Part fields, whose function calls are the recorded calls in
    order (name, arguments, wire id), and whose thought signature is the
    Gemini part's own when it had one, Google's migration marker on a
    Gemini 3 model for a call another wire recorded, and absent otherwise.

    Generalises: 41493a589, 974dafd15.
    """

    history: list[dict] = [{"role": "user", "content": "go"}]
    expected: list[tuple[str, list[tuple], str | None]] = []
    for turn, spec in enumerate(turns):
        message, signature = _recorded(turn, spec)
        history.append(message)
        for call in message["tool_calls"]:
            name = call.get("name") or call["function"]["name"]
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "name": name,
                    "content": "ok",
                }
            )
        ids = [f"call_{turn}_{n}" for n in range(len(spec[2]))]
        if spec[0] == "gemini":
            ids = [call_id if n % 2 == 0 else None for n, call_id in enumerate(ids)]
        recorded = [(name, args, ids[n]) for n, (name, args) in enumerate(spec[2])]
        expected.append((spec[0], recorded, signature))

    _system, contents = _gemini_contents(history, model=model)

    model_turns = [content for content in contents if content.get("role") == "model"]
    assert len(model_turns) == len(expected)
    gemini_3 = model.lower().startswith(("gemini-3-", "gemini-3."))
    for content, (source, recorded, signature) in zip(model_turns, expected):
        for part in content["parts"]:
            assert set(part) <= _GEMINI_PART_FIELDS, set(part) - _GEMINI_PART_FIELDS
        calls = [part for part in content["parts"] if "functionCall" in part]
        assert [
            (
                part["functionCall"]["name"],
                part["functionCall"]["args"],
                part["functionCall"].get("id"),
            )
            for part in calls
        ] == recorded
        for n, part in enumerate(calls):
            if source == "gemini":
                want = signature if n == 0 else None
            else:
                want = _MIGRATION_MARKER if gemini_3 else None
            assert part.get("thoughtSignature") == want, (source, n)
