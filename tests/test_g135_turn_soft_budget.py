"""G-135: a long turn is asked, twice at most, whether it is already done.

One task ran to 2.3M tokens widening its search until a person pressed "Stop
and send now"; it delivered four minutes later from what it already had.
Nothing in the loop ever asked whether the request was met. Past a number of
model calls or input tokens in one turn the Engine now attaches one note, and
a second at twice the threshold. It never stops the turn.
"""

from __future__ import annotations

from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, RunState
from openai4s.agent.progress_circuit import (
    CONVERGENCE_CALLS_ENV,
    CONVERGENCE_INPUT_TOKENS_ENV,
    CONVERGENCE_NOTE_MARKER,
    DEFAULT_CONVERGENCE_CALLS,
    DEFAULT_CONVERGENCE_INPUT_TOKENS,
    ProgressCircuit,
    convergence_thresholds,
    reconstruct_progress_circuit,
)


def _cell_reply(index: int, input_tokens: int = 0) -> dict:
    content = f"```python\nx{index} = {index}\n```"
    return {
        "content": content,
        "reasoning": None,
        "usage": {"input_tokens": input_tokens} if input_tokens else {},
        "finish_reason": "stop",
        "raw": {},
        "tool_calls": [],
        "assistant_message": {"role": "assistant", "content": content},
    }


class _Model:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    def complete(self, messages, on_delta):
        self.calls.append([dict(message) for message in messages])
        return self.replies.pop(0)


class _Executor:
    """Each cell 'runs' and comes back as a user observation, as a real one."""

    def execute(self, action, reply, state):
        observation = f"[Observation]\nran {action.code.strip()}"
        return ExecutionOutcome(
            history_messages=({"role": "user", "content": observation},),
            observation=observation,
        )


def _run(replies, max_turns):
    model = _Model(replies)
    state = RunState([{"role": "user", "content": "survey the literature"}], max_turns)
    result = AgentEngine(model, _Executor(), max_turns=max_turns).run(state)
    notes = [
        message["content"]
        for message in result.messages
        if CONVERGENCE_NOTE_MARKER in str(message.get("content") or "")
    ]
    return result, notes


def test_defaults_and_configuration(monkeypatch):
    monkeypatch.delenv(CONVERGENCE_CALLS_ENV, raising=False)
    monkeypatch.delenv(CONVERGENCE_INPUT_TOKENS_ENV, raising=False)
    assert convergence_thresholds() == (
        DEFAULT_CONVERGENCE_CALLS,
        DEFAULT_CONVERGENCE_INPUT_TOKENS,
    )
    assert (DEFAULT_CONVERGENCE_CALLS, DEFAULT_CONVERGENCE_INPUT_TOKENS) == (
        60,
        1_200_000,
    )
    monkeypatch.setenv(CONVERGENCE_CALLS_ENV, "0")
    monkeypatch.setenv(CONVERGENCE_INPUT_TOKENS_ENV, "not-a-number")
    assert convergence_thresholds() == (None, DEFAULT_CONVERGENCE_INPUT_TOKENS)


def test_one_note_at_the_threshold_and_one_at_twice_it_and_no_stop(monkeypatch):
    monkeypatch.setenv(CONVERGENCE_CALLS_ENV, "3")
    monkeypatch.setenv(CONVERGENCE_INPUT_TOKENS_ENV, "0")

    result, notes = _run([_cell_reply(i) for i in range(9)], max_turns=9)

    assert result.stop_reason == "max_turns"  # never a stop of its own
    assert result.turns == 9
    assert len(notes) == 2
    assert "reminder 1 of 2: this turn has made 3 model calls" in notes[0]
    assert "reminder 2 of 2: this turn has made 6 model calls" in notes[1]
    assert "finish now" in notes[0]
    # The note rides on the observation the model reads next.
    assert notes[0].startswith("[Observation]\nran x2 = 2")


def test_input_tokens_alone_can_bring_the_note(monkeypatch):
    monkeypatch.setenv(CONVERGENCE_CALLS_ENV, "0")
    monkeypatch.setenv(CONVERGENCE_INPUT_TOKENS_ENV, "1000")

    _result, notes = _run(
        [_cell_reply(i, input_tokens=400) for i in range(4)], max_turns=4
    )

    assert len(notes) == 1
    assert "read about 1,200 input tokens" in notes[0]


def test_a_short_turn_gets_nothing(monkeypatch):
    monkeypatch.delenv(CONVERGENCE_CALLS_ENV, raising=False)
    monkeypatch.delenv(CONVERGENCE_INPUT_TOKENS_ENV, raising=False)
    _result, notes = _run([_cell_reply(i, 30_000) for i in range(5)], max_turns=5)
    assert notes == []


def test_a_rebuilt_circuit_does_not_send_a_note_twice(monkeypatch):
    monkeypatch.setenv(CONVERGENCE_CALLS_ENV, "2")
    monkeypatch.setenv(CONVERGENCE_INPUT_TOKENS_ENV, "0")
    groups = [
        {"kind": "user"},
        {"kind": "code", "usage": {"input_tokens": 10}, "events": []},
        {
            "kind": "code",
            "usage": {"prompt_tokens": 5},
            "events": [
                {
                    "type": "observation",
                    "result": {
                        "messages": [
                            {
                                "role": "user",
                                "content": "[Observation]\nok\n"
                                + CONVERGENCE_NOTE_MARKER
                                + ", reminder 1 of 2: ...",
                            }
                        ]
                    },
                }
            ],
        },
        # A user's own Notebook cell is not a model call of this turn.
        {"kind": "execution", "events": []},
    ]
    circuit = reconstruct_progress_circuit(groups)

    assert circuit.model_calls == 2
    assert circuit.input_tokens == 15
    assert circuit.convergence_notes == 1
    assert circuit.pending_convergence_level() == 0
    circuit.model_calls = 4
    assert circuit.pending_convergence_level() == 2
    assert ProgressCircuit().pending_convergence_level((None, None)) == 0
