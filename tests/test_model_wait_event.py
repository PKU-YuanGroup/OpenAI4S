"""G-59: a retried model request is a structured `model_wait` event too.

The live turn already carried a prose notice per retry, in the turn's
language, saying only the attempt number. The status row needs to say
"attempt k of n" and why, in the UI language, so each retry is also sent as
an event with fixed fields: never the error's text.
"""

from __future__ import annotations

from openai4s.llm.models import StreamTimeoutError, TransportError
from openai4s.llm.transport import CallState
from openai4s.server import agent_run


class _Probe:
    def __init__(self, call_state: CallState) -> None:
        self.call_state = call_state
        self.cancelled = False

    def __call__(self) -> bool:
        return self.cancelled


def _waits(sent: list[dict]) -> list[dict]:
    return [event for event in sent if event["type"] == "model_wait"]


def test_each_retry_is_a_model_wait_event_with_attempt_of_attempts_and_reason():
    sent: list[dict] = []
    probe = _Probe(CallState(max_attempts=3, max_retries=2))
    agent_run.announce_llm_retries(probe, sent.append, "frame-1", "en")

    probe.call_state.on_retry(
        TransportError("LLM connection error: private provider detail"), 2
    )
    probe.call_state.on_retry(TransportError("503", status=503), 3)
    probe.call_state.on_retry(TransportError("429", status=429), 3)
    probe.call_state.on_retry(StreamTimeoutError("idle"), 2)

    assert _waits(sent) == [
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "retrying",
            "attempt": 2,
            "attempts": 3,
            "reason": "connection",
        },
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "retrying",
            "attempt": 3,
            "attempts": 3,
            "reason": "busy",
            "status": 503,
        },
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "retrying",
            "attempt": 3,
            "attempts": 3,
            "reason": "rate_limited",
            "status": 429,
        },
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "retrying",
            "attempt": 2,
            "attempts": 3,
            "reason": "stream_timeout",
        },
    ]
    # Fixed words only: the provider's text never reaches the client.
    assert "private provider detail" not in repr(_waits(sent))
    # The prose notice is still sent, right after its event.
    assert [event["type"] for event in sent[:2]] == ["model_wait", "text_chunk"]


def test_the_policy_names_how_many_attempts_and_a_cancelled_call_says_nothing():
    sent: list[dict] = []
    probe = _Probe(CallState.from_config(type("Cfg", (), {"max_retries": 4})()))
    agent_run.announce_llm_retries(probe, sent.append, "frame-1", "zh")
    probe.call_state.on_retry(TransportError("x"), 2)
    assert _waits(sent)[0]["attempts"] == 5

    probe.cancelled = True
    probe.call_state.on_retry(TransportError("x"), 3)
    assert len(_waits(sent)) == 1
