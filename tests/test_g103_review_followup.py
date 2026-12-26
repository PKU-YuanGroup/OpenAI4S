"""G-103: review findings go back to the agent as one follow-up turn.

An automatic review that reported problems ended as a card; the fix loop
needed three default-off switches and only rewrote the answer's text. Now
findings at or above the severity threshold are queued as the input of one
follow-up turn, labelled as review findings, asking the agent to verify each,
fix what is real and save the corrected file as a new version. The agent's
`review_outcomes` settle the card as Fixed, Not reproduced or Unresolved. One
round per user turn: the follow-up is neither reviewed nor followed up.
"""

from __future__ import annotations

import copy
import threading
import time
from types import SimpleNamespace

import pytest

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.server import gateway as gateway_mod
from openai4s.server import review_followup as followup_mod
from openai4s.server.gateway import make_handler
from tests._timing import RENDEZVOUS_TIMEOUT
from tests.test_review import _Hub, _review_cards, _review_context

_ISSUES = [
    {
        "severity": "high",
        "title": "Reported IC50 does not match the table",
        "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
        "evidence": "ic50.csv:4",
    },
    {"severity": "low", "title": "Axis label lacks units", "detail": "x axis"},
    {"severity": "medium", "title": "n is not stated", "detail": "replicates"},
]


def test_findings_at_or_above_the_threshold_are_handed_back():
    review = {"verdict": "issues", "issues": _ISSUES}
    found = followup_mod.qualifying_findings(review, "medium")
    assert [f["id"] for f in found] == [1, 3]
    assert followup_mod.qualifying_findings(review, "high")[0]["id"] == 1
    assert len(followup_mod.qualifying_findings(review, "low")) == 3
    assert (
        followup_mod.qualifying_findings({"verdict": "pass", "issues": []}, "low") == []
    )


def test_the_handoff_asks_to_verify_fix_and_report_each_finding():
    meta = {
        "findings": followup_mod.qualifying_findings(
            {"verdict": "issues", "issues": _ISSUES}, "medium"
        ),
        "language": "en",
    }
    text = followup_mod.followup_text(meta)
    assert text.startswith("Review findings on your last answer")
    assert "new version" in text and "review_outcomes" in text
    assert "Finding 1 (high): Reported IC50 does not match the table" in text
    assert "Evidence: ic50.csv:4" in text
    assert "Finding 3 (medium)" in text and "Finding 2" not in text
    zh = followup_mod.followup_text({**meta, "language": "zh"})
    assert zh.startswith("关于你上一个回答的审核发现") and "发现 1（high）" in zh


def test_the_card_resolution_rule():
    meta = {"findings": [{"id": 1}, {"id": 3}]}

    def completion(*outcomes):
        return {
            "output": {
                "review_outcomes": [
                    {"finding": n, "outcome": o, "note": "checked"} for n, o in outcomes
                ]
            }
        }

    fixed = followup_mod.resolution(
        meta, completion((1, "fixed"), (3, "not_reproduced")), "completed"
    )
    assert fixed["status"] == "fixed"
    assert (
        followup_mod.resolution(
            meta, completion((1, "not_reproduced"), (3, "not_reproduced")), "completed"
        )["status"]
        == "not_reproduced"
    )
    # A finding the agent did not answer stays unresolved.
    partial = followup_mod.resolution(meta, completion((1, "fixed")), "completed")
    assert partial["status"] == "unresolved"
    assert partial["items"][1] == {"finding": 3, "outcome": "unresolved", "note": ""}
    # A follow-up that did not complete resolves nothing.
    failed = followup_mod.resolution(
        meta, completion((1, "fixed"), (3, "fixed")), "failed"
    )
    assert failed["status"] == "unresolved"


