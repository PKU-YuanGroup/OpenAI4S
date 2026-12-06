"""The Reviewer reaches its verdict after the turn that it reviews has ended.

A reviewed turn used to end only when its review did: 59-87 s on a reasoning
model, every one of them spent with the composer locked after the answer was
already on screen. The card now opens in the turn, with everything it will
read gathered there, and the verdict arrives on its own thread afterwards.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from types import SimpleNamespace

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server.review_followup import session_moved_on
from openai4s.server.reviews import (
    BACKGROUND_REVIEWS_SETTING,
    settle_background_reviews,
)
from tests.test_review import _review_cards, _review_context

_FINDING = {
    "severity": "high",
    "title": "Reported IC50 does not match the table",
    "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
}


def _wait(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class _HeldReviewer:
    """The Reviewer's provider call, answering only once it is released."""

    def __init__(self, review: dict | None = None) -> None:
        self.review = review or {"verdict": "pass", "summary": "ok", "issues": []}
        self.release = threading.Event()
        self.evidence: list[dict] = []
        self.active = 0
        self.overlapped = False
        self._lock = threading.Lock()

    def __call__(self, evidence, _cfg):
        with self._lock:
            self.active += 1
            self.overlapped = self.overlapped or self.active > 1
            self.evidence.append(evidence)
        try:
            assert self.release.wait(20), "the reviewer was never released"
            return copy.deepcopy(self.review)
        finally:
            with self._lock:
                self.active -= 1


def _turn_runner(monkeypatch, tmp_path, reviewer):
    cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="IC50 session")
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def loop(st, _emit, visible):
        st.dispatcher.last_output = {"summary": "IC50 is 3.2 uM."}
        visible.append({"at": 1, "text": "IC50 is 3.2 uM."})
        st.last_engine_completion = {"output": {"summary": "IC50 is 3.2 uM."}}
        st.last_execution_evidence = {"cells": 1, "tool_calls": 0}
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    return cfg, hub, runner, store, fid


@pytest.mark.stubbed_backend
def test_the_turn_ends_with_its_answer_and_the_verdict_follows(monkeypatch, tmp_path):
    reviewer = _HeldReviewer()
    _cfg, hub, runner, store, fid = _turn_runner(monkeypatch, tmp_path, reviewer)

    result = runner.run_message(fid, "default", "Fit the IC50 curves")

    # The turn is over while the Reviewer has not answered.
    assert result["status"] == "completed"
    assert store.get_frame(fid)["status"] == "done"
    [card] = _review_cards(store, fid)
    assert card["status"] == "running"
    assert runner.review_call_inflight(fid) is True
    assert _wait(lambda: reviewer.evidence)
    # What it reads was gathered in the turn: a later turn's output is not it.
    runner._state(fid, "default").dispatcher.last_output = {"summary": "next turn"}
    reviewer.release.set()
    assert runner.reviews.join_background(fid)

    [card] = _review_cards(store, fid)
    assert card["status"] == "done"
    assert reviewer.evidence[0]["submitted_output"] == {"summary": "IC50 is 3.2 uM."}
    assert runner.review_call_inflight(fid) is False
    kinds = [
        ("end" if e.get("type") == "frame_update" else e.get("status"))
        for e in hub.events
        if e.get("step_id") == card["step_id"]
        or (e.get("type") == "frame_update" and e.get("status") == "completed")
    ]
    # Opened in the turn, ended after it.
    assert kinds == ["running", "end", "done"]


@pytest.mark.stubbed_backend
def test_the_next_turns_stop_does_not_cancel_it(monkeypatch, tmp_path):
    reviewer = _HeldReviewer()
    _cfg, _hub, runner, store, fid = _turn_runner(monkeypatch, tmp_path, reviewer)
    runner.run_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: reviewer.evidence)

    # The session's Stop signal, as the next turn's Stop sets it.
    runner._state(fid, "default").cancel.set()
    with runner._lock:
        runner.reviews.cancel_locked(fid)
    # Longer than the review's wait looks at its cancel signal (0.2 s).
    time.sleep(0.6)
    [card] = _review_cards(store, fid)
    assert card["status"] == "running"
    reviewer.release.set()
    assert runner.reviews.join_background(fid)

    [card] = _review_cards(store, fid)
    assert card["status"] == "done"
    assert card["output"]["verdict"] == "pass"


