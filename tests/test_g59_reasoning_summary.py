"""G-59: what the model is thinking reaches the turn's status row.

A 4.3-minute first response showed only "Waiting for the model": the
provider adapters collected the streamed reasoning (OpenAI-compatible
``reasoning_content``, Anthropic thinking deltas, Responses reasoning
summaries) and never passed it out. The call's state now carries an optional
``on_reasoning`` listener; the Web turn installs one that sends
``model_wait {state: "thinking", summary}`` -- the latest line, truncated, at
most one per second, live only. Non-streaming calls are unchanged.
"""

from __future__ import annotations

import pytest

from openai4s import llm
from openai4s.agent.runtime import ChatModel
from openai4s.config import LLMConfig
from openai4s.llm.transport import CallState
from openai4s.server import agent_run


class _Probe:
    """The ``should_cancel`` probe the Agent runtime hands a provider call."""

    def __init__(self, call_state: CallState) -> None:
        self.call_state = call_state
        self.cancelled = False

    def __call__(self) -> bool:
        return self.cancelled


def _listening() -> tuple[_Probe, list[str]]:
    heard: list[str] = []
    state = CallState()
    state.on_reasoning = heard.append
    return _Probe(state), heard


def _stream(monkeypatch, events):
    def post_sse(url, payload, headers, timeout, on_event):
        for event in events:
            on_event(event)

    monkeypatch.setattr(llm.transport, "post_sse", post_sse)


_OPENAI_THINKING = [
    {"choices": [{"delta": {"reasoning_content": "Compare the two "}}]},
    {"choices": [{"delta": {"reasoning_content": "fits first."}}]},
    {"choices": [{"delta": {"content": "Done."}}]},
    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
]


def test_openai_compatible_reasoning_content_reaches_the_listener(monkeypatch):
    _stream(monkeypatch, _OPENAI_THINKING)
    probe, heard = _listening()

    reply = llm.chat(
        [{"role": "user", "content": "fit"}],
        LLMConfig(provider="ark", api_key="k"),
        on_delta=lambda _text: None,
        should_cancel=probe,
    )

    assert heard == ["Compare the two ", "fits first."]
    assert reply["content"] == "Done."
    assert reply["reasoning"] == "Compare the two fits first."


def test_anthropic_thinking_deltas_reach_the_listener(monkeypatch):
    _stream(
        monkeypatch,
        [
            {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "Check the units."},
            },
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "ok"},
            },
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ],
    )
    probe, heard = _listening()

    reply = llm.chat(
        [{"role": "user", "content": "go"}],
        LLMConfig(provider="claude", api_key="k"),
        on_delta=lambda _text: None,
        should_cancel=probe,
    )

    assert "".join(heard) == "\nCheck the units."
    assert reply["content"] == "ok"
    # The thinking block is still replayed verbatim on the next turn.
    assert reply["wire_state"]["anthropic_content"][0]["thinking"] == (
        "Check the units."
    )


def test_responses_reasoning_summaries_reach_the_listener(monkeypatch):
    _stream(
        monkeypatch,
        [
            {"type": "response.reasoning_summary_part.added"},
            {"type": "response.reasoning_summary_text.delta", "delta": "**Plan**"},
            {"type": "response.reasoning_summary_part.added"},
            {"type": "response.reasoning_summary_text.delta", "delta": "Read data"},
            {"type": "response.output_text.delta", "delta": "hi"},
            {"type": "response.completed", "response": {"usage": {}}},
        ],
    )
    probe, heard = _listening()

    reply = llm.chat(
        [{"role": "user", "content": "go"}],
        LLMConfig(provider="openai_responses", api_key="k"),
        on_delta=lambda _text: None,
        should_cancel=probe,
    )

    assert "".join(heard) == "\n**Plan**\nRead data"
    assert reply["content"] == "hi"