def test_finalize_accepts_and_bounds_review_outcomes():
    base = {"summary": "Rechecked", "completion_bullets": ["Rechecked IC50"]}
    ok = {**base, "review_outcomes": [{"finding": 1, "outcome": "fixed", "note": "v2"}]}
    assert validate_finalize_arguments(ok) is None
    bad = {**base, "review_outcomes": [{"finding": 1, "outcome": "probably"}]}
    assert validate_finalize_arguments(bad)
    zero = {**base, "review_outcomes": [{"finding": 0, "outcome": "fixed"}]}
    assert validate_finalize_arguments(zero)


def test_it_is_switchable_off_per_session_and_for_the_instance(tmp_path):
    cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    assert followup_mod.followup_enabled(store, fid) is True
    store.set_setting(followup_mod.MIN_SEVERITY_SETTING, "off")
    assert followup_mod.followup_enabled(store, fid) is False
    store.set_setting(followup_mod.MIN_SEVERITY_SETTING, "high")
    assert followup_mod.followup_enabled(store, fid) is True

    handler = object.__new__(make_handler(cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: {}
    handler._body = lambda: {"review_followup": False}
    handler._json = lambda obj, code=200: replies.append((code, obj))
    handler._api("PATCH", f"/frames/{fid}/review-settings")
    assert replies[-1][1]["review_followup"] is False
    assert followup_mod.followup_enabled(store, fid) is False
    plan = runner.review_followups.plan(
        store,
        fid,
        {"verdict": "issues", "issues": _ISSUES, "step_id": "r-1"},
        "q",
        is_followup_turn=False,
    )
    assert plan is None


def _wait(predicate, timeout=RENDEZVOUS_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.stubbed_backend
def test_a_review_with_findings_queues_one_follow_up_that_settles_the_card(
    monkeypatch, tmp_path
):
    _cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="IC50 session")
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        user = st.messages[-1]["content"]
        turns.append(user)
        if len(turns) == 1:
            visible.append({"at": 1, "text": "IC50 is 3.2 uM."})
            st.last_engine_completion = {
                "output": {"summary": "IC50 is 3.2 uM."},
                "completion_bullets": ["Fitted IC50"],
            }
        else:
            visible.append({"at": 2, "text": "Corrected: 32 uM; saved v2."})
            st.last_engine_completion = {
                "output": {
                    "summary": "Corrected",
                    "review_outcomes": [
                        {"finding": 1, "outcome": "fixed", "note": "report v2"},
                        {
                            "finding": 3,
                            "outcome": "not_reproduced",
                            "note": "n=3 is stated",
                        },
                    ],
                },
                "completion_bullets": ["Corrected the IC50"],
            }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    reviews: list[str] = []

    rechecks: list = []

    def reviewer(evidence, _cfg):
        reviews.append(evidence["user_request"])
        rechecks.append(evidence.get("recheck"))
        return {
            "verdict": "issues",
            "summary": "2 issues",
            "issues": copy.deepcopy(_ISSUES),
        }

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)

    runner.submit_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: len(turns) == 2 and not runner.is_running(fid)), turns
    assert runner.reviews.join_background(fid)
    first = _review_cards(store, fid)[0]["step_id"]

    # The user's turn is reviewed; H-15: the follow-up gets one light re-check
    # of the two findings it was given (against the person's request, H-48),
    # and the re-check's findings are not handed back again.
    assert reviews == ["Fit the IC50 curves", "Fit the IC50 curves"]
    assert rechecks[0] is None
    assert [f["id"] for f in rechecks[1]] == [1, 3]
    assert len(turns) == 2
    assert turns[1].startswith("Review findings on your last answer")
    assert "Finding 2" not in turns[1]

    users = [m for m in store.list_messages(fid) if m.get("role") == "user"]
    assert len(users) == 2
    label = followup_mod.stored_label(users[1])
    # H-10: the label lists the findings the conversation shows in its place.
    assert {k: label[k] for k in ("review_step_id", "findings")} == {
        "review_step_id": first,
        "findings": 2,
    }
    assert [item["id"] for item in label["items"]] == [1, 3]
    assert followup_mod.stored_label(users[0]) is None
    live = [e for e in hub.events if e.get("type") == "user_message"]
    assert live[-1]["review_followup"] == label
    # A reload labels the row the same way.
    handler = object.__new__(make_handler(_cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))
    handler._api("GET", f"/frames/{fid}/messages")
    rows = [m for m in replies[-1][1]["messages"] if m.get("role") == "user"]
    assert "review_followup" not in rows[0]
    assert rows[1]["review_followup"] == label

    [card] = [s for s in store.list_steps(fid) if s.get("step_id") == first]
    resolution = card["output"]["resolution"]
    assert resolution["status"] == "fixed"
    assert [i["outcome"] for i in resolution["items"]] == ["fixed", "not_reproduced"]
    assert card["output"]["verdict"] == "issues"
    updates = [
        e["output"]["resolution"]["status"]
        for e in hub.events
        if e.get("type") == "step_update"
        and e.get("step_id") == first
        and "resolution" in (e.get("output") or {})
    ]
    assert updates == ["in_progress", "fixed"]