@pytest.mark.stubbed_backend
def test_closing_the_session_cancels_it(monkeypatch, tmp_path):
    reviewer = _HeldReviewer({"verdict": "issues", "issues": [dict(_FINDING)]})
    _cfg, _hub, runner, store, fid = _turn_runner(monkeypatch, tmp_path, reviewer)
    submitted: list[str] = []
    original_submit = runner.submit_message
    monkeypatch.setattr(
        runner,
        "submit_message",
        lambda root, project, text, *a, **k: submitted.append(text)
        or original_submit(root, project, text, *a, **k),
    )
    runner.run_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: reviewer.evidence)

    assert runner.cancel_review(fid)["ok"] is True
    assert runner.reviews.join_background(fid)
    [card] = _review_cards(store, fid)
    assert card["status"] == "cancelled"
    assert card["output"]["provider_call"] == "finishing"
    reviewer.release.set()
    assert _wait(
        lambda: _review_cards(store, fid)[0]["output"].get("provider_call")
        == "finished"
    )
    # Its findings go nowhere: the session is going away.
    assert submitted == []


def test_a_second_review_of_the_session_waits_for_the_first(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    reviewer = _HeldReviewer()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)

    def prepared():
        return runner.reviews.prepare(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
        )

    first, second = prepared(), prepared()
    done: list[str] = []
    runner.reviews.start_background(first, on_done=lambda r: done.append(r["step_id"]))
    runner.reviews.start_background(second, on_done=lambda r: done.append(r["step_id"]))
    assert _wait(lambda: len(reviewer.evidence) == 1)
    time.sleep(0.3)
    # The second has not asked yet, and has not failed either.
    assert len(reviewer.evidence) == 1
    assert {c["status"] for c in _review_cards(store, fid)} == {"running"}

    reviewer.release.set()
    assert runner.reviews.join_background(fid)
    assert reviewer.overlapped is False
    assert done == [first.step_id, second.step_id]
    assert [c["status"] for c in _review_cards(store, fid)] == ["done", "done"]