def test_a_blocking_call_and_a_broken_listener_change_nothing(monkeypatch):
    def post_json(url, payload, headers, timeout):
        return {
            "candidates": [
                {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {},
        }

    monkeypatch.setattr(llm.transport, "post_json", post_json)
    probe, heard = _listening()
    reply = llm.chat(
        [{"role": "user", "content": "go"}],
        LLMConfig(provider="gemini", api_key="k"),
        on_delta=lambda _text: None,
        should_cancel=probe,
    )
    assert reply["content"] == "ok" and heard == []

    _stream(monkeypatch, _OPENAI_THINKING)
    state = CallState()

    def broken(_text):
        raise RuntimeError("a status line failed")

    state.on_reasoning = broken
    reply = llm.chat(
        [{"role": "user", "content": "fit"}],
        LLMConfig(provider="ark", api_key="k"),
        on_delta=lambda _text: None,
        should_cancel=_Probe(state),
    )
    assert reply["content"] == "Done."


# --- the Web turn's model_wait "thinking" events ------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_summaries_are_the_latest_line_rate_limited_and_truncated():
    sent: list[dict] = []
    clock = _Clock()
    summary = agent_run.ReasoningSummary(sent.append, "frame-1", clock=clock)

    summary("**Reading the data**\nThe user")
    # The line being written is too short to say anything: the last whole one.
    assert [event["summary"] for event in sent] == ["Reading the data"]
    clock.now += 1.0
    summary(" wants a four-parameter ")
    assert sent[-1]["summary"] == "The user wants a four-parameter"
    clock.now += 0.4
    summary("logistic fit of the dose response.")
    # Within a second of the last line: held back.
    assert len(sent) == 2
    clock.now += 1.0
    summary(" ")
    assert sent[-1] == {
        "type": "model_wait",
        "frame_id": "frame-1",
        "state": "thinking",
        "summary": "The user wants a four-parameter logistic fit of the dose response.",
    }
    clock.now += 1.0
    summary(" word" * 80)
    long_line = sent[-1]["summary"]
    assert len(long_line) <= agent_run.REASONING_SUMMARY_CHARS
    assert long_line.startswith("…") and long_line.endswith("word")
    # Nothing new to say: nothing sent.
    count = len(sent)
    clock.now += 5
    summary("")
    assert len(sent) == count


def test_a_cancelled_call_stays_silent():
    sent: list[dict] = []
    probe = _Probe(CallState())
    agent_run.announce_llm_retries(probe, sent.append, "frame-1", "en")
    probe.cancelled = True

    probe.call_state.on_reasoning("Thinking about it at some length now.")

    assert sent == []


def test_a_web_model_call_streams_thinking_as_model_wait_events_only(monkeypatch):
    _stream(monkeypatch, _OPENAI_THINKING)
    sent: list[dict] = []

    def chat(messages, cfg, **kwargs):
        agent_run.announce_llm_retries(
            kwargs.get("should_cancel"), sent.append, "frame-1", "en"
        )
        return llm.chat(messages, cfg, **kwargs)

    deltas: list[str] = []
    reply = ChatModel(
        LLMConfig(provider="ark", api_key="k"), chat, stream=True
    ).complete([{"role": "user", "content": "fit"}], deltas.append)

    assert reply["content"] == "Done."
    assert deltas == ["Done."]
    assert sent == [
        {
            "type": "model_wait",
            "frame_id": "frame-1",
            "state": "thinking",
            "summary": "Compare the two",
        }
    ]
    # Never prose: the transcript only ever hears the model's reply text.
    assert all(event["type"] == "model_wait" for event in sent)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", ""),
        ("# Heading\n", "Heading"),
        ("first line\nsecond", "first line"),
        ("first line\nsecond line that says enough", "second line that says enough"),
        ("`code` and **bold**", "code and bold"),
    ],
)
def test_latest_reasoning_line(text, expected):
    assert agent_run.latest_reasoning_line(text) == expected
