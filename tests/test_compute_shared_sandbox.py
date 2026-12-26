"""The jobs that share a sandbox must not be told each other's results.

A sandbox provider keeps one sandbox, and every submit wipes its `/work`. A poll read
whatever lay there. So a job that had ended with exit 3, and was asked only after the
next one had run, came back as `succeeded` with exit 0 and the files of the other.

What a poll may say about a job:

  * its own outcome, when nobody was sent to its sandbox after it;
  * that a later job cleared its results. That ends it, or its record would hold a
    slot for good over something nobody can ever read;
  * that it cannot be told, while somebody may have been there. Nothing is collected
    then, and nothing is made up.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from openai4s.compute import states
from openai4s.compute.manager import ComputeError
from openai4s.compute.stage11 import harvest_artifact_receipts
from openai4s.store import get_store
from tests import test_compute_warm_sandbox as warm
from tests.test_compute_cancel_ended_job import _collected, _has_words, _refresh
from tests.test_compute_warm_sandbox import _close, _events, _page, _rent, _row

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

cloud, agent, web = warm.cloud, warm.agent, warm.web


@pytest.fixture
def ask(agent, monkeypatch):
    """Poll a job as the agent, as the page, or after the service was started again."""

    def poll(who: str, job_id: str) -> dict:
        if who == "after a restart":
            # What only the process knew that had submitted the jobs.
            monkeypatch.setattr("openai4s.compute.manager._SENT_TO", {})
        manager = agent if who == "the agent" else _page(agent)
        return manager.result({"job_id": job_id})

    return poll


ANYONE = pytest.mark.parametrize("who", ["the agent", "the page", "after a restart"])


def _collected_for(agent, job_id) -> dict[str, str]:
    root = agent._hpc_root / job_id
    return {p.name: p.read_text() for p in root.rglob("*") if p.is_file()}


def _was_cleared_by(agent, job_id, later) -> bool:
    """The record ends the job for want of an outcome, and names the later job."""
    row = _row(agent, job_id)
    assert (row["status"], row["exit_code"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_NO_EXIT_CODE
    assert row["terminal_at"] and not row["artifact_manifest"]
    assert _has_words(row["reason"])
    assert _events(agent, job_id).count(states.FAILED) == 1
    assert _collected_for(agent, job_id) == {}
    return row["reason"].endswith(later)


def _stays_open(agent, job_id) -> dict:
    row = _row(agent, job_id)
    assert states.is_live(row["status"]), row
    assert row["exit_code"] is None and not row["artifact_manifest"]
    assert _collected_for(agent, job_id) == {}
    return row


# --------------------------------------------------------------------------
# a later job was there
# --------------------------------------------------------------------------


@ANYONE
@pytest.mark.parametrize("over", [True, False])
def test_an_older_job_is_not_given_the_results_of_a_later_one(
    agent, cloud, ask, who, over
):
    older = _rent(agent)
    if over:
        cloud.finish(3, answer_txt="the older job's\n")
    newer = _rent(agent)
    cloud.finish(0, answer_txt="the newer job's\n")
    cloud.ops.clear()

    reply = ask(who, older)

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, None)
    assert reply["output_files"] == reply["featured_files"] == []
    assert cloud.ops == [], "there is nothing of it left to ask for"
    assert _was_cleared_by(agent, older, newer)
    assert reply["reason"] == _row(agent, older)["reason"]
    assert harvest_artifact_receipts(reply, workspace=agent._workspace) == []
    # It holds no slot any more, and what it is told stays what it was told.
    assert agent.status({})["live"] == 1
    again = agent.result({"job_id": older})
    assert (again["status"], again["reason"]) == (reply["status"], reply["reason"])

    reply = ask(who, newer)

    assert (reply["status"], reply["exit_code"]) == (states.SUCCEEDED, 0)
    assert _collected_for(agent, newer) == {"answer.txt": "the newer job's\n"}
    assert agent.status({})["live"] == 0


@pytest.mark.parametrize("comes", ["before the look", "after the files"])
def test_a_later_job_may_come_while_the_older_one_is_asked(agent, cloud, comes):
    """The provider is asked for seconds, and brings the files after that. In the
    second case they are the older job's own. Nothing that this side can see tells
    the two apart."""
    older = _rent(agent)
    cloud.finish(3, answer_txt="the older job's\n")
    page, later = _page(agent), []

    def meanwhile():
        later.append(_rent(agent))
        cloud.finish(0, answer_txt="the newer job's\n")

    (cloud.before if comes == "before the look" else cloud.after)["wait"] = meanwhile

    assert page.result({"job_id": older})["status"] == states.FAILED

    assert _was_cleared_by(agent, older, later[0])
    assert agent.result({"job_id": later[0]})["status"] == states.SUCCEEDED


def test_of_many_jobs_each_is_told_only_of_itself(agent, cloud):
    jobs = [_rent(agent) for _ in range(4)]
    cloud.finish(0, answer_txt="the last job's\n")

    ended = [agent.result({"job_id": job_id})["status"] for job_id in jobs]

    assert ended == [states.FAILED] * 3 + [states.SUCCEEDED]
    assert agent.status({})["live"] == 0
    assert _collected_for(agent, jobs[3]) == {"answer.txt": "the last job's\n"}


def test_a_job_that_was_collected_in_time_keeps_its_results(agent, cloud):
    older = _rent(agent)
    cloud.finish(3, answer_txt="the older job's\n")
    assert agent.result({"job_id": older})["exit_code"] == 3
    _rent(agent)
    cloud.finish(0, answer_txt="the newer job's\n")

    assert _page(agent)._store.get_compute_job(older)["exit_code"] == 3
    assert agent.result({"job_id": older})["exit_code"] == 3
    assert _collected_for(agent, older) == {"answer.txt": "the older job's\n"}


@pytest.mark.parametrize("asked", ["by a poll", "by a cancel"])
def test_the_order_of_two_jobs_does_not_go_by_the_clock(agent, cloud, asked):
    """It is set back now and then, and after that the older job looked like the
    last one."""
    older = _rent(agent)
    store = get_store(agent.cfg.db_path)
    store._compute_jobs._clock_ms = lambda: 1
    newer = _rent(agent)
    cloud.finish(0, answer_txt="the newer job's\n")

    if asked == "by a poll":
        agent.result({"job_id": older})
        assert _was_cleared_by(agent, older, newer)
        assert agent.result({"job_id": newer})["status"] == states.SUCCEEDED
    else:
        agent.cancel({"job_id": older})
        assert _row(agent, older)["status"] == states.CANCELLED
    assert _row(agent, newer)["exit_code"] == 0
    assert _collected_for(agent, older) == {}
    assert _collected_for(agent, newer) == {"answer.txt": "the newer job's\n"}


def test_jobs_that_went_elsewhere_do_not_matter(agent, cloud):
    """However many of them there are, and whatever became of them."""
    job_id = _rent(agent)
    cloud.finish(3, answer_txt="42\n")
    store = get_store(agent.cfg.db_path)
    for n in range(210):
        there = {"provider": "byoc:fake"} if n % 2 else {"provider": "byoc:other"}
        store.create_compute_job(
            job_id=f"job-{n:03}",
            status=states.STAGING,
            owner_key=agent._owner_key,
            **there,
        )
        name = {"sandbox_id": "sbx-9"} if n % 2 else {"sandbox_id": "sbx-1"}
        store.update_compute_job(f"job-{n:03}", status=states.RUNNING, **name)
    # Nobody but its own session can have sent a job there.
    store.create_compute_job(
        job_id="job-theirs", provider="byoc:fake", status="staging", owner_key="/other"
    )

    reply = _page(agent).result({"job_id": job_id})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 3)
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


def test_a_later_job_that_was_refused_leaves_the_results_alone(agent, cloud, ask):
    """It was sent to the same sandbox, and it certainly did not start there."""
    older = _rent(agent)
    cloud.finish(3, answer_txt="the older job's\n")
    cloud.refuse["submit"] = "unauthorized"
    with pytest.raises(ComputeError):
        _rent(agent)

    assert ask("after a restart", older)["exit_code"] == 3
    assert _collected_for(agent, older) == {"answer.txt": "the older job's\n"}


# --------------------------------------------------------------------------
# nobody can tell
# --------------------------------------------------------------------------


@pytest.mark.parametrize("then", ["it gets in", "it is refused"])
def test_while_a_later_job_is_on_its_way_nothing_is_decided(agent, cloud, then):
    older = _rent(agent)
    cloud.finish(3, answer_txt="the older job's\n")
    page, replies = _page(agent), []
    hooks = cloud.before if then == "it is refused" else cloud.after
    hooks["submit"] = lambda: replies.append(page.result({"job_id": older}))
    if then == "it is refused":
        cloud.refuse["submit"] = "unauthorized"
        with pytest.raises(ComputeError):
            _rent(agent)
    else:
        newer = _rent(agent)

    [reply] = replies
    assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
    assert "again" in reply["hint"]
    assert "wait" not in cloud.ops
    # It is about to show, so the record is not made to say that nobody knows.
    row = _stays_open(agent, older)
    assert (row["status"], row["reason"]) == (states.RUNNING, None)

    page.result({"job_id": older})
    if then == "it is refused":
        assert _row(agent, older)["exit_code"] == 3
        assert _collected_for(agent, older) == {"answer.txt": "the older job's\n"}
    else:
        assert _was_cleared_by(agent, older, newer)


@ANYONE
@pytest.mark.parametrize("landed", [True, False])
def test_a_later_submit_without_an_answer_leaves_both_open(
    agent, cloud, ask, who, landed
):
    """What lies there is the first job's or the second one's. Neither is told, and
    both can be ended."""
    first = _rent(agent)
    cloud.finish(3, answer_txt="whose?\n")
    if landed:
        cloud.after["submit"] = _lose_the_answer
    else:
        cloud.refuse["submit"] = "transient"
    with pytest.raises((ComputeError, OSError)):
        _rent(agent)
    cloud.refuse.clear()
    if landed:
        cloud.finish(0, answer_txt="whose?\n")
    [second] = [row["job_id"] for row in warm._rows(agent)[1:]]
    lost_because = _row(agent, second)["reason"]
    cloud.ops.clear()

    for job_id in (first, second):
        reply = ask(who, job_id)
        assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
        assert reply["error_kind"] == "unknown_state"
        assert "cancel" in reply["hint"]

    assert cloud.ops == []
    # The page shows the record, so that says why there is no result.
    assert _has_words(_stays_open(agent, first)["reason"])
    assert _stays_open(agent, second)["reason"] == lost_because
    assert _page(agent).status({})["live"] == 2

    _page(agent).cancel({"job_id": first})

    assert [row["status"] for row in warm._rows(agent)] == [states.CANCELLED] * 2
    # Of the two notes only the one that is still so is kept.
    assert [row["reason"] for row in warm._rows(agent)] == ["", lost_because]


def _lose_the_answer():
    raise OSError("the helper died")


@ANYONE
def test_a_submit_without_an_answer_is_followed_up_in_its_own_sandbox(
    agent, cloud, ask, who
):
    """Nobody else was ever there, so what is found can only be its own."""
    cloud.after["submit"] = _lose_the_answer
    with pytest.raises(OSError):
        _rent(agent)
    [job_id] = [row["job_id"] for row in warm._rows(agent)]
    assert _row(agent, job_id)["status"] == states.UNKNOWN
    assert ask(who, job_id)["status"] == states.RUNNING
    cloud.finish(3, answer_txt="42\n")

    reply = ask(who, job_id)

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 3)
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


def test_a_later_submit_that_a_restart_cut_short_may_have_got_in(agent, cloud, ask):
    first = _rent(agent)
    cloud.finish(0, answer_txt="whose?\n")
    get_store(agent.cfg.db_path).create_compute_job(
        job_id="job-zzz",
        provider="byoc:fake",
        status=states.STAGING,
        owner_key=agent._owner_key,
    )

    assert ask("after a restart", first)["status"] == states.UNKNOWN

    assert _has_words(_stays_open(agent, first)["reason"])
    assert "wait" not in cloud.ops


@pytest.mark.parametrize("unrecorded", ["the older one", "the newer one"])
def test_a_job_that_could_not_be_recorded_counts_too(
    agent, cloud, monkeypatch, unrecorded
):
    """The database was locked when it was claimed. It ran all the same."""

    def locked(**_fields):
        raise sqlite3.OperationalError("database is locked")

    jobs = {}
    for which in ("the older one", "the newer one"):
        with monkeypatch.context() as patched:
            if which == unrecorded:
                store = get_store(agent.cfg.db_path)
                patched.setattr(store, "create_compute_job", locked)
            jobs[which] = _rent(agent)
    older, newer = jobs.values()
    cloud.finish(0, answer_txt="the newer job's\n")
    assert _row(agent, jobs[unrecorded]) is None

    if unrecorded == "the newer one":
        assert _page(agent).result({"job_id": older})["status"] == states.UNKNOWN
        _stays_open(agent, older)
    else:
        assert agent.result({"job_id": older})["status"] == states.FAILED

    assert _collected_for(agent, older) == {}
    assert agent.result({"job_id": newer})["status"] == states.SUCCEEDED
    assert _collected_for(agent, newer) == {"answer.txt": "the newer job's\n"}


@pytest.mark.parametrize("kept", ["the record", "only memory"])
def test_a_submit_that_got_through_is_followed_up_without_its_receipt(
    agent, cloud, ask, monkeypatch, kept
):
    """The receipt could not be written. That it got in is known all the same, and
    what the job before it had left there is gone."""
    _rent(agent)
    cloud.finish(3, answer_txt="the older job's\n")
    monkeypatch.setattr(agent, "_persist_receipt", lambda *_args, **_fields: False)
    if kept == "only memory":
        monkeypatch.setattr(agent, "_persist", lambda *_args, **_fields: None)
    job_id = _rent(agent)
    monkeypatch.undo()
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", cloud)
    cloud.finish(0, answer_txt="42\n")

    reply = ask("the agent" if kept == "only memory" else "after a restart", job_id)

    assert (reply["status"], reply["exit_code"]) == (states.SUCCEEDED, 0)
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


def test_a_manager_that_saw_the_submit_under_way_learns_where_it_went(agent, cloud):
    """A sub-agent's, say, which was made at that moment and stays."""
    others = []
    cloud.before["submit"] = lambda: others.append(_page(agent))
    job_id = _rent(agent)
    cloud.finish(0, answer_txt="42\n")

    assert others[0].result({"job_id": job_id})["status"] == states.SUCCEEDED
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


