"""A send abandoned unanswered is metered as a call of its own.

When a request got no byte of a response before the read timeout it is asked
again once, and the provider may have generated -- and billed -- a reply
nobody read. Both sends are calls: the one that answered with its counters,
the abandoned one with usage nobody will learn, recorded the way a call that
reached the provider and brought nothing back is recorded -- a per-call row
without usage, and in team mode the same ``llm_*_unknown`` rows (or the
meter's own non-enforcing kind). The count rides on the usage evidence from
``llm.chat`` to ``record_session_llm_usage``, the one session meter, so every
caller that charges a call through it records both.

The provider is a stand-in on socketpairs (``tests/test_llm_no_response_retry``).
"""

from __future__ import annotations

import dataclasses
import json
import time

import pytest

from openai4s.agent.ledger import RuntimeActionLedger
from openai4s.config import LLMConfig, get_config
from openai4s.llm import client, transport
from openai4s.llm.models import ResponseHeaderTimeoutError
from openai4s.llm.usage import (
    MeasuredUsage,
    UsageMetrics,
    charge_call,
    copy_usage,
    measured_usage,
    unanswered_sends,
    usage_evidence,
    with_unanswered_sends,
)
from openai4s.storage.governance import record_session_llm_usage
from openai4s.store import get_store
from tests.test_llm_no_response_retry import peers

pytestmark = pytest.mark.stubbed_backend

_COMPLETION = {
    "id": "chatcmpl-stand-in",
    "object": "chat.completion",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "All done."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
}
_BODY = json.dumps(_COMPLETION).encode()
_ANSWER = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
    b"Content-Length: " + str(len(_BODY)).encode() + b"\r\n\r\n" + _BODY
)


def _cfg(timeout_s: float = 0.1) -> LLMConfig:
    return LLMConfig(
        provider="chatgpt",
        base_url="http://model.invalid/v1",
        model="stand-in-model",
        api_key="test-key",
        timeout_s=timeout_s,
        retry_max_delay_s=1,
    )


#: An Agent's request is large, and the read timeout also bounds writing it;
#: the silence under test lasts this long instead of 0.1 s.
_AGENT_TIMEOUT_S = 0.5


def _chat(state):
    return client.chat(
        [{"role": "user", "content": "hi"}],
        _cfg(),
        post_json=transport.post_json,
        post_sse=transport.post_sse,
        call_state=state,
    )


def _usage(inp, out, unanswered=0):
    counters = {"input_tokens": inp, "output_tokens": out}
    usage = UsageMetrics(counters, usage_evidence(counters, counters))
    return with_unanswered_sends(usage, unanswered)


def _owned_session(store):
    root = store.new_frame(kind="turn", project_id="default", status="done")
    user = store.team.create_user(username="metered", password="fake-pass")
    store.team.set_session_owner(root, user["id"], project_id="default")
    return root, user


def _ledger(store, user_id):
    return sorted(
        (row["kind"], row["amount"])
        for row in store._conn.execute(
            "SELECT kind, amount FROM usage_ledger WHERE user_id=?", (user_id,)
        )
    )


def _call_rows(store, root):
    return [
        (row["purpose"], row["usage"])
        for row in store._conn.execute(
            "SELECT purpose, usage FROM llm_usage_calls WHERE root_frame_id=?"
            " ORDER BY call_id",
            (root,),
        )
    ]


# --------------------------------------------------------------------------
# what llm.chat says about the call
# --------------------------------------------------------------------------


def test_the_reply_says_a_send_went_unanswered_before_it(monkeypatch):
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, b"", _ANSWER) as scripted:
        reply = _chat(state)
    assert scripted.used == 2
    assert unanswered_sends(reply["usage"]) == 1
    # The answered send keeps its own counters.
    assert measured_usage(reply["usage"])["input_tokens"] == 10


def test_a_call_that_failed_after_its_replay_says_both_sends_went_out(monkeypatch):
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, b"", b"") as scripted:
        with pytest.raises(ResponseHeaderTimeoutError) as caught:
            _chat(state)
    assert scripted.used == 2
    assert caught.value.llm_not_started is False
    assert unanswered_sends(caught.value.usage) == 1


def test_a_call_answered_the_first_time_says_nothing_more(monkeypatch):
    state = transport.CallState(max_delay=0.01)
    with peers(monkeypatch, _ANSWER) as scripted:
        reply = _chat(state)
    assert scripted.used == 1
    assert unanswered_sends(reply["usage"]) == 0


def test_the_count_survives_every_copy_a_meter_makes():
    usage = _usage(10, 2, unanswered=1)
    assert unanswered_sends(copy_usage(usage)) == 1
    assert unanswered_sends(measured_usage(usage)) == 1
    assert measured_usage(usage) == {"input_tokens": 10, "output_tokens": 2}
    # A verdict with no counters still carries it, and the Action Ledger's
    # normalisation keeps such a verdict instead of dropping it as empty.
    unmeasured = with_unanswered_sends(UsageMetrics({}, usage_evidence({}, {})), 1)
    kept = RuntimeActionLedger._canonical_usage(unmeasured)
    assert isinstance(kept, MeasuredUsage)
    assert dict(kept) == {} and unanswered_sends(kept) == 1
    assert (
        RuntimeActionLedger._canonical_usage(UsageMetrics({}, usage_evidence({}, {})))
        is None
    )


