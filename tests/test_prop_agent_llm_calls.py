"""Properties of one logical model call: what it reports, sends and adopts.

A call can be retried inside the transport, replaced by a fallback under the
same call state, sent to a model that cannot see the images in its history,
and decided by probe evidence that arrives out of order. Each of those has
billed a send twice, billed a send that never left, refused every later turn,
or let a delayed probe decide a request.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A send abandoned unanswered is metered by two outcomes, or a failure that never left the process is billable | `test_every_unanswered_send_is_reported_once_and_an_unsent_failure_is_not_billable` | a86e0927e, a5af1353a |
| A history holding images fails every turn on a text-only model, or sends it image bytes | `test_a_text_only_model_gets_any_image_history_as_text` | 8bc8cb07b, a1051675f |
| Probe evidence depends on the order receipts arrive in | `test_the_adopted_receipt_is_the_latest_observation_in_any_arrival_order` | 5477a041b |
| Carrying a session's effort re-resolves its key, endpoint or model from the environment | `test_carrying_the_effort_changes_nothing_but_the_effort` | 1c424a082 |
| A keyless call to a local server is refused, or sent with an empty credential | `test_a_keyless_call_is_refused_only_off_the_local_network` | c4e10da7c |
| Stop-and-resend stacks billed calls past the session's own accounting | `test_a_session_keeps_at_most_its_share_of_cancelled_calls_billing` | 5c5b1c6f9 |
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.runtime import _DetachedCallBudget, _sendable_messages
from openai4s.config import LLMConfig
from openai4s.llm import capabilities as caps
from openai4s.llm import client
from openai4s.llm.images import IMAGE_PARTS_KEY, IMAGES_KEY, NOT_SHOWN_NOTE
from openai4s.llm.models import MissingCredentialError
from openai4s.llm.reasoning import normalize_effort
from openai4s.llm.transport import CallState
from openai4s.llm.usage import unanswered_sends
from openai4s.server import model_options

pytestmark = pytest.mark.stubbed_backend

_REPLY = {
    "choices": [
        {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
}


def _no_stream(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("a blocking call must not stream")


# --- unanswered sends and unsent failures ------------------------------------


class _Failure(Exception):
    pass


#: How one call of a fallback chain ends.
#: reply: a reply came back. sent: the request was written, then the call
#: failed. unsent: the call failed before any request was written (the total
#: deadline found spent). evidence: an injected transport that never latches
#: ``sent`` failed with counters that came back.
_ENDS = ["reply", "sent", "unsent", "evidence"]
_STEP = st.tuples(st.integers(0, 2), st.sampled_from(_ENDS))


@given(chain=st.lists(_STEP, min_size=1, max_size=4))
@example(chain=[(1, "reply"), (0, "reply")]).via("a86e0927e")
@example(chain=[(1, "sent"), (0, "reply"), (1, "sent")]).via("a86e0927e")
@example(chain=[(0, "unsent")]).via("a5af1353a")
@example(chain=[(0, "evidence")]).via("a5af1353a")
def test_every_unanswered_send_is_reported_once_and_an_unsent_failure_is_not_billable(
    chain,
):
    """Across the calls of one fallback chain sharing a call state, where every
    reply is metered and a failure only when it is the chain's outcome, each
    send that was abandoned unanswered and asked again is reported exactly
    once; and a failure is marked not started exactly when no request left the
    process and no usage came back.

    Generalises: a86e0927e, a5af1353a
    """

    cfg = LLMConfig(
        provider="chatgpt",
        model="gpt-5",
        api_key="test-key",
        base_url="https://provider.invalid/v1",
    )
    state = CallState()
    settled = [0]

    def write(call_state: CallState) -> None:
        if call_state.unanswered_pending:
            settled[0] += 1
        call_state.mark_sent()

    def stub(abandons: int, end: str):
        def post_json(url, payload, headers, timeout, *, call_state=None):
            for _ in range(abandons):
                call_state.attempts += 1
                write(call_state)
                call_state.unanswered_pending = True
            if end == "unsent":
                raise _Failure("the total deadline was spent before a send")
            call_state.attempts += 1
            if end == "evidence":
                error = _Failure("failed after counters came back")
                error.usage = {"prompt_tokens": 2, "completion_tokens": 1}
                raise error
            write(call_state)
            if end == "sent":
                raise _Failure("the connection reset after the request was written")
            return copy.deepcopy(_REPLY)

        return post_json

    reported = 0
    for index, (abandons, end) in enumerate(chain):
        sent_before = state.sent
        try:
            reply = client.chat(
                [{"role": "user", "content": "hi"}],
                cfg,
                post_json=stub(abandons, end),
                post_sse=_no_stream,
                call_state=state,
            )
        except _Failure as error:
            assert end != "reply"
            left = sent_before or abandons > 0 or end == "sent"
            came_back = end == "evidence"
            assert error.llm_not_started == (not left and not came_back)
            if index == len(chain) - 1:
                reported += unanswered_sends(error.usage)
        else:
            assert end == "reply"
            reported += unanswered_sends(reply["usage"])
    assert reported == settled[0]


# --- a history with images on a text-only model ------------------------------

_TEXT_ONLY = [("stepfun", "step-3.5-flash"), ("openai_responses", "gpt-5")]
_SEGMENTS = ["user", "user-image", "assistant", "tool", "tool-parts", "tool-refs"]


def _history(segments: list[str], images_per_message: int) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = []
    picture = 0

    def image() -> dict[str, Any]:
        nonlocal picture
        picture += 1
        return {"type": "image", "mime": "image/png", "data": f"IMGDATA{picture}"}

    for turn, kind in enumerate(segments):
        if kind == "user":
            history.append({"role": "user", "content": f"q{turn}"})
        elif kind == "user-image":
            parts = [{"type": "text", "text": f"look {turn}"}]
            parts += [image() for _ in range(images_per_message)]
            history.append({"role": "user", "content": parts})
        elif kind == "assistant":
            history.append({"role": "assistant", "content": f"a{turn}"})
        else:
            call_id = f"call_{turn}"
            history.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": "run_cell", "arguments": "{}"},
                        }
                    ],
                }
            )
            result: dict[str, Any] = {
                "role": "tool",
                "tool_call_id": call_id,
                "content": f"out {turn}",
            }
            if kind == "tool-parts":
                result[IMAGE_PARTS_KEY] = [{"type": "text", "text": "fig"}] + [
                    image() for _ in range(images_per_message)
                ]
            elif kind == "tool-refs":
                result[IMAGES_KEY] = [
                    {
                        "type": "image_ref",
                        "path": f"/nonexistent/figure-{turn}.png",
                        "sha256": "0" * 64,
                        "mime": "image/png",
                    }
                ]
            history.append(result)
    history.append({"role": "user", "content": "next"})
    return history


def _holds_image(message: dict[str, Any]) -> bool:
    content = message.get("content")
    return (
        IMAGE_PARTS_KEY in message
        or IMAGES_KEY in message
        or (
            isinstance(content, list)
            and any(part.get("type") == "image" for part in content)
        )
    )


@given(
    segments=st.lists(st.sampled_from(_SEGMENTS), max_size=5),
    images_per_message=st.integers(1, 2),
    target=st.sampled_from(_TEXT_ONLY),
)
@example(
    segments=["user-image", "assistant"], images_per_message=1, target=_TEXT_ONLY[0]
).via("8bc8cb07b")
@example(segments=["tool-parts"], images_per_message=2, target=_TEXT_ONLY[1]).via(
    "a1051675f"
)
@example(
    segments=["tool-refs", "user"], images_per_message=1, target=_TEXT_ONLY[0]
).via("a1051675f")
def test_a_text_only_model_gets_any_image_history_as_text(
    segments, images_per_message, target
):
    """A history holding images, inline or viewed by a Cell, reaches a
    text-only model as a request with no image in it and a not-shown note
    where each image was, the call succeeds, and the history keeps every image
    for a model that can see it.

    Generalises: 8bc8cb07b, a1051675f
    """

    provider, model = target
    cfg = LLMConfig(provider=provider, model=model, api_key="test-key")
    history = _history(segments, images_per_message)
    before = copy.deepcopy(history)
    sent: list[Any] = []

    def post_json(url, payload, headers, timeout):
        sent.append(payload)
        return copy.deepcopy(_REPLY)

    def post_sse(url, payload, headers, timeout, on_event):
        sent.append(payload)
        item = {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "ok"}],
        }
        on_event({"type": "response.output_item.done", "output_index": 0, "item": item})
        on_event(
            {
                "type": "response.completed",
                "response": {"status": "completed", "output": [item]},
            }
        )

    reply = client.chat(
        _sendable_messages(history, cfg), cfg, post_json=post_json, post_sse=post_sse
    )

    assert reply["content"] == "ok"
    assert history == before
    wire = json.dumps(sent)
    assert "IMGDATA" not in wire
    assert "/nonexistent/" not in wire
    holders = sum(_holds_image(message) for message in history)
    assert wire.count(NOT_SHOWN_NOTE) >= holders


# --- receipts arriving in any order ------------------------------------------

_ENDPOINTS = ["https://a.example/v1", "https://b.example/v1"]
_MODELS = ["M1", " m1 ", "m2", ""]
_WIRE_NAMES = ["openai", "OPENAI", "anthropic"]
_OBSERVED = [None, 0, 5, 10, "10", "x"]
_FIELD = st.sampled_from([caps.EVIDENCE_TRUE, caps.EVIDENCE_FALSE, "unknown", None])


@st.composite
def _receipts(draw: Any) -> list[dict[str, Any]]:
    ids = draw(
        st.lists(st.sampled_from([f"r{n}" for n in range(8)]), max_size=6, unique=True)
    )
    return [
        {
            "receipt_id": receipt_id,
            "receipt_sha256": f"sha-{receipt_id}",
            "endpoint": draw(st.sampled_from(_ENDPOINTS)),
            "model": draw(st.sampled_from(_MODELS)),
            "wire": draw(st.sampled_from(_WIRE_NAMES)),
            "observed_at": draw(st.sampled_from(_OBSERVED)),
            "native_tool_call": draw(_FIELD),
            "streaming": draw(_FIELD),
        }
        for receipt_id in ids
    ]


def _rank(receipt: dict[str, Any]) -> tuple[int, str]:
    try:
        observed = int(receipt["observed_at"])
    except (TypeError, ValueError):
        observed = -1
    return observed, receipt["receipt_id"]


def _positive(receipt: dict[str, Any]) -> bool:
    return caps.EVIDENCE_TRUE in (receipt["native_tool_call"], receipt["streaming"])


def _adopted_after(receipts: list[dict[str, Any]]) -> dict[Any, str]:
    with (
        patch.dict(caps._RECEIPT_OVERLAYS, clear=True),
        patch.dict(caps._RECEIPT_EVIDENCE_LATEST, clear=True),
    ):
        for receipt in receipts:
            caps.replace_receipt_overlay(receipt)
        return {
            key: str(value.get("receipt_id"))
            for key, value in caps._RECEIPT_OVERLAYS.items()
        }


_TIE = {
    "endpoint": _ENDPOINTS[0],
    "model": "m1",
    "wire": "openai",
    "observed_at": 5,
    "streaming": None,
}


@given(receipts=_receipts(), order=st.randoms(use_true_random=False))
@example(
    receipts=[
        {**_TIE, "receipt_id": "r2", "receipt_sha256": "b", "native_tool_call": "true"},
        {
            **_TIE,
            "receipt_id": "r1",
            "receipt_sha256": "a",
            "native_tool_call": "false",
        },
    ],
    order=None,
).via("5477a041b")
def test_the_adopted_receipt_is_the_latest_observation_in_any_arrival_order(
    receipts, order
):
    """Whatever order a key's receipts arrive in, the evidence that decides
    its next request is its receipt with the largest observed_at (ties broken
    by the larger receipt id): adopted when that receipt is positive, nothing
    when it is not, the same as a restart that replays them in rank order.

    Generalises: 5477a041b
    """

    arrived = list(receipts)
    if order is not None:
        order.shuffle(arrived)
    adopted = _adopted_after(arrived)
    restarted = _adopted_after(sorted(receipts, key=_rank))

    latest: dict[Any, dict[str, Any]] = {}
    for receipt in receipts:
        key = caps.receipt_evidence_key(receipt)
        if key is None:
            continue
        if key not in latest or _rank(receipt) > _rank(latest[key]):
            latest[key] = receipt
    expected = {
        key: receipt["receipt_id"]
        for key, receipt in latest.items()
        if _positive(receipt)
    }
    assert adopted == expected
    assert restarted == expected


# --- a session's effort carried onto its model config ------------------------

_ENV_VALUES = {
    "OPENAI4S_LLM_API_KEY": "sk-environment-generic",
    "OPENAI4S_CHATGPT_API_KEY": "sk-environment-chatgpt",
    "OPENAI4S_LLM_BASE_URL": "https://environment.invalid/v1",
    "OPENAI4S_CHATGPT_BASE_URL": "https://chatgpt-environment.invalid/v1",
    "OPENAI4S_LLM_MODEL": "environment-model",
}
_EFFORT_VALUES = [None, "", "low", " HIGH ", "medium", "extreme"]


class _EffortStore:
    def __init__(self, session: Any, default: Any) -> None:
        self._session = session
        self._default = default

    def get_frame(self, frame_id: str) -> dict[str, Any]:
        return {"id": frame_id, "effort": self._session}

    def get_setting(self, key: str) -> Any:
        assert key == model_options.DEFAULT_EFFORT_KEY
        return self._default


@given(
    provider=st.sampled_from(["chatgpt", "ollama", "claude"]),
    api_key=st.sampled_from(["", "sk-session-own"]),
    base_url=st.sampled_from(["", "http://192.168.1.50:8000/v1"]),
    model=st.sampled_from(["", "local-model"]),
    env=st.sets(st.sampled_from(sorted(_ENV_VALUES))),
    session=st.sampled_from(_EFFORT_VALUES),
    default=st.sampled_from(_EFFORT_VALUES),
    frame=st.sampled_from([None, "frame-1"]),
)
@example(
    provider="ollama",
    api_key="",
    base_url="",
    model="local-model",
    env={"OPENAI4S_LLM_API_KEY", "OPENAI4S_LLM_BASE_URL"},
    session=None,
    default="high",
    frame=None,
).via("1c424a082")
def test_carrying_the_effort_changes_nothing_but_the_effort(
    provider, api_key, base_url, model, env, session, default, frame
):
    """The turn's config carrying the session's (or instance's) reasoning
    effort differs from the session's config in that field alone, whatever
    the environment holds: an empty key, endpoint or model stays empty, and
    the session's own config is left as it was.

    Generalises: 1c424a082
    """

    with patch.dict(os.environ, {name: _ENV_VALUES[name] for name in env}):
        for name in set(_ENV_VALUES) - env:
            os.environ.pop(name, None)
        session_cfg = LLMConfig(provider=provider, api_key="k", base_url="u", model="m")
        # As a pinned or keyed session config is: fields set after
        # construction, so a keyless local endpoint stays keyless.
        session_cfg.api_key = api_key
        session_cfg.base_url = base_url
        session_cfg.model = model
        before = dataclasses.asdict(session_cfg)
        carried = model_options.with_effort(
            session_cfg, _EffortStore(session, default), frame
        )

    chosen = (normalize_effort(session) if frame else "") or normalize_effort(default)
    assert dataclasses.asdict(session_cfg) == before
    expected = dict(before)
    if chosen:
        expected["reasoning_effort"] = chosen
    assert dataclasses.asdict(carried) == expected


# --- keyless local inference -------------------------------------------------

#: Endpoints labelled by hand, not by the predicate under test. Local is
#: loopback, private, link-local, ``localhost``, ``*.local`` and Docker's host
#: alias; a public name that merely starts with one of those is not.
_LOCAL_ENDPOINTS = [
    "http://127.0.0.1:8000/v1",
    "http://localhost:11434/v1",
    "HTTP://LOCALHOST:8000/v1",
    "http://[::1]:8080/v1",
    "http://10.0.0.5:8000/v1",
    "http://192.168.1.50:8000/v1",
    "http://[fd00::5]:8000/v1",
    "http://169.254.10.10/v1",
    "http://gpu-box.local:8000/v1",
    "http://host.docker.internal:1234/v1",
]
_REMOTE_ENDPOINTS = [
    "",
    "https://api.example.com/v1",
    "http://8.8.8.8:8000/v1",
    "https://localhost.example.com/v1",
    "http://127.0.0.1.nip.io/v1",
    "https://gpu.local.example.com/v1",
]
_CREDENTIAL_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}


class _Written(Exception):
    pass


def _is_model_setting(name: str) -> bool:
    return name.startswith("OPENAI4S_") and any(
        part in name for part in ("KEY", "BASE_URL", "MODEL", "PROVIDER")
    )


@given(
    provider=st.sampled_from(
        ["ark", "stepfun", "chatgpt", "openai_responses", "claude", "gemini", "ollama"]
    ),
    endpoint=st.sampled_from(_LOCAL_ENDPOINTS + _REMOTE_ENDPOINTS),
    api_key=st.sampled_from(["", "sk-session-own"]),
)
@example(provider="chatgpt", endpoint="http://127.0.0.1:8000/v1", api_key="").via(
    "c4e10da7c"
)
@example(provider="openai_responses", endpoint="http://[::1]:8080/v1", api_key="").via(
    "c4e10da7c"
)
def test_a_keyless_call_is_refused_only_off_the_local_network(
    provider, endpoint, api_key
):
    """A call with no key is refused before anything is written exactly when
    its endpoint is not on the local network; a call that is written carries a
    credential only when the config has a key, and then that key alone; and a
    keyed call to a remote endpoint always carries it.

    Generalises: c4e10da7c
    """

    local = endpoint in _LOCAL_ENDPOINTS
    written: dict[str, Any] = {}

    def capture(url, payload, headers, *_args, **_kwargs):
        written["headers"] = dict(headers)
        raise _Written(url)

    with patch.dict(os.environ):
        for name in [n for n in os.environ if _is_model_setting(n)]:
            del os.environ[name]
        cfg = LLMConfig(provider=provider)
        # As a configured session is: fields set after construction, so an
        # empty key stays empty rather than being filled from anywhere.
        cfg.api_key = api_key
        cfg.base_url = endpoint
        try:
            client.chat(
                [{"role": "user", "content": "hi"}],
                cfg,
                post_json=capture,
                post_sse=capture,
            )
        except MissingCredentialError:
            assert not api_key and not local, "refused a call it could make"
            assert not written
            return
        except _Written:
            pass

    assert api_key or local, "sent a keyless call off the local network"
    credentials = [
        str(value).strip()
        for name, value in written["headers"].items()
        if name.lower() in _CREDENTIAL_HEADERS and str(value).strip()
    ]
    assert all(value in (api_key, f"Bearer {api_key}") for value in credentials)
    if not api_key:
        assert credentials == []
    elif not local:
        assert credentials, "a keyed call to a remote endpoint carried no key"


# --- cancelled calls still billing -------------------------------------------

_SCOPES = [None, "root-a", "root-b"]
_BUDGET_OPS = st.one_of(
    st.tuples(st.just("call"), st.sampled_from(_SCOPES)),
    st.tuples(st.sampled_from(["detach", "settle"]), st.integers(0, 7)),
)


@given(
    limit=st.integers(1, 6),
    per_scope=st.integers(1, 4),
    ops=st.lists(_BUDGET_OPS, max_size=40),
)
@example(
    limit=6,
    per_scope=1,
    ops=[("call", "root-a"), ("detach", 0), ("call", "root-a")],
).via("5c5b1c6f9")
@example(
    limit=6,
    per_scope=1,
    ops=[("call", "root-a"), ("detach", 0), ("call", "root-b"), ("call", None)],
).via("5c5b1c6f9")
def test_a_session_keeps_at_most_its_share_of_cancelled_calls_billing(
    limit, per_scope, ops
):
    """A cancelled model call counts against the process and its session from
    the moment it is detached until it is settled, once however often either
    happens and never after it settled; and a new call is refused exactly when
    the process or its own session is at its limit, whatever another session
    holds.

    Generalises: 5c5b1c6f9
    """

    budget = _DetachedCallBudget(limit, per_scope_limit=per_scope)
    calls: list[list[Any]] = []  # [handle, scope, "live" | "counted" | "settled"]

    def counted(scope: Any = ...) -> int:
        return sum(
            1
            for _handle, own, state in calls
            if state == "counted" and (scope is ... or own == scope)
        )

    for op, arg in ops:
        if op == "call":
            refuse = counted() >= limit or (
                arg is not None and counted(arg) >= per_scope
            )
            try:
                budget.admit(arg)
            except RuntimeError:
                assert refuse, "refused a call its session and process had room for"
                continue
            assert not refuse, "admitted a call past a limit"
            calls.append([budget.track(arg), arg, "live"])
        elif calls:
            call = calls[arg % len(calls)]
            if op == "detach":
                call[0].detach()
                if call[2] == "live":
                    call[2] = "counted"
            else:
                call[0].settle()
                call[2] = "settled"
        assert budget.outstanding() == counted()
        for scope in _SCOPES[1:]:
            assert budget.outstanding(scope) == counted(scope)
