"""Local fresh continuations exercise the real engine, sink and workspace CAS."""

import json

import pytest

from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.rl import BoundaryCheckpoint, Episode, RolloutEnvironment


class Counter:
    def __init__(self):
        self.values = []

    def policy_tools(self, messages):
        return (
            {
                "name": "add",
                "description": str(len(self.values)),
                "input_schema": {"type": "object"},
            },
        )

    def execute(self, action, reply, state):
        self.values.append(reply.content)
        return ExecutionOutcome(
            history_messages=({"role": "user", "content": reply.content},)
        )

    def capture_state(self):
        return {"values": self.values}

    def restore_state(self, state):
        self.values = state["values"]

    def validate_state(self, state):
        return {"valid": self.capture_state() == state}


def environment(path, counter=Counter, **kwargs):
    return RolloutEnvironment(
        lambda reset: AgentEngine(None, counter()),
        workspace_root=path,
        state_provider=lambda engine: engine.executor,
        **kwargs,
    )


def start(env, **kwargs):
    return env.reset(
        Episode("parent", "task", "sid", 1, "policy", "v1"),
        [{"role": "user", "content": "start"}],
        initial_artifacts={"input": "v1"},
        max_turns=3,
        **kwargs,
    )


def test_boundary_freezes_next_prompt_and_running_prefix(tmp_path):
    env = environment(tmp_path)
    session = start(env)
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.step(ModelReply(content="first"))
    boundary = session.capture_boundary(name="first step")
    data = boundary.to_dict()
    assert data["messages"] == list(session.observe())
    assert data["tools"][0]["description"] == "1"
    assert data["mode"] == "explicit_state"
    assert boundary.prefix == session.recorder.snapshot()
    assert boundary.prefix.episode.metadata["reset"]["initial_artifacts"] == {
        "input": "v1"
    }
    data["environment"]["values"].clear()
    session.run(lambda obs: ModelReply(content="later"))
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    env.release(session)
    path = tmp_path / "checkpoint.json"
    boundary.save(path)
    loaded = BoundaryCheckpoint.load(path)
    assert loaded == boundary
    assert loaded.to_dict()["environment"] == {"values": ["first"]}
    assert len(loaded.prefix.decisions) == 1
    data["prefix"]["episode"]["status"] = "done"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="nonterminal"):
        BoundaryCheckpoint.load(path)


def test_cannot_capture_during_or_after_failed_execution(tmp_path):
    class Broken(Counter):
        def execute(self, action, reply, state):
            with pytest.raises(RuntimeError, match="in progress"):
                session.capture_boundary()
            if state.turn:
                raise ValueError("execution failed")
            return super().execute(action, reply, state)

    env = environment(tmp_path, Broken)
    session = start(env)
    session.step(ModelReply(content="ok"))
    with pytest.raises(ValueError, match="execution failed"):
        session.step(ModelReply(content="fail"))
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.finish("failed")
    env.release(session)


def test_completion_signal_and_tripped_circuit_are_not_decision_points(tmp_path):
    from openai4s.agent.runtime import CompletionSignal

    env = environment(tmp_path)
    session = start(env)
    session.step(ModelReply(content="ok"))
    data = session.capture_boundary().to_dict()
    data["circuit"]["trip_reason"] = "same_action"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="stable"):
        BoundaryCheckpoint.load(path)
    session.engine.completion = CompletionSignal(lambda: {"output": 1})
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.finish()
    env.release(session)