# --------------------------------------------------------------------------
# what the meters record
# --------------------------------------------------------------------------


def test_charging_the_call_records_the_abandoned_send_as_a_call(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    root, user = _owned_session(store)
    reply = {"content": "ok", "usage": _usage(10, 2, unanswered=1)}

    charge_call(
        lambda usage: record_session_llm_usage(
            store, root, usage, purpose="kernel_llm"
        ),
        reply,
    )

    rows = _call_rows(store, root)
    assert [purpose for purpose, _usage_json in rows] == ["kernel_llm", "kernel_llm"]
    assert json.loads(rows[0][1]) == {"input_tokens": 10, "output_tokens": 2}
    assert rows[1][1] is None
    assert _ledger(store, user["id"]) == [
        ("llm_input_tokens", 10.0),
        ("llm_input_tokens_unknown", 1.0),
        ("llm_output_tokens", 2.0),
        ("llm_output_tokens_unknown", 1.0),
    ]


def test_a_non_enforcing_meter_records_it_under_its_own_kind(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    root, user = _owned_session(store)
    record_session_llm_usage(
        store,
        root,
        _usage(10, 2, unanswered=1),
        unmeasured_kind="llm_overhead_unmeasured",
        purpose="title",
    )
    kinds = [kind for kind, _amount in _ledger(store, user["id"])]
    assert "llm_input_tokens_unknown" not in kinds
    assert kinds.count("llm_overhead_unmeasured") == 2


def test_a_call_without_an_abandoned_send_is_recorded_as_before(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    root, user = _owned_session(store)
    record_session_llm_usage(store, root, _usage(10, 2), purpose="kernel_llm")
    assert len(_call_rows(store, root)) == 1
    assert _ledger(store, user["id"]) == [
        ("llm_input_tokens", 10.0),
        ("llm_output_tokens", 2.0),
    ]


def test_an_agent_turn_records_its_abandoned_send_beside_its_ledger_row(
    monkeypatch,
):
    """End to end: a real Agent turn whose first request got no answer.

    The Action Ledger holds the answered call with its counters; the
    abandoned one is a call of its own on the Usage page, with no usage, and
    charges the session owner an unknown call.
    """
    from openai4s.agent.loop import Agent

    base = get_config()
    cfg = dataclasses.replace(base, llm=_cfg(_AGENT_TIMEOUT_S))
    store = get_store(base.db_path)
    root, user = _owned_session(store)
    started = int(time.time() * 1000)
    with peers(monkeypatch, b"", _ANSWER) as scripted:
        agent = Agent(
            cfg=cfg,
            use_skills=False,
            allow_delegate=False,
            max_turns=1,
            frame_id=root,
        )
        agent.run("say hello")
    assert scripted.used == 2

    report = store.governance.personal_usage(
        since_ms=started - 1000, until_ms=int(time.time() * 1000) + 1000
    )
    assert report["total"]["calls"] == 2
    assert report["total"]["unknown_calls"] == 1
    assert report["total"]["fresh_input"] == 10
    purposes = {row["purpose"]: row for row in report["purposes"]}
    assert purposes["agent"]["calls"] == 2
    assert _call_rows(store, root) == [("agent", None)]
    ledger = _ledger(store, user["id"])
    assert ("llm_input_tokens", 10.0) in ledger
    assert ("llm_input_tokens_unknown", 1.0) in ledger
    assert ("llm_output_tokens_unknown", 1.0) in ledger


def test_a_send_abandoned_before_a_reply_without_counters_is_still_a_call(
    monkeypatch,
):
    """The answering provider reported no usage: both calls are unknown.

    The Action Ledger stores no counters for such a reply, and used to hand
    its meter nothing at all, which would have dropped the abandoned send
    with it.
    """
    from openai4s.agent.loop import Agent

    body = json.dumps(
        {key: value for key, value in _COMPLETION.items() if key != "usage"}
    )
    answer = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body.encode()
    )
    base = get_config()
    cfg = dataclasses.replace(base, llm=_cfg(_AGENT_TIMEOUT_S))
    store = get_store(base.db_path)
    root, user = _owned_session(store)
    started = int(time.time() * 1000)
    with peers(monkeypatch, b"", answer) as scripted:
        Agent(
            cfg=cfg, use_skills=False, allow_delegate=False, max_turns=1, frame_id=root
        ).run("say hello")
    assert scripted.used == 2

    report = store.governance.personal_usage(
        since_ms=started - 1000, until_ms=int(time.time() * 1000) + 1000
    )
    assert report["total"]["calls"] == 2
    assert report["total"]["unknown_calls"] == 2
    assert _call_rows(store, root) == [("agent", None)]
    kinds = [kind for kind, _amount in _ledger(store, user["id"])]
    assert kinds.count("llm_input_tokens_unknown") == 2
    assert kinds.count("llm_output_tokens_unknown") == 2


def test_a_review_that_sums_several_calls_keeps_their_abandoned_sends():
    """The Reviewer meters one usage for all of its calls; an abandoned send
    of any of them is still a call the meter records."""
    from openai4s.review import _sum_usage

    total = _sum_usage([_usage(10, 2, unanswered=1), _usage(5, 1)])
    assert measured_usage(total) == {"input_tokens": 15, "output_tokens": 3}
    assert unanswered_sends(total) == 1
    # A call without evidence makes the sum unattested; the count stays.
    unattested = _sum_usage([_usage(10, 2, unanswered=1), {"input_tokens": 1}])
    assert measured_usage(unattested) == {}
    assert unanswered_sends(unattested) == 1
    assert unanswered_sends(_sum_usage([_usage(1, 1), _usage(2, 2)])) == 0


# --------------------------------------------------------------------------
# the G-53 fallback goes on under the same call state
# --------------------------------------------------------------------------

_DECLINED_BODY = json.dumps(
    {
        **_COMPLETION,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": ""},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 0, "total_tokens": 7},
    }
).encode()
#: An empty stop: the G-53 fallback takes the turn over after it.
_DECLINED = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
    b"Content-Length: "
    + str(len(_DECLINED_BODY)).encode()
    + b"\r\n\r\n"
    + _DECLINED_BODY
)


def _call_with_fallback(monkeypatch, store, root, *script):
    """One Web model call as the gateway composes it (``_auto_budget_chat``).

    ``ChatModel`` makes the call's state and hands it to every ``llm.chat``
    under the G-53 fallback; each reply the turn's Action Ledger would record,
    the declined one included, goes through the session meter as it does
    there. Returns the requests written, the reply, and what each chat's
    outcome said about sends abandoned unanswered.
    """
    from openai4s import llm
    from openai4s.agent.runtime import ChatModel
    from openai4s.server.model_fallback import TurnFallback

    def meter(reply):
        record_session_llm_usage(
            store,
            root,
            RuntimeActionLedger._canonical_usage(reply.get("usage")),
            purpose="agent",
            model="stand-in-model",
            turn_id="turn-1",
        )

    target = dataclasses.replace(_cfg(), model="fallback-model")
    fallback = TurnFallback(
        resolve=lambda: ({"id": "fallback", "name": "Fallback"}, target),
        announce=lambda line, detail: None,
        meter_discarded=meter,
        cancelled=lambda: False,
    )
    outcomes: list[tuple[str, int]] = []

    def chat_fn(messages, cfg, **kwargs):
        def invoke(call_cfg):
            try:
                reply = llm.chat(messages, call_cfg, **kwargs)
            except Exception as error:
                outcomes.append(("failed", unanswered_sends(error.usage)))
                raise
            outcomes.append((call_cfg.model, unanswered_sends(reply["usage"])))
            return reply

        return fallback.call(cfg, invoke)

    with peers(monkeypatch, *script) as scripted:
        reply = ChatModel(_cfg(), chat_fn).complete(
            [{"role": "user", "content": "hi"}], lambda _text: None
        )
    meter(reply)
    return scripted.used, reply, outcomes


def test_a_send_abandoned_before_a_declined_reply_is_metered_once(
    monkeypatch, tmp_path
):
    """The replay answers empty and the fallback model takes the turn over.

    The declined reply is metered with the send it abandoned. The fallback's
    reply comes from a second chat under the same call state, and used to
    report that send again: one abandoned send became two unknown calls.
    """
    store = get_store(tmp_path / "openai4s.db")
    root, user = _owned_session(store)
    sends, reply, outcomes = _call_with_fallback(
        monkeypatch, store, root, b"", _DECLINED, _ANSWER
    )
    assert sends == 3
    assert reply["content"] == "All done."
    assert _call_rows(store, root) == [("agent", None)]
    kinds = [kind for kind, _amount in _ledger(store, user["id"])]
    assert kinds.count("llm_input_tokens_unknown") == 1
    assert kinds.count("llm_output_tokens_unknown") == 1
    assert outcomes == [("stand-in-model", 1), ("fallback-model", 0)]


def test_a_send_abandoned_before_a_failure_the_fallback_replaces_is_metered_once(
    monkeypatch, tmp_path
):
    """The replay gets no byte either and the fallback model takes over.

    Nothing meters a failure the fallback replaces, so the send that failure
    abandoned goes on to the fallback's reply: recorded once, not never.
    """
    store = get_store(tmp_path / "openai4s.db")
    root, user = _owned_session(store)
    sends, reply, outcomes = _call_with_fallback(
        monkeypatch, store, root, b"", b"", _ANSWER
    )
    assert sends == 3
    assert reply["content"] == "All done."
    assert _call_rows(store, root) == [("agent", None)]
    kinds = [kind for kind, _amount in _ledger(store, user["id"])]
    assert kinds.count("llm_input_tokens_unknown") == 1
    assert kinds.count("llm_output_tokens_unknown") == 1
    assert outcomes == [("failed", 1), ("fallback-model", 1)]
