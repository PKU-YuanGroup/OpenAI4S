"""H-1: a dead kernel worker is one failed Cell, not a failed turn.

A Cell that ran ``os.kill(os.getpid(), signal.SIGKILL)`` used to end the
whole turn as "internal error": the Cell service recorded the failed Cell and
re-raised, and the turn handler marked the session failed, so the cells the
model meant to run next never ran. The death is now handed back to the model
as that Cell's failed observation, saying the kernel was restarted and earlier
variables and imports are gone, and the turn goes on to its next Cell. Only a
run of consecutive deaths ends the turn.
"""

from __future__ import annotations

import json
import signal
import sys
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="SIGKILL is a POSIX signal"
)


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id, event):
        event.setdefault("root_frame_id", root_frame_id)
        self.events.append(event)

    def has_subscriber(self, root_frame_id):
        return False


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


KILL_CELL = "```python\nimport os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n```"


def _finalize_reply() -> dict:
    arguments = {
        "summary": "The kernel died once and the next cell ran in a fresh one.",
        "findings": ["The cell after the death printed its marker."],
        "completion_bullets": ["Ran the cell after the kernel death"],
    }
    call = {
        "id": "final-h1",
        "wire_id": "final-h1",
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {},
    }
    return {
        "content": "",
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
        "usage": {},
    }


def _runner(tmp_path, monkeypatch, replies, *, max_turns=6):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=max_turns,
        ),
        _Hub(),
    )
    seen: list[list[dict]] = []
    script = list(replies)

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        reply = script.pop(0) if script else {"content": "Done.", "usage": {}}
        if isinstance(reply, str):
            return {"content": reply, "usage": {}}
        return reply

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    return runner, frame_id, seen


def _observations(seen: list[list[dict]]) -> list[str]:
    """The observation each model call received last (the latest user row)."""
    out = []
    for messages in seen[1:]:
        users = [m for m in messages if m.get("role") == "user"]
        out.append(str(users[-1].get("content") or "") if users else "")
    return out


def _agent_cells(runner, frame_id):
    return [
        cell
        for cell in runner.store.list_cells(frame_id)
        if cell.get("origin") == "agent"
    ]


@pytest.mark.stubbed_backend
def test_a_killed_kernel_is_a_failed_cell_and_the_turn_runs_the_next_cell(
    tmp_path, monkeypatch
):
    runner, frame_id, seen = _runner(
        tmp_path,
        monkeypatch,
        [
            "```python\nmarker = 41\nprint('before', marker)\n```",
            KILL_CELL,
            "```python\nprint('after-death', 'marker' in globals())\n```",
            _finalize_reply(),
        ],
    )
    try:
        result = runner.run_message(frame_id, "default", "run the self-test")
        cells = _agent_cells(runner, frame_id)
        observations = _observations(seen)
    finally:
        runner.close()

    # The turn was not failed by the death, and the cell after it ran.
    assert result["status"] == "completed", result
    assert len(seen) == 4
    assert any("after-death False" in (cell.get("stdout") or "") for cell in cells)
    # The death cell's own observation tells the model what happened.
    death = observations[1]
    assert "kernel" in death.lower()
    assert "restarted" in death.lower()
    assert "variables and imports" in death
    assert str(-signal.SIGKILL) in death or "SIGKILL" in death


@pytest.mark.stubbed_backend
def test_a_cell_that_finishes_between_deaths_resets_the_count(tmp_path, monkeypatch):
    """Two deaths, a Cell that finishes, two more deaths: never three in a row.

    R1-RUN-11: the limit test below stays green when the reset after a
    finished Cell is deleted; this one fails then (the fourth Cell's death
    is counted as the third and ends the turn).
    """
    alive = "```python\nprint('alive')\n```"
    runner, frame_id, seen = _runner(
        tmp_path,
        monkeypatch,
        [KILL_CELL, KILL_CELL, alive, KILL_CELL, KILL_CELL, _finalize_reply()],
        max_turns=8,
    )
    try:
        result = runner.run_message(frame_id, "default", "keep going")
        cells = _agent_cells(runner, frame_id)
    finally:
        runner.close()

    assert result["status"] == "completed", result
    assert len(cells) == 5
    assert len(seen) == 6
    assert any("alive" in (cell.get("stdout") or "") for cell in cells)


@pytest.mark.stubbed_backend
def test_three_consecutive_kernel_deaths_end_the_turn(tmp_path, monkeypatch):
    runner, frame_id, seen = _runner(
        tmp_path, monkeypatch, [KILL_CELL, KILL_CELL, KILL_CELL, "never reached"]
    )
    try:
        result = runner.run_message(frame_id, "default", "keep crashing")
        cells = _agent_cells(runner, frame_id)
    finally:
        runner.close()

    assert result["status"] == "failed"
    # Three deaths were each recorded as a Cell; the model was asked three
    # times and never a fourth.
    assert len(cells) == 3
    assert len(seen) == 3
