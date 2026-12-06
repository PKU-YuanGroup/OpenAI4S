"""H-22: an analysis that delivered files ends with one pipeline script that ran.

Three analysis tasks delivered figures, tables and reports with no script that
reruns them, and a Word/PowerPoint export left no generator; G-136 had even
told the model that writing a script to a file and running it was wrong. The
prompt now asks for one standalone pipeline script as the wrap-up step, the
completion names it (``pipeline_script``) and the answer lists it, and a Web
analysis turn that completes without one that exists and ran is reminded
exactly once -- through either completion door -- and then accepted.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s.agent.actions import CodeCell, FinalizeAction, NativeToolCall
from openai4s.agent.finalize import finalize_response_tool_spec
from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.agent.models import ModelReply, RunState
from openai4s.server.agent_run import WebActionExecutor, WebEventSink
from openai4s.server.completions import completion_message
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA
from openai4s.server.pipeline_wrapup import (
    NUDGED_KEY,
    PipelineWrapup,
    declared_script,
    script_ran,
)

pytestmark = pytest.mark.stubbed_backend


class _Store:
    """The four reads the wrap-up check makes, over plain lists."""

    def __init__(self):
        self.cells: list[dict] = [{"language": "python", "code": "old()"}]
        self.artifacts: list[dict] = [
            {"artifact_id": "a0", "filename": "old.png", "latest_version_id": "v0"}
        ]

    def cell_count(self, _root):
        return len(self.cells)

    def list_cells(self, _root):
        return list(self.cells)

    def list_artifacts(self, _filters):
        return [dict(row) for row in self.artifacts]

    def artifact_role_marks(self, _ids):
        return {}


def _turn(tmp_path, *, applies=True):
    store = _Store()
    wrapup = PipelineWrapup(
        store=store, root_frame_id="f1", workspace=tmp_path, applies=applies
    )
    store.cells.append(
        {"language": "python", "status": "ok", "code": "df = load()\nplot(df)"}
    )
    store.artifacts.append(
        {"artifact_id": "a1", "filename": "fig1.png", "latest_version_id": "v1"}
    )
    return store, wrapup


_RUN = 'import runpy\nrunpy.run_path("pipeline.py", run_name="__main__")'


def test_an_analysis_without_a_pipeline_is_reminded_once_then_accepted(tmp_path):
    store, wrapup = _turn(tmp_path)
    metadata: dict = {}
    payload = {"summary": "Done.", "completion_bullets": ["Plotted fig1"]}
    note = wrapup.check(payload, metadata)
    assert note is not None and "names no `pipeline_script`" in note
    assert "runpy.run_path" in note and "parameters" in note
    assert metadata[NUDGED_KEY] is True
    # Bounded: the next completion is accepted whatever it says.
    assert wrapup.check(payload, metadata) is None


def test_a_named_script_must_exist_and_have_run(tmp_path):
    store, wrapup = _turn(tmp_path)
    record = {
        "output": {"summary": "Done.", "pipeline_script": "pipeline.py"},
        "completion_bullets": ["Plotted fig1"],
    }
    assert "is not in the working directory" in wrapup.check(record, {})
    (tmp_path / "pipeline.py").write_text("print(1)\n", encoding="utf-8")
    store.cells.append(
        {
            "language": "python",
            "status": "ok",
            "code": 'host.write_file("pipeline.py", SOURCE)',
        }
    )
    assert "no cell of this turn ran `pipeline.py`" in wrapup.check(record, {})
    store.cells.append({"language": "python", "status": "ok", "code": _RUN})
    assert wrapup.check(record, {}) is None


def test_who_is_not_held_to_it(tmp_path):
    store, wrapup = _turn(tmp_path, applies=False)
    assert wrapup.check({"summary": "x", "completion_bullets": ["Did"]}, {}) is None
    # A task declared incomplete.
    _store, wrapup = _turn(tmp_path)
    partial = {"summary": "x", "completion_bullets": ["Did"], "task_status": "partial"}
    assert wrapup.check(partial, {}) is None
    # No deliverable this turn: only a process file changed.
    store, wrapup = _turn(tmp_path)
    store.artifacts[-1] = {
        "artifact_id": "a1",
        "filename": "helper.py",
        "latest_version_id": "v1",
    }
    assert wrapup.check({"summary": "x", "completion_bullets": ["Did"]}, {}) is None
    # No analysis cell: only the completion-only submit cell ran.
    store = _Store()
    wrapup = PipelineWrapup(
        store=store, root_frame_id="f1", workspace=tmp_path, applies=True
    )
    store.cells.append(
        {
            "language": "python",
            "status": "ok",
            "code": "host.submit_output({'summary': 'x'}, ['Did'])",
        }
    )
    store.artifacts.append(
        {"artifact_id": "a1", "filename": "fig1.png", "latest_version_id": "v1"}
    )
    assert wrapup.check({"summary": "x", "completion_bullets": ["Did"]}, {}) is None


def test_what_counts_as_running_the_script():
    ok = {"status": "ok"}
    assert script_ran([{**ok, "code": _RUN}], "pipeline.py")
    assert script_ran(
        [{**ok, "code": 'host.bash("python pipeline.py --seed 1")'}], "pipeline.py"
    )
    assert script_ran(
        [{**ok, "code": 'subprocess.run(\n    [sys.executable, "out/pipeline.py"])'}],
        "out/pipeline.py",
    )
    assert script_ran(
        [{**ok, "language": "r", "code": 'source("pipeline.R")'}], "pipeline.R"
    )
    assert not script_ran(
        [{**ok, "code": 'host.write_file("pipeline.py", s)'}], "pipeline.py"
    )
    # Another file run on the line before does not count.
    other = 'runpy.run_path("prep.py")\nhost.write_file("pipeline.py", s)'
    assert not script_ran([{**ok, "code": other}], "pipeline.py")
    assert not script_ran([{"status": "error", "code": _RUN}], "pipeline.py")
    assert not script_ran(
        [{**ok, "code": 'runpy.run_path("my_pipeline.py")'}], "pipeline.py"
    )
    assert declared_script({"pipeline_script": {"path": " p.py "}}) == "p.py"


def _executor(dispatcher, wrapup, result=None):
    return WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=lambda: None,
        execute_cell=lambda action: {
            "result": result
            or {"stdout": "", "stderr": "", "error": None, "usage": {}},
            "executed": True,
        },
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
        wrapup_check=wrapup.check,
    )


def test_the_submit_door_refuses_once_and_keeps_the_turn_open(tmp_path):
    _store, wrapup = _turn(tmp_path)
    record = {"output": {"summary": "Done."}, "completion_bullets": ["Plotted fig1"]}
    dispatcher = SimpleNamespace(last_output=record)
    state = RunState([])
    executor = _executor(dispatcher, wrapup)
    cell = CodeCell(
        "python", "host.submit_output({'summary': 'Done.'}, ['Plotted fig1'])"
    )
    first = executor.execute(cell, ModelReply(content="```python\nx\n```"), state)
    assert first.completion is None and dispatcher.last_output is None
    assert "wrap-up step, asked once" in first.observation
    dispatcher.last_output = record
    second = executor.execute(cell, ModelReply(content="```python\nx\n```"), state)
    assert second.completion == record


_ONE_CELL = (
    "from pathlib import Path\n"
    "import runpy\n"
    "Path('pipeline.py').write_text(SCRIPT)\n"
    'runpy.run_path("pipeline.py", run_name="__main__")\n'
    "assert abs(result['slope'] - 0.42) < 1e-9\n"
    "host.submit_output({'summary': 'Done.', 'pipeline_script': 'pipeline.py'},"
    " ['Plotted fig1'])\n"
)


def test_one_cell_that_writes_runs_and_submits_is_accepted_at_once(tmp_path):
    """The wrap-up the prompt asks for: one model call, not one per step.

    Writing the script, running it and submitting each took a model call (a
    write, a run, a submit). The check reads the turn's recorded cells after
    the submitting cell ran, and the cell service records a cell before
    ``execute_cell`` returns, so the cell that runs the script may submit."""

    store, wrapup = _turn(tmp_path)
    record = {
        "output": {"summary": "Done.", "pipeline_script": "pipeline.py"},
        "completion_bullets": ["Plotted fig1"],
    }
    dispatcher = SimpleNamespace(last_output=None)

    def execute_cell(action):
        (tmp_path / "pipeline.py").write_text("print('rerun')\n", encoding="utf-8")
        store.cells.append({"language": "python", "status": "ok", "code": action.code})
        dispatcher.last_output = record
        return {
            "result": {"stdout": "", "stderr": "", "error": None, "usage": {}},
            "executed": True,
        }

    executor = WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=lambda: None,
        execute_cell=execute_cell,
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
        wrapup_check=wrapup.check,
    )
    outcome = executor.execute(
        CodeCell("python", _ONE_CELL),
        ModelReply(content="```python\nx\n```"),
        RunState([]),
    )

    assert outcome.completion == record
    assert "wrap-up step" not in outcome.observation


def test_the_finalize_door_refuses_once(tmp_path):
    _store, wrapup = _turn(tmp_path)
    dispatcher = SimpleNamespace(last_output=None)
    state = RunState([])
    state.metadata["execution_evidence"] = {"cells": 1, "tool_calls": 0}
    executor = _executor(dispatcher, wrapup)
    arguments = {"summary": "Done.", "completion_bullets": ["Plotted fig1"]}
    action = FinalizeAction(
        NativeToolCall(
            id="c1",
            wire_id="c1",
            name="finalize_response",
            ordinal=0,
            raw_arguments="{}",
            arguments=arguments,
        )
    )
    first = executor.execute(action, ModelReply(content=""), state)
    assert first.completion is None
    assert "wrap-up step, asked once" in first.observation
    second = executor.execute(action, ModelReply(content=""), state)
    assert second.completion is not None


def test_the_answer_lists_the_pipeline_script_on_its_own_line():
    artifacts = [
        {"artifact_id": "a1", "filename": "fig1.png"},
        {"artifact_id": "a2", "filename": "pipeline.py"},
        {"artifact_id": "a3", "filename": "helper.py"},
    ]
    record = {
        "output": {"summary": "Done.", "pipeline_script": "pipeline.py"},
        "completion_bullets": ["Plotted fig1"],
    }
    text = completion_message(record, artifacts, language="en")
    assert "Pipeline script (reruns the whole analysis): [pipeline.py](" in text
    working = text.split("Working files", 1)[1]
    assert "helper.py" in working and "pipeline.py" not in working
    zh = completion_message(record, artifacts, language="zh")
    assert "流程脚本（可整套重跑）：[pipeline.py](" in zh


def test_the_prompt_asks_for_the_pipeline_and_no_longer_forbids_it():
    spec = finalize_response_tool_spec()
    assert "pipeline_script" in spec.input_schema["properties"]
    for prompt in (SYSTEM_PROMPT, SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA):
        assert "ONE standalone pipeline script" in prompt
        assert "Do it in the final cell, before `host.submit_output`" in prompt
        assert "one cell, not a model call for each step" in prompt
        assert "never for staging analysis code to run" not in prompt
    assert "not for staging a script to run" not in _GATEWAY_PROMPT_EXTRA
