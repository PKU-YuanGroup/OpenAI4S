"""H-14: no automatic review for a turn that ran nothing.

A formula answer and a plan-only reply each paid about a minute of review while
the composer still showed the turn running. The trigger looked only at
``loop_reason == "submitted"``; it now also needs a Cell, a tool call or a
changed file.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server.review_policy import turn_did_work
from tests._timing import RENDEZVOUS_TIMEOUT
from tests.test_review import _review_context


def test_what_counts_as_work():
    nothing = {"cells": 0, "tool_calls": 0}
    assert turn_did_work(nothing, 0, False) is False
    assert turn_did_work({"cells": 1, "tool_calls": 0}, 0, False) is True
    assert turn_did_work({"cells": 0, "tool_calls": 2}, 0, False) is True
    assert turn_did_work(nothing, 1, False) is True
    assert turn_did_work(nothing, 0, True) is True
    # Without a ledger nothing is assumed: the review runs as before.
    assert turn_did_work(None, 0, False) is True


def _wait(predicate, timeout=RENDEZVOUS_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(
    ("evidence", "reviewed"),
    [
        ({"cells": 0, "tool_calls": 0}, False),
        ({"cells": 0, "tool_calls": 1}, True),
        ({"cells": 1, "tool_calls": 0}, True),
    ],
)
def test_the_auto_review_runs_only_after_work(
    monkeypatch, tmp_path, evidence, reviewed
):
    _cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="formula")
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        turns.append(st.messages[-1]["content"])
        visible.append({"at": 1, "text": "E = mc^2."})
        st.last_engine_completion = {"output": {"summary": "E = mc^2."}}
        st.last_execution_evidence = dict(evidence)
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    reviews: list[str] = []

    def reviewer(evidence, _cfg):
        reviews.append(evidence["user_request"])
        return {"verdict": "pass", "summary": "ok", "issues": []}

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    runner.submit_message(fid, "default", "What is mass-energy equivalence?")
    assert _wait(lambda: turns and not runner.is_running(fid)), turns
    assert runner.reviews.join_background(fid)
    assert bool(reviews) is reviewed
