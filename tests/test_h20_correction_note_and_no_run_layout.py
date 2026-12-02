"""H-20: a review follow-up ends with a correction note; a no-run turn gets no layout.

After a review handed its findings back, the follow-up turn ended with a
second complete "key findings / metrics / limitations / completed work /
artifacts" answer whose metrics table held 3-4 corrected values: nothing said
what had changed against the first answer. And an answer that only laid out a
plan -- nothing run, no file -- had a completion summary appended under it.
Now the follow-up ends with one line per finding (what was done) and the files
it changed, and a turn that ran no cell and wrote no file shows only its own
reply (or its summary and main table when the reply had no text).
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from openai4s.server.completions import completion_message, turn_ran_nothing
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA
from tests.test_review import _review_context

_FINDINGS = [
    {"id": 1, "severity": "high", "title": "Reported IC50 does not match the table"},
    {"id": 3, "severity": "medium", "title": "n is not stated"},
    {"id": 4, "severity": "medium", "title": "Axis lacks units"},
]
_FOLLOWUP = {
    "output": {
        "summary": "Fixed the IC50 and checked the replicate count.",
        "findings": ["IC50 is 32 uM"],
        "metrics": {"IC50 (uM)": 32.0, "Hill slope": 1.1, "R2": 0.98},
        "limitations": ["One plate"],
        "review_outcomes": [
            {"finding": 1, "outcome": "fixed", "note": "report.md v2 says 32 uM"},
            {"finding": 3, "outcome": "not_reproduced", "note": "n=3 is stated"},
        ],
    },
    "completion_bullets": ["Corrected the IC50 in the report"],
}


def test_a_follow_up_ends_with_a_correction_note_not_a_second_layout():
    text = completion_message(
        _FOLLOWUP,
        [{"artifact_id": "a-1", "filename": "report.md"}],
        review_findings=_FINDINGS,
        language="en",
    )
    assert text.startswith("Fixed the IC50 and checked the replicate count.")
    assert "Corrections to the previous answer:" in text
    assert (
        "- Finding 1 (Reported IC50 does not match the table): fixed — "
        "report.md v2 says 32 uM" in text
    )
    assert "- Finding 3 (n is not stated): did not reproduce — n=3 is stated" in text
    assert "- Finding 4 (Axis lacks units): no outcome reported" in text
    assert "Files changed:\n- [report.md](" in text
    for layout in ("Key findings", "Metrics", "Limitations", "Completed work"):
        assert layout not in text, layout
    assert "Artifacts:" not in text

    zh = completion_message(
        _FOLLOWUP, [], review_findings=_FINDINGS, language="zh", answered_in_reply=True
    )
    assert zh.startswith("对上一个回答的更正：")
    assert "- 发现 1（Reported IC50 does not match the table）：已修正——" in zh
    assert "- 发现 3（n is not stated）：未能复现——n=3 is stated" in zh
    assert zh.endswith("没有改动文件。")


_PLAN = {
    "output": {
        "summary": "A three-step plan: QC, normalisation, differential expression.",
        "findings": ["Step 1 drops low-count genes"],
        "limitations": ["Depends on the sample sheet"],
    },
    "completion_bullets": ["Outlined the analysis plan"],
}


def test_a_turn_that_ran_nothing_is_only_its_reply():
    answered = completion_message(
        _PLAN,
        previous_text="Here is the plan: 1. QC 2. normalise 3. DE.",
        answered_in_reply=True,
        ran_nothing=True,
        language="en",
    )
    assert answered == ""
    alone = completion_message(_PLAN, ran_nothing=True, language="en")
    assert alone == _PLAN["output"]["summary"]
    # The same completion on a turn that ran something keeps its sections.
    full = completion_message(_PLAN, language="en")
    assert "Key findings:" in full and "Limitations:" in full
    table = completion_message(
        {
            "output": {
                "summary": "Formulas compared.",
                "main_table": {"columns": ["Name", "Formula"], "rows": [["A", "x+1"]]},
                "limitations": ["Textbook forms"],
            },
            "completion_bullets": ["Compared the formulas"],
        },
        ran_nothing=True,
    )
    assert (
        table == "Formulas compared.\n\n| Name | Formula |\n| --- | --- |\n| A | x+1 |"
    )


def test_what_counts_as_running_nothing():
    assert turn_ran_nothing({"cells": 0, "tool_calls": 0}, []) is True
    # A search or a read is not code.
    assert turn_ran_nothing({"cells": 0, "tool_calls": 3}, []) is True
    assert turn_ran_nothing({"cells": 1, "tool_calls": 0}, []) is False
    assert turn_ran_nothing({"cells": 0, "tool_calls": 1}, [{"id": "a"}]) is False
    # No ledger, no claim.
    assert turn_ran_nothing(None, []) is False
    assert "writes no file (a plan, a formula, an explanation)" in _GATEWAY_PROMPT_EXTRA


def _wait(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _assistant_text(store, fid):
    return "\n\n".join(
        str(m.get("content") or "")
        for m in store.list_messages(fid)
        if m.get("role") == "assistant"
    )


@pytest.mark.stubbed_backend
def test_the_gateway_renders_a_plan_turn_without_the_layout(monkeypatch, tmp_path):
    _cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def loop(st, _emit, visible):
        visible.append({"at": 1, "text": "Plan: 1. QC 2. normalise 3. DE."})
        st.last_model_prose = "Plan: 1. QC 2. normalise 3. DE."
        st.last_engine_completion = _PLAN
        st.last_execution_evidence = {"cells": 0, "tool_calls": 0}
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    runner.submit_message(fid, "default", "Give me a plan first")
    assert _wait(lambda: not runner.is_running(fid) and _assistant_text(store, fid))
    text = _assistant_text(store, fid)
    assert "Plan: 1. QC" in text
    for layout in ("Key findings", "Limitations", "Completed work"):
        assert layout not in text, layout


@pytest.mark.stubbed_backend
def test_the_gateway_ends_a_follow_up_with_the_correction_note(monkeypatch, tmp_path):
    _cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        turns.append(st.messages[-1]["content"])
        st.last_execution_evidence = {"cells": 2, "tool_calls": 0}
        if len(turns) == 1:
            visible.append({"at": 1, "text": "IC50 is 3.2 uM."})
            st.last_engine_completion = {
                "output": {"summary": "IC50 is 3.2 uM."},
                "completion_bullets": ["Fitted IC50"],
            }
        else:
            st.last_engine_completion = _FOLLOWUP
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)

    def reviewer(st, emit, **kwargs):
        store.add_step(
            step_id="review-1",
            frame_id=fid,
            kind="review",
            title="Reviewer",
            input={"mode": "auto"},
            status="done",
        )
        return {
            "verdict": "issues",
            "summary": "issues",
            "issues": [
                {"severity": "high", "title": "Reported IC50 does not match"},
                {"severity": "medium", "title": "n is not stated"},
            ],
            "step_id": "review-1",
        }

    monkeypatch.setattr(runner, "_run_reviewer", reviewer)
    runner.submit_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: len(turns) == 2 and not runner.is_running(fid)), turns
    assert _wait(
        lambda: "Corrections to the previous answer:" in _assistant_text(store, fid)
    )
    final = _assistant_text(store, fid).split("IC50 is 3.2 uM.")[-1]
    assert "- Finding 1 (Reported IC50 does not match): fixed" in final
    assert "No file was changed." in final
    for layout in ("Key findings", "Metrics:", "Limitations", "Completed work"):
        assert layout not in final, layout