def test_a_record_that_cannot_be_read_decides_nothing(agent, cloud, monkeypatch):
    first = _rent(agent)
    newer = _rent(agent)
    cloud.finish(0, answer_txt="the newer job's\n")
    page = _page(agent)

    def locked(*_args, **_fields):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(get_store(agent.cfg.db_path), "compute_jobs_in_sandbox", locked)
        with pytest.raises(sqlite3.OperationalError):
            page.result({"job_id": first})
    _stays_open(agent, first)

    page.result({"job_id": first})
    assert _was_cleared_by(agent, first, newer)


@ANYONE
def test_a_job_without_a_sandbox_on_record_is_answered(agent, cloud, ask, who):
    """The provider was asked for a sandbox and nothing came back."""
    cloud.refuse["create"] = "transient"
    with pytest.raises(ComputeError):
        _rent(agent)
    cloud.refuse.clear()
    [row] = warm._rows(agent)

    reply = ask(who, row["job_id"])

    assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
    assert "no sandbox" in reply["reason"]
    assert _stays_open(agent, row["job_id"])["reason"] == row["reason"]


# --------------------------------------------------------------------------
# a stop goes by the same rule
# --------------------------------------------------------------------------


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_collects_a_job_whose_submit_had_no_answer(agent, cloud, stop):
    """It had finished in a sandbox where nobody else ever was. The files go with it,
    and a poll would have brought them."""
    cloud.after["submit"] = _lose_the_answer
    with pytest.raises(OSError):
        _rent(agent)
    [job_id] = [row["job_id"] for row in warm._rows(agent)]
    cloud.finish(0, answer_txt="42\n")

    if stop == "cancel":
        agent.cancel({"job_id": job_id})
    else:
        _close(agent, job_id)

    assert _row(agent, job_id)["status"] == states.SUCCEEDED
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}
    assert cloud.running == []


# --------------------------------------------------------------------------
# through the web application
# --------------------------------------------------------------------------


def test_the_page_says_what_became_of_the_older_job(web, cloud):
    older = web.submit()["job_id"]
    cloud.finish(3, answer_txt="the older job's\n")
    newer = web.submit()["job_id"]
    cloud.finish(0, answer_txt="the newer job's\n")

    status, body = _refresh(web.client, web.frame, older)

    assert status == 200, body
    assert body["status"] == states.FAILED
    assert _has_words(body["reason"]) and body["reason"].endswith(newer)
    assert _collected(web.client, web.frame, older) == []
    assert "answer.txt" not in json.dumps(body)
    assert web.listed()["total_live_count"] == 1

    assert _refresh(web.client, web.frame, newer)[1]["status"] == states.SUCCEEDED
    # And the agent, which had submitted both, is told the same.
    told = web.dispatcher._m_compute_result({"job_id": older})
    assert (told["status"], told["exit_code"]) == (states.FAILED, None)
