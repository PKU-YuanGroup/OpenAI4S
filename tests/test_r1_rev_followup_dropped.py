"""R1-REV-1: a review follow-up dropped from the queue settles its card.

When an automatic review hands findings back, the follow-up turn is queued and
the review card at once reads "handed back to the agent, being checked"
(resolution ``in_progress``). The card was settled only by the follow-up turn
itself, when it ran. A follow-up removed from the queue before it ran (the
queue's drop button, a kernel Stop that drains the queue) never ran, so the
card read "being checked" for good, live and after every reload.
"""

from __future__ import annotations

import copy
import threading
import time
from types import SimpleNamespace

import pytest

from openai4s.server import gateway as gateway_mod
from tests._timing import RENDEZVOUS_TIMEOUT
from tests.test_review import _hold_turn_end, _review_cards, _review_context

_ISSUES = [
    {
        "kind": "wrong",
        "severity": "high",
        "title": "Reported IC50 does not match the table",
        "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
        "evidence": "ic50.csv:4",
    }
]


def _wait(predicate, timeout=RENDEZVOUS_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("drop_at", ["queued", "shown"])
def test_a_follow_up_dropped_before_it_ran_leaves_the_card_unresolved(
    monkeypatch, tmp_path, drop_at
):
    _cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        turns.append(st.messages[-1]["content"])
        visible.append({"at": 1, "text": "IC50 is 3.2 uM."})
        st.last_engine_completion = {
            "output": {"summary": "IC50 is 3.2 uM."},
            "completion_bullets": ["Fitted IC50"],
        }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)

    def reviewer(evidence, _cfg):
        return {
            "verdict": "issues",
            "summary": "1 issue",
            "issues": copy.deepcopy(_ISSUES),
        }

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    # The review ends after its turn: the follow-up waits in the queue only
    # while the turn still holds the session, so the turn waits for the drop.
    dropping = threading.Event()
    _hold_turn_end(monkeypatch, runner, dropping)

    # The person drops the queued follow-up before it runs: the queue's
    # "remove" is the exact cancel of that queued ticket. Either once
    # `submit_message` has returned ("queued"), or as its findings are
    # registered, when the card already says "being checked" and its worker
    # has not started ("shown").
    original_submit = runner.submit_message
    original_register = runner.review_followups.register
    dropped: list[dict] = []

    def drop(job):
        dropped.append(
            runner.cancel(
                fid, job.execution_id, owner={"kind": "agent", "id": job.job_id}
            )
        )
        dropping.set()

    def submit(root, project, text, *args, **kwargs):
        job = original_submit(root, project, text, *args, **kwargs)
        if text.startswith("Review findings on your last answer"):
            if drop_at == "queued":
                drop(job)
        return job

    def register(request_id, meta):
        original_register(request_id, meta)
        if drop_at == "shown":
            # Inside `submit_message`, which has not returned the job yet.
            drop(
                next(
                    job
                    for job in list(runner._jobs.values())
                    if job.request_id == request_id
                )
            )

    monkeypatch.setattr(runner, "submit_message", submit)
    monkeypatch.setattr(runner.review_followups, "register", register)

    runner.submit_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: dropped and not runner.is_running(fid)), turns
    assert dropped[0]["ok"] is True
    # The follow-up never ran.
    assert len(turns) == 1

    assert runner.reviews.join_background(fid)
    [first] = _review_cards(store, fid)

    def resolution():
        [card] = [
            s for s in store.list_steps(fid) if s.get("step_id") == first["step_id"]
        ]
        return (card.get("output") or {}).get("resolution") or {}

    assert _wait(lambda: resolution().get("status") != "in_progress"), resolution()
    state = resolution()
    assert state["status"] == "unresolved"
    assert [item["outcome"] for item in state["items"]] == ["unresolved"]
    assert state["turn_status"] == "cancelled"
    live = [
        e["output"]["resolution"]["status"]
        for e in hub.events
        if e.get("type") == "step_update"
        and e.get("step_id") == first["step_id"]
        and "resolution" in (e.get("output") or {})
    ]
    assert live == ["in_progress", "unresolved"]
