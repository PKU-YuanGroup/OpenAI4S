"""H-77: a delegation can attach files by hash, and the parent can see that
every child ran the same bytes.

Three children told to run the same simulation script each got a text brief;
nothing showed they ran the same code. ``inputs`` now names working-directory
files: the runner hashes them once before any child starts, the brief lists
them with the rule (use as given, report departures in ``deviations``), and
each child's envelope carries the files re-hashed after it ran plus what it
declared; a fan-out's envelopes carry the cross-child comparison.

Real DelegationRunner and local kernels; only the LLM is scripted.
"""

from __future__ import annotations

import hashlib
import threading

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationError, DelegationRunner
from openai4s.agent.delegation_inputs import compare_inputs, declared_deviations
from openai4s.config import get_config
from openai4s.host_dispatch import _delegate_step_projection
from openai4s.store import get_store

SCRIPT = "import sys\nprint('simulated', sum(range(10)))\n"


def _first_user_text(messages) -> str:
    for message in messages:
        if message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else str(content)
    return ""


class _Scripted:
    """Per-child replies chosen from the brief; records every brief seen."""

    def __init__(self, reply_for):
        self.reply_for = reply_for
        self.briefs: list[str] = []
        self._lock = threading.Lock()
        self._turns: dict[str, int] = {}

    def __call__(self, messages, cfg, **kw):
        brief = _first_user_text(messages)
        with self._lock:
            if brief not in self._turns:
                self.briefs.append(brief)
            turn = self._turns.get(brief, 0)
            self._turns[brief] = turn + 1
        return {
            "content": self.reply_for(brief, turn),
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }


def _runner(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "sim.py").write_text(SCRIPT)
    cfg = get_config()
    store = get_store(cfg.db_path)
    parent = store.new_frame(kind="turn", status="ready")
    return (
        DelegationRunner(cfg, parent_frame_id=parent, store=store, workspace=workspace),
        workspace,
    )


def _how_it_ended(result: dict) -> str:
    """A child envelope's own account of its end, for an assertion message.

    PR #317's CI saw a child with no submitted output once (``deviations``
    None), and the log could not say whether its run raised or stopped. A
    string, because pytest prints one whole and cuts a dict at 240 characters.
    """
    keys = (
        "child_id",
        "stop_reason",
        "task_status",
        "error",
        "turns",
        "max_turns",
        "final_message",
    )
    return str({key: result.get(key) for key in keys})


def _honest(brief: str, turn: int) -> str:
    if turn == 0:
        return "```python\nimport runpy\nrunpy.run_path('sim.py')\n```"
    return (
        "```python\nhost.submit_output({'answer': 45, 'deviations': []}, "
        "['Ran sim.py as given'])\n```"
    )


def test_three_children_given_one_script_are_shown_to_run_the_same_bytes(
    monkeypatch, tmp_path
):
    scripted = _Scripted(_honest)
    monkeypatch.setattr(loop_mod, "chat", scripted)
    runner, _workspace = _runner(tmp_path)
    try:
        results = runner(
            {
                "request": [
                    {"title": "seed 1", "request": "Run sim.py with seed 1."},
                    {"title": "seed 2", "request": "Run sim.py with seed 2."},
                    {"title": "seed 3", "request": "Run sim.py with seed 3."},
                ],
                "inputs": ["sim.py"],
            }
        )
    finally:
        runner.close()

    expected = hashlib.sha256(SCRIPT.encode()).hexdigest()
    # Every brief names the file by its recorded hash and the rule.
    assert len(scripted.briefs) == 3
    for brief in scripted.briefs:
        assert f"sim.py (sha256 {expected}" in brief
        assert "deviations" in brief
    for result in results:
        assert result["inputs"] == [
            {
                "path": "sim.py",
                "sha256": expected,
                "bytes": len(SCRIPT.encode()),
                "sha256_after": expected,
                "unchanged": True,
            }
        ]
        assert result["deviations"] == [], _how_it_ended(result)
        check = result["inputs_check"]
        assert check["same_bytes"] is True
        assert check["children"] == 3
        assert check["files"] == [
            {
                "path": "sim.py",
                "sha256": expected,
                "children": 3,
                "unchanged": 3,
                "same": True,
            }
        ]
    # The step card's fan-out projection keeps the verdict for every child.
    view, _summary, _status = _delegate_step_projection(results, True)
    assert all(child["inputs_check"]["same_bytes"] for child in view["children"])


def test_a_child_that_edits_the_script_is_caught(monkeypatch, tmp_path):
    def editing(brief: str, turn: int) -> str:
        if turn == 0:
            return "```python\nopen('sim.py', 'a').write('# tuned\\n')\n```"
        return "```python\nhost.submit_output({'answer': 1}, ['Tuned the script'])\n```"

    monkeypatch.setattr(loop_mod, "chat", _Scripted(editing))
    runner, workspace = _runner(tmp_path)
    try:
        result = runner({"request": "Run sim.py.", "inputs": ["sim.py"]})
    finally:
        runner.close()

    row = result["inputs"][0]
    assert row["unchanged"] is False
    assert row["sha256_after"] != row["sha256"]
    # It declared nothing: silence is not a "no deviations" declaration.
    assert result["deviations"] is None
    assert result["inputs_check"]["same_bytes"] is False
    assert result["inputs_check"]["silent"] == 1


def test_an_input_that_cannot_be_named_by_its_bytes_refuses_the_call(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(loop_mod, "chat", _Scripted(_honest))
    runner, _workspace = _runner(tmp_path)
    (tmp_path / "outside.py").write_text("x = 1\n")
    try:
        with pytest.raises(DelegationError, match="not a file"):
            runner({"request": "Run it.", "inputs": ["missing.py"]})
        with pytest.raises(DelegationError, match="outside the working directory"):
            runner({"request": "Run it.", "inputs": ["../outside.py"]})
        # A forged runner-owned hash is dropped, not trusted.
        result = runner(
            {"request": "Run it.", "_inputs": [{"path": "x", "sha256": "f"}]}
        )
        assert "inputs" not in result
    finally:
        runner.close()


def test_declared_deviations_and_the_comparison_are_pure():
    assert declared_deviations({"deviations": ["used seed 7"]}) == ["used seed 7"]
    assert declared_deviations({"deviations": None}) == []
    assert declared_deviations({"answer": 1}) is None
    assert declared_deviations("plain text") is None
    differing = compare_inputs(
        [
            {
                "inputs": [{"path": "a", "sha256": "1", "unchanged": True}],
                "deviations": [],
            },
            {
                "inputs": [{"path": "a", "sha256": "1", "unchanged": False}],
                "deviations": ["x"],
            },
        ]
    )
    assert differing["same_bytes"] is False
    assert differing["deviations"] == 1
    assert compare_inputs([{"output": 1}]) is None
