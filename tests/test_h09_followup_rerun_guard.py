"""H-9: a review follow-up turn does not silently re-run recorded Cells.

In a real run the follow-up turn decided to "re-run A1-A20 in order", ran a
75-second Cell and a Cell that SIGKILLs the kernel again, and turned a finished
session into a failed one. The only guard was one sentence in the prompt. Now
the executor recognises a Cell this session already ran and hands back its
recorded result; it runs again only with an explicit ``# rerun: <reason>``
first line, and never when it is destructive or ran long.
"""

from __future__ import annotations

import copy

from openai4s.agent.actions import CodeCell
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.followup_guard import (
    LONG_CELL_SECONDS,
    RecordedCellGuard,
    destructive_reason,
    rerun_reason,
)

_LOAD = "import pandas as pd\ndf = pd.read_csv('ic50.csv')\nprint(df.shape)\n"
_KILL = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
_SLOW = "total = sum(range(10**9))\nprint(total)\n"


def _cells():
    return [
        {
            "cell_index": 1,
            "language": "python",
            "code": _LOAD,
            "stdout": "(12, 4)\n",
            "status": "ok",
            "wall_s": 0.4,
        },
        {
            "cell_index": 2,
            "language": "python",
            "code": _SLOW,
            "stdout": "499999999500000000\n",
            "status": "ok",
            "wall_s": 75.0,
        },
        {
            "cell_index": 3,
            "language": "python",
            "code": _KILL,
            "error": "kernel worker exited (signal 9)",
            "status": "error",
            "wall_s": 0.1,
        },
        {
            "cell_index": 4,
            "language": "python",
            "code": "print('never ran')\n",
            "error": "the cell was cancelled before it started",
            "status": "interrupted",
        },
    ]


def _guard():
    return RecordedCellGuard(_cells, language="en")


def test_new_code_runs_and_a_recorded_cell_comes_back_as_its_result():
    guard = _guard()
    assert guard.check(CodeCell("python", "print(df.describe())\n")) is None
    held = guard.check(CodeCell("python", _LOAD))
    assert held is not None and held.rerunnable
    assert held.observation.startswith("[Recorded result -- not re-run]")
    assert "cell 1" in held.observation and "(12, 4)" in held.observation
    assert "# rerun:" in held.observation
    # Comments and layout do not make it a different Cell.
    reformatted = "# reload the table\nimport pandas as pd\n\ndf = pd.read_csv( 'ic50.csv' )\nprint(df.shape)"
    assert guard.check(CodeCell("python", reformatted)) is not None
    # A Cell cancelled before it started never ran; R is its own namespace.
    assert guard.check(CodeCell("python", "print('never ran')\n")) is None
    assert guard.check(CodeCell("r", _LOAD)) is None


def test_an_explicit_reason_reruns_a_benign_cell_only():
    guard = _guard()
    marked = "# rerun: the kernel restarted and the next check needs df\n" + _LOAD
    assert rerun_reason(marked).startswith("the kernel restarted")
    assert guard.check(CodeCell("python", marked)) is None
    # A destructive or long Cell is never re-run, whatever the reason.
    for code in (_KILL, _SLOW):
        held = guard.check(
            CodeCell("python", "# rerun: complete evidence chain\n" + code)
        )
        assert held is not None and not held.rerunnable
        assert "never re-run" in held.observation
    assert "75 s" in guard.check(CodeCell("python", _SLOW)).observation
    assert LONG_CELL_SECONDS <= 75


def test_what_counts_as_destructive():
    assert destructive_reason(_KILL, "python") == "kills a process"
    assert destructive_reason("import sys\nsys.exit(1)\n", "python") == (
        "exits the interpreter"
    )
    assert destructive_reason("shutil.rmtree('out')\n", "python") == "deletes files"
    assert destructive_reason("unlink('a.csv')\n", "r") == "deletes files"
    # The kernel recovery's replay classification covers overwriting files.
    assert destructive_reason("df.to_csv('out.csv')\n", "python")
    assert destructive_reason("x = 1 + 1\nprint(x)\n", "python") is None


def _runner_state(tmp_path, *, followup: bool):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=4,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    state = runner._state("frame-h09", "default")
    for cell in _cells()[:3]:
        runner.store.log_cell(
            frame_id="frame-h09",
            root_frame_id="frame-h09",
            code=cell["code"],
            result={
                "stdout": cell.get("stdout"),
                "error": cell.get("error"),
                "usage": {"wall_s": cell["wall_s"]},
            },
        )
    state.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Review findings on your last answer."},
    ]
    if followup:
        state.review_followup = {"review_step_id": "review-1", "findings": [{"id": 1}]}
    return runner, state


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return self.events.append

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


def _drive(monkeypatch, runner, state):
    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            return {"ok": True}

    state.dispatcher = Dispatcher()
    replies = iter(
        [
            {
                "content": "Re-running for a complete chain.\n```python\n"
                + _KILL
                + "```"
            },
            {"content": "```python\n" + _SLOW + "```"},
            {"content": "```python\nhost.submit_output({'ok': True}, ['done'])\n```"},
        ]
    )
    histories: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        histories.append(copy.deepcopy(list(messages)))
        return {**next(replies), "usage": {}}

    ran: list[str] = []

    def fake_execute(current, code, origin, emit, stream=True, language="python"):
        ran.append(code)
        if "submit_output" in code:
            current.dispatcher.last_output = {"output": {"ok": True}}
        return {"result": {"stdout": "", "stderr": "", "error": None}}

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_execute_and_log", fake_execute)
    monkeypatch.setattr(runner, "require_standard_profile_readiness", lambda: None)
    events: list[dict] = []
    reason = runner._loop(state, events.append, [])
    return reason, ran, histories, events


def test_a_follow_up_turn_does_not_run_recorded_cells_again(monkeypatch, tmp_path):
    runner, state = _runner_state(tmp_path, followup=True)
    reason, ran, histories, events = _drive(monkeypatch, runner, state)
    assert reason == "submitted"
    # Neither the SIGKILL Cell nor the 75-second Cell ran; the submit did.
    assert len(ran) == 1 and "submit_output" in ran[0]
    seen = "\n".join(str(m.get("content")) for m in histories[-1])
    assert seen.count("[Recorded result -- not re-run]") == 2
    assert "kills a process" in seen and "ran for 75 s" in seen
    said = "".join(e.get("chunk", "") for e in events if e.get("type") == "text_chunk")
    assert "its recorded result was used" in said


def test_an_ordinary_turn_is_not_held(monkeypatch, tmp_path):
    runner, state = _runner_state(tmp_path, followup=False)
    _reason, ran, _histories, _events = _drive(monkeypatch, runner, state)
    assert len(ran) == 3
