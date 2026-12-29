"""Fixed-action damped oscillator: JSON state replaces manual simulator restart."""

import math
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s.agent.actions import NativeToolCall
from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.rl import BoundaryCheckpoint, Episode, RolloutEnvironment


class Oscillator:
    """x'' + 0.2 x' + x = 0, (x, v) initially (1, 0), T=1."""

    stages = ("choose_integrator", "integrate", "review_solution", "submit_energy")

    def __init__(self):
        self.state = {"history": "", "remaining": 4}

    def capture_state(self):
        return self.state

    def restore_state(self, state):
        self.state = state

    def validate_state(self, state):
        return {
            "valid": self.state == state
            and state["remaining"] == 4 - len(state["history"])
        }

    def policy_tools(self, messages):
        return (
            {
                "name": self.stages[len(self.state["history"])],
                "description": str(self.state["history"]),
                "input_schema": {"type": "object"},
            },
        )

    @staticmethod
    def integrate(order, steps):
        # Runge-Kutta stability polynomial of the linear oscillator matrix.
        x, v = 1.0, 0.0
        for _ in range(steps):
            dx, dv = x, v
            for k in range(1, order + 1):
                dx, dv = dv / (steps * k), (-dx - 0.2 * dv) / (steps * k)
                x, v = x + dx, v + dv
        return [x, v]

    def execute(self, action, reply, state):
        (call,) = action.calls
        choice = call.arguments["choice"]
        s = self.state
        stage = len(s["history"])
        assert call.name == self.stages[stage]
        if stage == 0:
            s["order"] = 1 if choice == "A" else 2
        elif stage == 1:
            s["xv"] = self.integrate(s["order"], 40 if choice == "A" else 10)
        elif stage == 2 and choice == "B":
            s["xv"] = self.integrate(4, 10)
        elif stage == 3:
            x, v = s["xv"]
            # B is the pilot’s deliberately inaccurate envelope action, not gold.
            s["answer"] = (x * x + v * v) / 2 if choice == "A" else math.exp(-0.2) / 2
        s["history"] += choice
        s["remaining"] -= 1
        return ExecutionOutcome(
            history_messages=({"role": "user", "content": s["history"]},),
            observation=s,
            stop_reason="done" if not s["remaining"] else None,
        )


def environment(folder):
    return RolloutEnvironment(
        lambda reset: AgentEngine(None, Oscillator()),
        workspace_root=folder,
        state_provider=lambda e: e.executor,
    )


def act(session, choice):
    session.observe()
    (tool,) = session.current_tools
    call = NativeToolCall(
        tool["name"],
        None,
        tool["name"],
        0,
        '{"choice":"' + choice + '"}',
        {"choice": choice},
    )
    session.step(ModelReply(content=choice, tool_calls=(call,)))


def save_and_exit(folder, actions):
    session = environment(folder).reset(
        Episode("osc", "Estimate final energy", "s", 0),
        [{"role": "user", "content": "energy at T=1"}],
        max_turns=4,
        budget={"turns": 4},
    )
    for i, choice in enumerate(actions):
        act(session, choice)
        if i < 3:
            session.capture_boundary().save(folder / f"{i+1}.json")
    session.release()


@pytest.mark.parametrize("actions", ["AAAA", "BAAA"])
def test_oscillator_restart_and_independent_numerical_suffixes(tmp_path, actions):
    subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.test_rl_boundary_oscillator",
            str(tmp_path),
            actions,
        ],
        check=True,
    )
    env = environment(tmp_path)
    w = math.sqrt(0.99)
    x = math.exp(-0.1) * (math.cos(w) + 0.1 * math.sin(w) / w)
    v = -math.exp(-0.1) * math.sin(w) / w
    gold = (x * x + v * v) / 2
    for i in (1, 2, 3):
        boundary = BoundaryCheckpoint.load(tmp_path / f"{i}.json")
        for j, choices in enumerate(("AAAA", "AABA", "AAAB", "ABBA")):
            branch = env.fork_from_boundary(boundary, seed=101 + j)
            assert branch.state.max_turns == 4 - i
            assert branch.observe()[-1]["content"] == actions[:i]
            assert branch.state_provider.state["remaining"] == 4 - i
            for choice in choices[i:]:
                act(branch, choice)
            result = branch.state_provider.state
            assert result["history"] == actions[:i] + choices[i:]
            assert result["remaining"] == 0
            history = result["history"]
            accurate = history[3] == "A" and (history[0] == "B" or history[2] == "B")
            assert (abs(result["answer"] / gold - 1) < 1e-3) == accurate
            suffix = branch.release()
            assert len(suffix.decisions) == 4 - i
            exported = boundary.export_suffix(suffix)
            assert (
                len(boundary.materialize(boundary.load_suffix(exported)).decisions) == 4
            )


if __name__ == "__main__":
    save_and_exit(Path(sys.argv[1]), sys.argv[2])
