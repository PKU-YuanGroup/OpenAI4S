"""H-17: a review finding's evidence becomes references a reader can follow.

The card showed the reviewer's raw fragments (``cell 43 stdout: ...``,
``findings[3]: ...``): Cell numbers the step cards do not show by default and
indexes into the submitted structure. Each finding now carries ``refs``: the
step it names, labelled with the title its card shows, and the answer
sentence it names, with that sentence's text. The raw fragment stays as
``evidence``. The card side is frontend/src/features/messages/reviewRefs.h17.test.ts.
"""

from __future__ import annotations

from openai4s import review as review_mod
from openai4s.server import gateway as gateway_mod
from openai4s.server.review_refs import MAX_REFS, attach_refs, finding_refs
from tests.test_h07_reviewer_tools import ScriptedModel, _answer, _session

_CELLS = {
    3: "# Load the plate reads\nimport pandas as pd",
    12: "# ---------- Fit IC50 ----------\nfit()",
    13: "summarize()",
}

_SUBMITTED = {
    "output": {
        "summary": "IC50 is 3.2 uM.",
        "findings": ["Curves converged.", "The IC50 is **3.2 uM** for `drug A`."],
        "limitations": [{"title": "Single replicate", "detail": "n=1"}],
    }
}


def test_a_cell_reference_reads_as_the_cards_title():
    refs = finding_refs(
        {"evidence": 'cell 12 stdout: "IC50=32"', "detail": "see cells 3, 13 and 99"},
        _CELLS,
        None,
    )
    assert refs == [
        {"kind": "cell", "cell_index": 12, "label": "Fit IC50"},
        {"kind": "cell", "cell_index": 3, "label": "Load the plate reads"},
        # No comment: the card's generated title, which the card translates.
        {"kind": "cell", "cell_index": 13, "label": "Running analysis · cell 13"},
    ]
    # A Cell the session does not have (99) is not a reference.
    zh = finding_refs({"evidence": "单元 3 的输出"}, _CELLS, None)
    assert [ref["cell_index"] for ref in zh] == [3]


def test_an_answer_reference_carries_the_sentence_it_names():
    refs = finding_refs(
        {
            "evidence": "findings[1]: 'IC50 3.2 uM'; final answer limitations[0]",
            "detail": "summary[0] and findings[9] do not exist",
        },
        {},
        _SUBMITTED,
    )
    assert refs == [
        {
            "kind": "answer",
            "path": "findings[1]",
            # Emphasis marks dropped: the rendered answer has none.
            "text": "The IC50 is 3.2 uM for drug A.",
            "label": "The IC50 is 3.2 uM for drug A.",
        },
        {
            "kind": "answer",
            "path": "limitations[0]",
            "text": "Single replicate — n=1",
            "label": "Single replicate — n=1",
        },
    ]


def test_refs_are_bounded_and_only_added_when_real():
    many = {"evidence": "cells " + ", ".join(str(n) for n in range(1, 20))}
    cells = {n: f"# step {n}" for n in range(1, 20)}
    assert len(finding_refs(many, cells, None)) == MAX_REFS
    issues = [{"evidence": "ic50.csv:4", "detail": "no step named"}, "junk"]
    attach_refs(issues, [{"cell_index": 1, "source": "x"}], None)
    assert "refs" not in issues[0]


def test_a_session_review_stores_refs_on_its_findings(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI4S_REVIEW_MAX_STEPS", "0")
    hub, runner, fid, st = _session(tmp_path)
    runner.store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=2,
        code="# Fit IC50 curves\nfit()",
        result={"stdout": "IC50 = 32 uM\n", "stderr": "", "error": None},
    )
    st.dispatcher.last_output = {"findings": ["The IC50 is 3.2 uM."]}
    verdict = (
        '{"verdict":"issues","summary":"1 issue","issues":[{"kind":"wrong",'
        '"severity":"high","title":"IC50 contradicts the fit","detail":"off by 10x",'
        '"evidence":"cell 2 stdout: IC50 = 32 uM; findings[0]: 3.2 uM"}]}'
    )
    model = ScriptedModel([_answer(verdict)])
    monkeypatch.setattr(
        gateway_mod,
        "review_evidence",
        lambda evidence, cfg: review_mod.review_evidence(
            evidence, cfg, chat_call=model
        ),
    )
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Fit the IC50 curves",
        assistant_text="The IC50 is 3.2 uM.",
        artifact_versions_before={},
        cell_count_before=1,
    )
    [issue] = result["issues"]
    assert issue["evidence"].startswith("cell 2 stdout")  # the raw fragment stays
    assert issue["refs"] == [
        {"kind": "cell", "cell_index": 2, "label": "Fit IC50 curves"},
        {
            "kind": "answer",
            "path": "findings[0]",
            "text": "The IC50 is 3.2 uM.",
            "label": "The IC50 is 3.2 uM.",
        },
    ]
    [step] = [
        s for s in runner.store.list_steps(fid) if s.get("step_id") == result["step_id"]
    ]
    assert step["output"]["issues"][0]["refs"] == issue["refs"]
    live = [
        e
        for e in hub.events
        if e.get("type") == "step_update" and e.get("step_id") == result["step_id"]
    ]
    assert live[-1]["output"]["issues"][0]["refs"] == issue["refs"]