@pytest.mark.stubbed_backend
def test_a_follow_up_turn_that_starts_at_once_still_finds_its_findings(
    monkeypatch, tmp_path
):
    """The follow-up's findings are registered before its worker starts.

    They were registered after ``submit_message`` had started the worker,
    about a millisecond before the worker read them. A worker that got there
    first ran the follow-up as a person's turn: it was reviewed in full and
    its findings were handed back again, past the cap of two reviews, and
    the first card stayed "in progress". The test above then counted three
    turns and timed out on a busy runner.
    Here the worker is given that head start whenever it already exists.
    """

    _cfg, _hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="IC50 session")
    store.set_setting(f"review:auto:{fid}", "1")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)
    turns: list[str] = []

    def loop(st, _emit, visible):
        turns.append(st.messages[-1]["content"])
        visible.append({"at": len(turns), "text": f"answer {len(turns)}"})
        st.last_engine_completion = {
            "output": {
                "summary": "Checked",
                "review_outcomes": [
                    {"finding": 1, "outcome": "fixed", "note": "v2"},
                    {"finding": 3, "outcome": "fixed", "note": "n=3"},
                ],
            },
            "completion_bullets": ["Checked the IC50"],
        }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    reviews: list[dict | None] = []

    def reviewer(evidence, _cfg):
        reviews.append(evidence.get("recheck"))
        return {"verdict": "issues", "summary": "2", "issues": copy.deepcopy(_ISSUES)}

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)

    followups = runner.review_followups
    real_take, real_register = followups.take, followups.register
    taken: dict[str, threading.Event] = {}
    taken_lock = threading.Lock()
    head_start = {"given": False}

    def taken_event(request_id) -> threading.Event:
        with taken_lock:
            return taken.setdefault(str(request_id), threading.Event())

    def take(request_id):
        meta = real_take(request_id)
        taken_event(request_id).set()
        return meta

    def register(request_id, meta):
        job = next(
            (j for j in list(runner._jobs.values()) if j.request_id == request_id),
            None,
        )
        if job is not None and job.thread is not None and not head_start["given"]:
            # Its worker is running already: let it read first, once.
            head_start["given"] = True
            taken_event(request_id).wait(10)
        real_register(request_id, meta)

    monkeypatch.setattr(followups, "take", take)
    monkeypatch.setattr(followups, "register", register)

    def settled():
        # A finished turn's review is in flight until it has queued its
        # follow-up, so between the two this is never True.
        return not runner.is_running(fid) and not runner.review_call_inflight(fid)

    runner.submit_message(fid, "default", "Fit the IC50 curves")
    assert _wait(lambda: len(turns) >= 2 and settled()), turns

    assert len(turns) == 2, turns
    assert reviews[0] is None
    assert [f["id"] for f in reviews[1]] == [1, 3]
    assert len(reviews) == 2
    first = _review_cards(store, fid)[0]
    assert first["output"]["resolution"]["status"] == "fixed"
