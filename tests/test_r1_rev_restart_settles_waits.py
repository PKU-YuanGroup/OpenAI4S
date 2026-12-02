"""R1-REV-6: a review or question the daemon was waiting on when it died is settled.

A graceful stop cancels a running review (its card and the turn read
"cancelled"). A daemon that is killed -- a crash, a forced quit, a power cut
-- left the rows as they were, and on the next start nothing moved them: the
review card said "Reviewer" running for good, a question card stayed open
with no one able to answer it (the broker that held it lived in the dead
process), a follow-up's findings stayed "handed back to the agent, being
checked", and a session asking the user stayed ``awaiting_user_response``.
Observed live on a test daemon (kill -9 during a slow review, and during an
open question, then a start on the same data dir).

Start-up reconciliation (``SessionRecoveryService.reconcile_startup``, the
place kernel generations, execution attempts, plans and Auto Mode runs are
already settled) now settles these, in the session's language, and never as
a pass.
"""

from __future__ import annotations

from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from tests.test_review import _cfg, _Hub


def _waiting_session(store, status, text="Fit the IC50 curve"):
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.add_message(root_frame_id=fid, role="user", content=text)
    store.update_frame(fid, status=status)
    return fid


def _restart(tmp_path):
    return gateway_mod.SessionRunner(_cfg(tmp_path), _Hub())


def test_a_review_running_when_the_daemon_died_is_settled_not_passed(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _waiting_session(store, "processing")
    store.add_step(
        step_id="review-dead",
        frame_id=fid,
        kind="review",
        title="Reviewer",
        input={"mode": "auto"},
        status="running",
    )
    _restart(tmp_path)

    [step] = [s for s in store.list_steps(fid) if s["step_id"] == "review-dead"]
    assert step["status"] == "error"
    assert step["output"]["verdict"] == "unavailable"
    assert step["output"]["reason"] == "daemon_restart"
    assert "restarted" in step["output"]["error"]
    assert "nothing was verified" in step["output"]["error"]


def test_a_question_open_when_the_daemon_died_is_closed_and_the_session_ends(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _waiting_session(store, "awaiting_user_response", "用哪种检验？")
    store.add_step(
        step_id="question-dead",
        frame_id=fid,
        kind="question",
        title="Asking you 1 question",
        input={"questions": []},
        status="running",
    )
    _restart(tmp_path)

    [step] = [s for s in store.list_steps(fid) if s["step_id"] == "question-dead"]
    assert step["status"] == "cancelled"
    assert step["output"]["reason"] == "daemon_restart"
    assert "重启" in step["output"]["error"]  # the session is in Chinese
    assert store.get_frame(fid)["status"] == "cancelled"


def test_findings_handed_back_when_the_daemon_died_read_unresolved(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _waiting_session(store, "processing")
    store.add_step(
        step_id="review-handed-back",
        frame_id=fid,
        kind="review",
        title="Reviewer",
        input={"mode": "auto"},
        status="running",
    )
    store.update_step(
        "review-handed-back",
        status="done",
        output={
            "verdict": "issues",
            "issues": [{"title": "IC50 mismatch"}],
            "resolution": {
                "status": "in_progress",
                "items": [{"finding": 1, "outcome": None, "note": ""}],
            },
        },
    )
    _restart(tmp_path)

    [step] = [s for s in store.list_steps(fid) if s["step_id"] == "review-handed-back"]
    assert step["status"] == "done"
    assert step["output"]["verdict"] == "issues"  # the review itself stands
    resolution = step["output"]["resolution"]
    assert resolution["status"] == "unresolved"
    assert [i["outcome"] for i in resolution["items"]] == ["unresolved"]
    assert resolution["turn_status"] == "daemon_restart"


def test_a_finished_session_is_left_alone(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _waiting_session(store, "done")
    store.add_step(
        step_id="review-ok",
        frame_id=fid,
        kind="review",
        title="Reviewer",
        input={"mode": "auto"},
        status="running",
    )
    store.update_step("review-ok", status="done", output={"verdict": "pass"})
    _restart(tmp_path)
    [step] = store.list_steps(fid)
    assert (step["status"], step["output"]) == ("done", {"verdict": "pass"})
    assert store.get_frame(fid)["status"] == "done"