def test_it_waits_for_a_review_a_person_asked_for(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    store.add_message(root_frame_id=fid, role="user", content="request")
    reviewer = _HeldReviewer()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    manual = runner.submit_review(fid, "default")
    assert _wait(lambda: len(reviewer.evidence) == 1)

    runner.reviews.start_background(
        runner.reviews.prepare(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
        )
    )
    time.sleep(0.6)
    # Waiting, not failed: it asks once the manual review is through.
    assert len(reviewer.evidence) == 1
    assert [c["status"] for c in _review_cards(store, fid)] == ["running", "running"]
    reviewer.release.set()
    assert manual.wait_result()["status"] == "completed"
    assert runner.reviews.join_background(fid)
    assert reviewer.overlapped is False
    assert [c["status"] for c in _review_cards(store, fid)] == ["done", "done"]


def test_it_lets_a_manual_review_still_waiting_for_the_session_go_first(
    monkeypatch, tmp_path
):
    """A review asked for during a turn waits for the turn to let go of the
    session, and then asks at once: had the turn's own review taken the call
    first, the manual one would have failed as "still finishing"."""
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    reviewer = _HeldReviewer()
    reviewer.release.set()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    with runner._lock:
        runner.reviews.operations[fid] = threading.Event()
    runner.reviews.start_background(
        runner.reviews.prepare(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
        )
    )
    time.sleep(0.6)
    assert reviewer.evidence == []
    with runner._lock:
        runner.reviews.operations.pop(fid)
    assert runner.reviews.join_background(fid)
    assert len(reviewer.evidence) == 1
    assert [c["status"] for c in _review_cards(store, fid)] == ["done"]


def test_a_manual_review_is_refused_while_one_finishes(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    store.add_message(root_frame_id=fid, role="user", content="request")
    reviewer = _HeldReviewer()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    runner.reviews.start_background(
        runner.reviews.prepare(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
        )
    )
    with pytest.raises(gateway_mod.GatewayError) as busy:
        runner.submit_review(fid, "default")
    assert busy.value.code == 409
    reviewer.release.set()
    assert runner.reviews.join_background(fid)


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("person_wrote_meanwhile", [False, True])
def test_findings_go_back_only_if_the_session_waited_for_them(
    monkeypatch, tmp_path, person_wrote_meanwhile
):
    reviewer = _HeldReviewer({"verdict": "issues", "issues": [dict(_FINDING)]})
    _cfg, _hub, runner, store, fid = _turn_runner(monkeypatch, tmp_path, reviewer)
    followups: list[str] = []
    monkeypatch.setattr(
        runner,
        "_queue_review_followup",
        lambda st, emit, review, user_text, review_round=1: followups.append(
            review["step_id"]
        ),
    )
    runner.run_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: reviewer.evidence)
    if person_wrote_meanwhile:
        store.add_message(root_frame_id=fid, role="user", content="Plot it too")

    reviewer.release.set()
    assert runner.reviews.join_background(fid)

    [card] = _review_cards(store, fid)
    assert card["output"]["verdict"] == "issues"
    assert followups == ([] if person_wrote_meanwhile else [card["step_id"]])


def test_what_counts_as_the_session_moving_on(tmp_path):
    _cfg, _hub, _runner, store, fid, _st = _review_context(tmp_path)
    store.add_message(root_frame_id=fid, role="user", content="request")
    store.add_message(root_frame_id=fid, role="assistant", content="answer")
    [user] = [m for m in store.list_messages(fid) if m["role"] == "user"]
    since = int(user["seq"])
    idle = {"owner": None, "queued_count": 0, "closed": False}

    def moved(queue, execution_id="turn-1"):
        return session_moved_on(
            store, fid, queue, execution_id=execution_id, since_seq=since
        )

    assert moved(idle) is False
    # The reviewed turn itself may still be finishing: not news.
    assert moved({**idle, "owner": {"execution_id": "turn-1"}}) is False
    assert moved({**idle, "owner": {"execution_id": "turn-2"}}) is True
    assert moved({**idle, "queued_count": 1}) is True
    assert moved({**idle, "closed": True}) is True
    store.add_message(root_frame_id=fid, role="assistant", content="a note")
    assert moved(idle) is False
    store.add_message(root_frame_id=fid, role="user", content="next question")
    assert moved(idle) is True


def test_a_restart_settles_a_card_its_turn_left_behind(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    reviewer = _HeldReviewer()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    prepared = runner.reviews.prepare(
        st,
        hub.emitter(fid),
        user_text="q",
        assistant_text="a",
        artifact_versions_before={},
        cell_count_before=0,
    )
    runner.reviews.start_background(prepared)
    # While it runs, the record names its card; the session itself is done.
    record = json.loads(store.get_setting(BACKGROUND_REVIEWS_SETTING))
    assert record == {prepared.step_id: fid}
    store.update_frame(fid, status="done")

    # The daemon dies here. The next start reads the record.
    settled = settle_background_reviews(store, lambda _fid: "en")
    assert settled == 1
    [card] = _review_cards(store, fid)
    assert card["status"] == "error"
    assert card["output"]["reason"] == "daemon_restart"
    assert json.loads(store.get_setting(BACKGROUND_REVIEWS_SETTING)) == {}

    reviewer.release.set()
    assert runner.reviews.join_background(fid)


def test_a_finished_background_review_leaves_no_record(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    reviewer = _HeldReviewer()
    reviewer.release.set()
    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    runner.reviews.start_background(
        runner.reviews.prepare(
            st,
            hub.emitter(fid),
            user_text="q",
            assistant_text="a",
            artifact_versions_before={},
            cell_count_before=0,
        )
    )
    assert runner.reviews.join_background(fid)
    assert json.loads(store.get_setting(BACKGROUND_REVIEWS_SETTING)) == {}
    assert settle_background_reviews(store, lambda _fid: "en") == 0
    assert [c["status"] for c in _review_cards(store, fid)] == ["done"]
