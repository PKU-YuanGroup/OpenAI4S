"""R1-REV-7: a queued review follow-up previews as its label, not the repair prompt.

When an automatic review hands findings back, the follow-up turn waits in the
session's queue behind whatever runs. The queue (``GET
/frames/{fid}/execution-queue`` and the ``execution_queue`` event) previews a
waiting item by its text, and the follow-up's text is the app's own
instruction to the model ("Review findings on your last answer. An automatic
review checked it ... For each one: ..."). H-10 already shows the stored row
as "Review findings · N to check"; the queue now does the same.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from tests.test_r1_rev_followup_dropped import _ISSUES
from tests.test_review import _review_context


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(
    ("request_text", "label", "prompt_words"),
    [
        ("Fit the IC50 curves", "Review findings · 1 to check", "Review findings on"),
        ("拟合 IC50 曲线", "审核发现 · 待核实 1 条", "关于你上一个回答"),
    ],
)
def test_the_queued_follow_up_previews_as_its_label(
    monkeypatch, tmp_path, request_text, label, prompt_words
):
    _cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.set_setting(f"review:auto:{fid}", "1")
    monkeypatch.setattr(
        runner,
        "_ensure_kernel",
        lambda st: setattr(st, "dispatcher", SimpleNamespace(last_output=None)),
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def loop(st, _emit, visible):
        visible.append({"at": 1, "text": "IC50 is 3.2 uM."})
        st.last_engine_completion = {
            "output": {"summary": "IC50 is 3.2 uM."},
            "completion_bullets": ["Fitted IC50"],
        }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)

    calls: list[str] = []

    def reviewer(st, emit, **kwargs):
        calls.append(f"review-{len(calls) + 1}")
        store.add_step(
            step_id=calls[-1],
            frame_id=fid,
            kind="review",
            title="Reviewer",
            input={"mode": "auto"},
            status="done",
        )
        return {
            "verdict": "issues",
            "summary": "1 issue",
            "issues": _ISSUES,
            "step_id": calls[-1],
        }

    monkeypatch.setattr(runner, "_run_reviewer", reviewer)
    original_submit = runner.submit_message
    queued: list[dict] = []

    def submit(root, project, text, *args, **kwargs):
        job = original_submit(root, project, text, *args, **kwargs)
        if prompt_words in text:
            # The turn that queued it still holds the session: it is waiting.
            snapshot = runner.executions.snapshot(fid)
            queued.extend(
                item
                for item in snapshot.get("queue") or []
                if item.get("execution_id") == job.execution_id
            )
        return job

    monkeypatch.setattr(runner, "submit_message", submit)
    runner.submit_message(fid, "default", request_text)
    deadline = time.monotonic() + 20
    while not queued and time.monotonic() < deadline:
        time.sleep(0.05)

    [item] = queued
    preview = item["metadata"]["preview"]
    assert preview == label
    assert prompt_words not in preview
