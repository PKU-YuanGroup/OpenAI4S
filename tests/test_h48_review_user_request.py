"""H-48 (review part): the reviewer's "user request" is what a person typed.

A plan-execution turn, a workbench Continue or a review follow-up starts from
text the harness composed and stored as a ``role="user"`` row. The automatic
review used that text as the request the answer was checked against. It now
uses the turn's own text only when a person typed it, else the last earlier
message a person wrote.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server import message_origin
from openai4s.server.review_policy import person_request
from tests._timing import RENDEZVOUS_TIMEOUT
from tests.test_review import _review_context

_PLAN_SEED = 'Plan "IC50" is approved; start executing it automatically now.'


def test_person_request_skips_harness_rows():
    earlier = [
        {"role": "assistant", "content": "Here is a plan."},
        {
            "role": "user",
            "content": "Review findings on your last answer...",
            "metadata": {"origin": message_origin.REVIEW_FOLLOWUP},
        },
        {"role": "user", "content": "Fit the IC50 curves"},
    ]
    assert person_request("Fit the curves again", None, earlier) == (
        "Fit the curves again"
    )
    assert person_request(_PLAN_SEED, message_origin.PLAN_EXECUTION, earlier) == (
        "Fit the IC50 curves"
    )
    # Recognised by its opening even without a marker.
    assert person_request(_PLAN_SEED, None, earlier) == "Fit the IC50 curves"
    assert person_request(_PLAN_SEED, None, []) == ""


def _wait(predicate, timeout=RENDEZVOUS_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.stubbed_backend
def test_a_plan_execution_turn_is_reviewed_against_the_persons_request(
    monkeypatch, tmp_path
):
    _cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="IC50")
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        turns.append(st.messages[-1]["content"])
        visible.append({"at": len(turns), "text": "Done."})
        st.last_engine_completion = {"output": {"summary": "Done."}}
        st.last_execution_evidence = {"cells": 1, "tool_calls": 0}
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    requests: list[str] = []

    def reviewer(evidence, _cfg):
        requests.append(evidence["user_request"])
        return {"verdict": "pass", "summary": "ok", "issues": []}

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    runner.submit_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: len(turns) == 1 and not runner.is_running(fid))
    runner.submit_message(fid, "default", _PLAN_SEED)
    assert _wait(lambda: len(turns) == 2 and not runner.is_running(fid))
    assert runner.reviews.join_background(fid)
    assert requests == ["Fit the IC50 curves", "Fit the IC50 curves"]
