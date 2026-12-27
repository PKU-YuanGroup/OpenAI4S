"""The jobs that share a sandbox must not get in each other's way.

A sandbox provider keeps one sandbox for the jobs of a session. They used to share
one directory in there as well, and every submit wiped it. The next job took away the
files of the one before, whether that had finished or not, and a poll of the older job
was given the exit code and the files of the newer one.

Now each job has a directory of its own in the sandbox:

  * its outcome and its files stay there until they are collected, whatever is sent
    there after it, and whatever becomes of that;
  * a stop destroys the sandbox, so all that had finished in there is collected first;
  * the directory of a job that is over goes when the next job is sent there.

A record from before that names no directory. The last part of this file is about
those. What lies there may be another job's, and then nobody is given it.
"""

from __future__ import annotations

import errno
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

from openai4s.compute import manager, safe_archive, states
from openai4s.compute.manager import (
    HARVEST_MARGIN_S,
    MIN_RUN_S,
    ComputeError,
    ComputeManager,
)
from openai4s.compute.stage11 import harvest_artifact_receipts
from openai4s.store import get_store
from openai4s_compute_provider import (
    STAGE_PREFIX,
    ByocError,
    ByocResident,
    _constants,
)
from tests import test_compute_time_limits
from tests import test_compute_warm_sandbox as warm
from tests.test_compute_cancel_ended_job import (
    _collected,
    _has_words,
    _refresh,
    _shown_beside_a_stop,
    _until,
)
from tests.test_compute_warm_sandbox import _close, _events, _page, _rent, _row, _rows

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

cloud, agent, web = warm.cloud, warm.agent, warm.web
#: Sandboxes that are folders of this computer. What runs in there really runs.
folders = test_compute_time_limits.folders

#: The page has a manager that is built from the record for each request. So has the
#: agent, after the service was started again.
ANYONE = pytest.mark.parametrize("who", ["the agent", "the page"])


def _by(agent, who):
    return agent if who == "the agent" else _page(agent)


def _collected_for(agent, job_id) -> dict[str, str]:
    root = agent._hpc_root / job_id
    return {p.name: p.read_text() for p in root.rglob("*") if p.is_file()}


def _ends(agent, *jobs) -> list[tuple]:
    rows = [_row(agent, job_id) for job_id in jobs]
    return [(row["status"], row["exit_code"]) for row in rows]


def _lose_the_answer():
    raise OSError("the helper died")


def _locked(*_args, **_fields):
    raise sqlite3.OperationalError("database is locked")


# --------------------------------------------------------------------------
# each job has its own outcome and its own files
# --------------------------------------------------------------------------


@ANYONE
@pytest.mark.parametrize("asked_first", ["the older", "the newer"])
@pytest.mark.parametrize("had_ended", [True, False])
def test_a_job_is_told_how_it_ended_itself(agent, cloud, who, asked_first, had_ended):
    """And not how the job ended that came after it, with exit 0 and other files."""
    older = _rent(agent)
    if had_ended:
        cloud.finish(3, older, answer_txt="the older job's\n")
    newer = _rent(agent)
    cloud.finish(0, newer, answer_txt="the newer job's\n")
    if not had_ended:
        cloud.finish(3, older, answer_txt="the older job's\n")
    assert cloud.running == ["sbx-1"]

    for job_id in (older, newer) if asked_first == "the older" else (newer, older):
        reply = _by(agent, who).result({"job_id": job_id})
        assert (reply["status"], reply["exit_code"]) == (
            (states.FAILED, 3) if job_id == older else (states.SUCCEEDED, 0)
        )

    assert _ends(agent, older, newer) == [(states.FAILED, 3), (states.SUCCEEDED, 0)]
    assert _collected_for(agent, older) == {"answer.txt": "the older job's\n"}
    assert _collected_for(agent, newer) == {"answer.txt": "the newer job's\n"}
    assert agent.status({})["live"] == 0


def test_a_job_goes_on_while_others_come_and_end(agent, cloud):
    first, second = _rent(agent), _rent(agent)
    cloud.finish(0, second, answer_txt="2\n")
    assert agent.result({"job_id": second})["status"] == states.SUCCEEDED
    third = _rent(agent)

    assert agent.result({"job_id": first})["status"] == states.RUNNING
    assert agent.status({})["live"] == 2

    cloud.finish(0, first, answer_txt="1\n")
    assert agent.result({"job_id": first})["status"] == states.SUCCEEDED
    assert _collected_for(agent, first) == {"answer.txt": "1\n"}
    assert agent.result({"job_id": third})["status"] == states.RUNNING


@pytest.mark.parametrize("at", ["before the submit", "after the submit"])
def test_a_job_is_collected_while_the_next_one_is_sent(agent, cloud, at):
    older = _rent(agent)
    cloud.finish(3, older, answer_txt="42\n")
    page, replies = _page(agent), []
    hooks = cloud.before if at == "before the submit" else cloud.after
    hooks["submit"] = lambda: replies.append(page.result({"job_id": older}))

    newer = _rent(agent)

    assert [reply["exit_code"] for reply in replies] == [3]
    assert _collected_for(agent, older) == {"answer.txt": "42\n"}
    assert _row(agent, newer)["status"] == states.RUNNING


@pytest.mark.parametrize("comes", ["before the look", "after the files"])
def test_the_next_job_comes_while_one_is_collected(agent, cloud, comes):
    """The provider is asked for seconds, and brings the files after that."""
    older = _rent(agent)
    cloud.finish(3, older, answer_txt="the older job's\n")
    page, later = _page(agent), []

    def meanwhile():
        later.append(_rent(agent))
        cloud.finish(0, later[0], answer_txt="the newer job's\n")

    (cloud.before if comes == "before the look" else cloud.after)["wait"] = meanwhile

    assert page.result({"job_id": older})["exit_code"] == 3
    assert agent.result({"job_id": later[0]})["exit_code"] == 0
    assert _collected_for(agent, older) == {"answer.txt": "the older job's\n"}
    assert _collected_for(agent, later[0]) == {"answer.txt": "the newer job's\n"}


@ANYONE
@pytest.mark.parametrize("submit", ["refused", "unanswered", "landed, unanswered"])
def test_a_submit_that_went_wrong_costs_the_job_before_it_nothing(
    agent, cloud, who, submit
):
    """The files were wiped by then. After a refusal the older job said running for
    good, and without an answer nobody could tell whose files were in there."""
    older = _rent(agent)
    cloud.finish(3, older, answer_txt="42\n")
    if submit == "landed, unanswered":
        cloud.after["submit"] = _lose_the_answer
    else:
        kinds = {"refused": "unauthorized", "unanswered": "transient"}
        cloud.refuse["submit"] = kinds[submit]
    with pytest.raises((ComputeError, OSError)):
        _rent(agent)
    cloud.refuse.clear()

    assert _by(agent, who).result({"job_id": older})["exit_code"] == 3

    assert _collected_for(agent, older) == {"answer.txt": "42\n"}
    later = _rows(agent)[-1]["status"]
    assert later == (states.FAILED if submit == "refused" else states.UNKNOWN)


@ANYONE
def test_a_submit_without_an_answer_is_followed_up_where_it_went(agent, cloud, who):
    """What another job left in there says nothing about it."""
    beside = _rent(agent)
    cloud.finish(0, beside, answer_txt="another job's\n")
    cloud.after["submit"] = _lose_the_answer
    with pytest.raises(OSError):
        _rent(agent)
    lost = _rows(agent)[-1]["job_id"]
    assert _by(agent, who).result({"job_id": lost})["status"] == states.RUNNING

    cloud.finish(3, lost, answer_txt="42\n")
    reply = _by(agent, who).result({"job_id": lost})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 3)
    assert _collected_for(agent, lost) == {"answer.txt": "42\n"}


@pytest.mark.parametrize("unrecorded", ["the older one", "the newer one"])
def test_a_job_that_could_not_be_recorded_has_its_own_files_too(
    agent, cloud, monkeypatch, unrecorded
):
    """The database was locked when it was claimed. It ran all the same."""
    jobs = {}
    for which in ("the older one", "the newer one"):
        with monkeypatch.context() as patched:
            if which == unrecorded:
                store = get_store(agent.cfg.db_path)
                patched.setattr(store, "create_compute_job", _locked)
            jobs[which] = _rent(agent)
        cloud.finish(0, jobs[which], answer_txt=f"{which}'s\n")
    assert _row(agent, jobs[unrecorded]) is None

    for which, job_id in jobs.items():
        assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
        assert _collected_for(agent, job_id) == {"answer.txt": f"{which}'s\n"}


def test_a_job_that_could_not_be_recorded_is_over_once_it_was_stopped(
    agent, cloud, monkeypatch
):
    """A poll said to cancel it once more, and the cancel to poll it, in turn."""
    with monkeypatch.context() as patched:
        patched.setattr(get_store(agent.cfg.db_path), "create_compute_job", _locked)
        job_id = _rent(agent)
    cloud.finish(3, job_id, answer_txt="42\n")

    assert agent.cancel({"job_id": job_id})["status"] == states.FAILED
    assert cloud.running == [] and _row(agent, job_id) is None

    told = agent.result({"job_id": job_id})
    assert (told["status"], told["exit_code"]) == (states.FAILED, 3)


@pytest.mark.parametrize("kept", ["the record", "only memory"])
def test_a_submit_that_got_through_is_followed_up_without_its_receipt(
    agent, cloud, monkeypatch, kept
):
    """The receipt could not be written. The record names no more than the directory
    then, and the agent knows the sandbox as well."""
    with monkeypatch.context() as patched:
        patched.setattr(agent, "_persist_receipt", lambda *_args, **_fields: False)
        if kept == "only memory":
            patched.setattr(agent, "_persist", lambda *_args, **_fields: None)
        job_id = _rent(agent)
    cloud.finish(3, job_id, answer_txt="42\n")

    who = agent if kept == "only memory" else _page(agent)

    assert who.result({"job_id": job_id})["exit_code"] == 3
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


@pytest.mark.parametrize("built", ["create", "submit"])
def test_a_manager_that_saw_the_submit_under_way_learns_where_it_went(
    agent, cloud, built
):
    """A sub-agent's, say, which was made at that moment and stays."""
    others = []
    cloud.before[built] = lambda: others.append(_page(agent))
    job_id = _rent(agent)
    cloud.finish(0, job_id, answer_txt="42\n")

    assert others[0].result({"job_id": job_id})["status"] == states.SUCCEEDED
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("built", ["create", "submit"])
def test_such_a_manager_can_stop_the_job_too(agent, cloud, built, stop):
    """It knew of no sandbox, so it refused each time, and the job went on billing."""
    others = []
    cloud.before[built] = lambda: others.append(_page(agent))
    job_id = _rent(agent)

    if stop == "cancel":
        others[0].cancel({"job_id": job_id})
    else:
        closed = others[0].close({"provider": "byoc:fake", "job_ids": [job_id]})
        assert closed["sandbox_released"] is True

    assert cloud.running == []
    assert _row(agent, job_id)["status"] == states.CANCELLED


def test_the_record_says_where_a_job_works_before_it_is_sent(agent, cloud):
    """A restart in the middle of the submit leaves it to look there."""
    seen = []
    cloud.before["create"] = lambda: seen.extend(_rows(agent))
    job_id = _rent(agent)
    assert [row["workdir"] for row in seen] == [f"/work/{job_id}"]


@ANYONE
def test_a_job_without_a_sandbox_on_record_is_answered(agent, cloud, who):
    """The provider was asked for a sandbox and nothing came back."""
    cloud.refuse["create"] = "transient"
    with pytest.raises(ComputeError):
        _rent(agent)
    [row] = _rows(agent)

    reply = _by(agent, who).result({"job_id": row["job_id"]})

    assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
    assert "no sandbox" in reply["reason"]
    after = _row(agent, row["job_id"])
    assert (after["status"], after["reason"]) == (row["status"], row["reason"])


def test_the_page_shows_each_job_with_its_own_files(web, cloud):
    older, newer = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(3, older, older_txt="the older job's\n")
    cloud.finish(0, newer, newer_txt="the newer job's\n")

    for job_id, ended_as, name in (
        (older, states.FAILED, "older.txt"),
        (newer, states.SUCCEEDED, "newer.txt"),
    ):
        status, body = _refresh(web.client, web.frame, job_id)
        assert (status, body["status"]) == (200, ended_as)
        assert _collected(web.client, web.frame, job_id) == [name]
    assert web.listed()["total_live_count"] == 0


# --------------------------------------------------------------------------
# a stop destroys the sandbox of all of them
# --------------------------------------------------------------------------


@ANYONE
@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_collects_all_that_had_finished(agent, cloud, who, stop):
    first, second, third = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, first, answer_txt="1\n")
    cloud.finish(3, second, answer_txt="2\n")
    cloud.ops.clear()
    manager = _by(agent, who)

    if stop == "cancel":
        reply = manager.cancel({"job_id": third})
    else:
        reply = _close(manager, third)

    assert _ends(agent, first, second, third) == [
        (states.SUCCEEDED, 0),
        (states.FAILED, 3),
        (states.CANCELLED, None),
    ]
    assert _collected_for(agent, first) == {"answer.txt": "1\n"}
    assert _collected_for(agent, second) == {"answer.txt": "2\n"}
    assert {job["job_id"] for job in reply["already_terminal"]} == {first, second}
    assert cloud.ops.count("wait:look") == 3
    assert cloud.ops[-1] == "terminate"
    assert cloud.running == []


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_job_that_ends_while_a_stop_collects_another_is_not_lost(agent, cloud, stop):
    """The files of one may take minutes to arrive. The stop had asked about the other
    one before that, and would not ask again."""
    late, ended, target = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="1\n")

    def meanwhile():
        if cloud.requests[-1][1].get("probe_only"):
            cloud.after["wait"] = meanwhile  # that was a question, and no files
        else:
            cloud.finish(3, late, answer_txt="2\n")

    cloud.after["wait"] = meanwhile
    if stop == "cancel":
        agent.cancel({"job_id": target})
    else:
        _close(agent, target)

    assert _ends(agent, late, ended, target) == [
        (states.FAILED, 3),
        (states.SUCCEEDED, 0),
        (states.CANCELLED, None),
    ]
    assert _collected_for(agent, late) == {"answer.txt": "2\n"}
    assert cloud.running == []


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_job_that_ends_while_a_stop_gives_files_up_is_not_lost(agent, cloud, stop):
    """They may break off after minutes as well. For the second time, they go with the
    sandbox, and so did the exit code and the files of a job that had ended by then."""
    late, waits, target = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, waits, answer_txt="1\n")
    cloud.fail[f"wait {waits}"] = "stream reset"
    with pytest.raises(ComputeError):
        agent.cancel({"job_id": target})

    def meanwhile():
        if cloud.requests[-1][1].get("probe_only"):
            cloud.after["wait"] = meanwhile
        else:
            cloud.finish(3, late, answer_txt="2\n")

    cloud.after["wait"] = meanwhile
    if stop == "cancel":
        agent.cancel({"job_id": target})
    else:
        _close(agent, target)

    assert _ends(agent, late, waits, target) == [
        (states.FAILED, 3),
        (states.FAILED, 0),
        (states.CANCELLED, None),
    ]
    reason = _row(agent, waits)["termination_reason"]
    assert reason == states.REASON_OUTPUTS_UNVERIFIED
    assert _collected_for(agent, late) == {"answer.txt": "2\n"}
    assert cloud.running == []


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_job_that_ends_before_a_refresh_brings_other_files_is_not_lost(
    agent, cloud, stop
):
    """The stop could not have the files of another one and would have kept the sandbox
    for them. Then a refresh brought them, and nothing kept it any more."""
    late, ended, target = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="1\n")
    cloud.fail[f"wait {ended}"] = "stream reset"

    def meanwhile():
        if not cloud.requests[-1][1].get("probe_only"):
            cloud.finish(3, late, answer_txt="2\n")
            cloud.fail.clear()
        elif not cloud.fail:  # that was the question about the last of the three
            assert _page(agent).result({"job_id": ended})["exit_code"] == 0
            return
        cloud.after["wait"] = meanwhile

    cloud.after["wait"] = meanwhile
    if stop == "cancel":
        agent.cancel({"job_id": target})
    else:
        _close(agent, target)

    assert _ends(agent, late, ended, target) == [
        (states.FAILED, 3),
        (states.SUCCEEDED, 0),
        (states.CANCELLED, None),
    ]
    assert _collected_for(agent, late) == {"answer.txt": "2\n"}
    assert cloud.running == []


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_collects_a_job_whose_submit_had_no_answer(agent, cloud, stop):
    """The files go with the sandbox, and a poll would have brought them."""
    beside = _rent(agent)
    cloud.after["submit"] = _lose_the_answer
    with pytest.raises(OSError):
        _rent(agent)
    lost = _rows(agent)[-1]["job_id"]
    cloud.finish(0, lost, answer_txt="42\n")

    if stop == "cancel":
        agent.cancel({"job_id": beside})
    else:
        _close(agent, lost)

    assert _ends(agent, beside, lost) == [
        (states.CANCELLED, None),
        (states.SUCCEEDED, 0),
    ]
    assert _collected_for(agent, lost) == {"answer.txt": "42\n"}


def test_files_that_stay_away_keep_the_sandbox_once_and_not_once_each(agent, cloud):
    """The first stop gives nothing up, and the second one all of it. If a stop went
    no further than the first of these jobs, each would take one more."""
    first, second, third = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, first, answer_txt="1\n")
    cloud.finish(3, second, answer_txt="2\n")
    cloud.fail["wait"] = "stream reset"

    with pytest.raises(ComputeError) as refused:
        agent.cancel({"job_id": third})

    assert refused.value.indeterminate is True
    assert first in str(refused.value) and second in str(refused.value)
    assert cloud.running == ["sbx-1"]
    assert agent.cancel({"job_id": third})["status"] == states.CANCELLED
    assert cloud.running == []
    for job_id in (first, second):
        row = _row(agent, job_id)
        assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
        assert "stream reset" in row["reason"] and _has_words(row["reason"])


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_that_was_held_back_says_for_which_job(agent, cloud, stop):
    """It said that its own job "may still be running and billing", and nothing of the one
    that has to be refreshed first."""
    ended, target = _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    cloud.fail[f"wait {ended}"] = "stream reset"

    if stop == "cancel":
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": target})
    else:
        assert _close(agent, ended, target)["sandbox_released"] is False

    note = _row(agent, target)["reason"]
    assert note.startswith("nothing was cancelled") and note.endswith(ended)
    assert _has_words(note)
    # Once somebody has asked about it again, that is history.
    cloud.fail.clear()
    assert agent.result({"job_id": ended})["status"] == states.SUCCEEDED
    assert agent.result({"job_id": target})["status"] == states.RUNNING
    assert _row(agent, target)["reason"] == ""
    assert agent.cancel({"job_id": target}) == {"status": "cancelled"}


@pytest.mark.parametrize("asks", ["result", "cancel", "close"])
def test_files_that_do_not_fit_on_our_own_disk_are_not_lost(
    agent, cloud, monkeypatch, asks
):
    """Their archive was called a bad one, and with that the job was over for good. If a
    stop had asked, the sandbox went as well, with the only copy of them."""
    job_id = _rent(agent)
    cloud.finish(0, job_id, answer_txt="42\n")

    def no_room(path, mode="r", **how):
        if "x" in mode:
            raise OSError(errno.ENOSPC, "No space left on device", str(path))
        return open(path, mode, **how)

    with monkeypatch.context() as patched:
        patched.setattr(safe_archive, "open", no_room, raising=False)
        if asks == "close":
            assert _close(agent, job_id)["sandbox_released"] is False
        else:
            with pytest.raises((ComputeError, OSError), match="No space left"):
                getattr(agent, asks)({"job_id": job_id})

    assert _row(agent, job_id)["status"] == states.RUNNING
    assert cloud.running == ["sbx-1"]
    assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


@pytest.fixture
def on_their_way(cloud, monkeypatch):
    """The first files that are fetched take until the second event is set. The first one
    says that this has begun. A stop does not wait long for another request."""
    monkeypatch.setattr(ComputeManager, "_CANCEL_TIMEOUT_S", 0.5)
    begun, arrive, run = threading.Event(), threading.Event(), cloud._run

    def slowly(op, stage):
        request = json.loads((stage / "req.json").read_text())
        if op == "wait" and not request.get("probe_only") and not begun.is_set():
            begun.set()
            assert arrive.wait(30)
        return run(op, stage)

    monkeypatch.setattr(cloud, "_run", slowly)
    yield begun, arrive
    arrive.set()


def test_files_that_are_on_their_way_are_not_called_lost(web, cloud, on_their_way):
    """A refresh was bringing them back. A cancel of the job beside it waited, and then
    said that they could not be collected and that the next one gives them up."""
    ended, target = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(0, ended, answer_txt="42\n")
    begun, arrive = on_their_way
    refresh = threading.Thread(
        target=_refresh, args=(web.client, web.frame, ended), daemon=True
    )
    refresh.start()
    assert begun.wait(30)

    for _ in range(2):
        status, body = web.press_cancel(target)
        assert status == 202 and body["task"]["status"] == states.RUNNING
        assert body["hint"].startswith("another request is still at work")
        assert _has_words(body["hint"])

    arrive.set()
    refresh.join(30)
    assert _collected(web.client, web.frame, ended) == ["answer.txt"]
    # Once the job has been asked about again, that is history.
    _refresh(web.client, web.frame, target)
    assert web.client.store.get_compute_job(target)["reason"] == ""
    status, body = web.press_cancel(target)
    assert status == 200 and body["outcome"] == "cancel_confirmed"


@pytest.mark.parametrize("files", ["did not come", "are on their way"])
def test_a_sandbox_that_was_kept_for_another_job_is_not_to_be_stopped(
    web, cloud, on_their_way, files
):
    """The job that was to be cancelled had ended, so the answer was that its sandbox "may
    still be billing". For that the page sends the reader to the provider's console, to
    stop it there, and the files that it had been kept for would have been lost."""
    asked, other = web.submit()["job_id"], web.submit()["job_id"]
    for job_id in (asked, other):
        cloud.finish(0, job_id, answer_txt="42\n")
    begun, arrive = on_their_way
    refresh = threading.Thread(
        target=_refresh, args=(web.client, web.frame, other), daemon=True
    )
    if files == "did not come":
        begun.set()
        cloud.fail[f"wait {other}"] = "stream reset"
    else:
        refresh.start()
        assert begun.wait(30)

    status, body = web.press_cancel(asked)

    assert status == 202 and body["reason"] == states.REASON_SANDBOX_UNCONFIRMED
    assert body["task"]["status"] == states.SUCCEEDED and cloud.running == ["sbx-1"]
    assert _has_words(body["hint"])
    if files == "did not come":
        assert "was kept" in body["hint"] and body["hint"].endswith(f": {other}")
        cloud.fail.clear()
        _refresh(web.client, web.frame, other)
    else:
        assert "another request is still at work on it" in body["hint"]
        arrive.set()
        refresh.join(30)
    assert _collected(web.client, web.frame, other) == ["answer.txt"]


@pytest.mark.parametrize("beside_it", ["has ended too", "still runs"])
@pytest.mark.parametrize("files", ["were on their way", "did not come at first"])
def test_a_sandbox_is_not_kept_for_files_that_have_arrived_meanwhile(
    web, cloud, on_their_way, monkeypatch, files, beside_it
):
    """A cancel could not have them, and turned to the next job. Then a refresh brought
    them. The sandbox was kept all the same, with nothing in it to wait for, and went on
    billing. The hint named the job itself as another one to refresh, or said to wait.
    """
    asked, beside = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(0, asked, answer_txt="42\n")
    if beside_it == "has ended too":
        cloud.finish(0, beside, answer_txt="43\n")
    begun, arrive = on_their_way
    refresh = threading.Thread(
        target=_refresh, args=(web.client, web.frame, asked), daemon=True
    )
    if files == "were on their way":
        refresh.start()
        assert begun.wait(30)
    else:
        begun.set()
        cloud.fail[f"wait {asked}"] = "stream reset"
    look, live = ComputeManager._look_in_sandbox, ComputeManager._live_jobs_in

    def in_this_order(self, *where):
        return sorted(live(self, *where), key=lambda job: job["job_id"] != asked)

    def looks(self, pid, job, timeout_s):
        if job["job_id"] == beside and not arrive.is_set():
            cloud.fail.clear()
            arrive.set()
            if files == "did not come at first":
                refresh.start()
            refresh.join(30)
            assert _collected(web.client, web.frame, asked) == ["answer.txt"]
        return look(self, pid, job, timeout_s)

    monkeypatch.setattr(ComputeManager, "_live_jobs_in", in_this_order)
    monkeypatch.setattr(ComputeManager, "_look_in_sandbox", looks)

    status, body = web.press_cancel(asked)

    assert arrive.is_set() and cloud.running == []
    # It had ended before, as after any cancel that finds that.
    assert status == 409 and body["task"]["status"] == states.SUCCEEDED
    row = web.client.store.get_compute_job(beside)
    if beside_it == "has ended too":
        assert row["status"] == states.SUCCEEDED
        assert _collected(web.client, web.frame, beside) == ["answer.txt"]
    else:
        assert row["termination_reason"] == states.REASON_SANDBOX_DESTROYED


def test_a_cancel_does_not_give_up_what_another_one_has_just_missed(
    agent, cloud, monkeypatch
):
    """It had begun before that one wrote down that the files did not arrive. To this one
    it was the second time, and they were lost, although nobody had been told."""
    ended, target = _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    cloud.fail[f"wait {ended}"] = "stream reset"
    page, look, first = _page(agent), ComputeManager._is_destroyed, []

    def after_the_other_one(self, *at):
        if self is page and not first:
            first.append(True)
            with pytest.raises(ComputeError, match="stream reset"):
                agent.cancel({"job_id": target})
        return look(self, *at)

    monkeypatch.setattr(ComputeManager, "_is_destroyed", after_the_other_one)
    with pytest.raises(ComputeError, match="stream reset"):
        page.cancel({"job_id": target})

    assert first and cloud.running == ["sbx-1"]
    assert page.cancel({"job_id": target})["status"] == states.CANCELLED
    assert cloud.running == []


@pytest.mark.parametrize("fails", ["wait:look", "wait"])
def test_one_job_that_cannot_be_collected_costs_the_others_nothing(agent, cloud, fails):
    first, second, third = _rent(agent), _rent(agent), _rent(agent)
    for job_id in (first, second, third):
        cloud.finish(0, job_id, answer_txt="42\n")
    cloud.fail[f"{fails} {first}"] = "stream reset"

    if fails == "wait":
        with pytest.raises(ComputeError, match=first):
            agent.cancel({"job_id": third})
        assert cloud.ops.count("wait") == 3, "once for each: it may be large"
    else:
        # It could not even be asked, and that must not keep a sandbox running.
        assert agent.cancel({"job_id": third})["released"] == [first]
        assert _was_not_asked_about(agent, first)

    assert _ends(agent, second, third) == [(states.SUCCEEDED, 0)] * 2
    assert _collected_for(agent, second) == {"answer.txt": "42\n"}


@pytest.fixture
def hangs(monkeypatch):
    """The jobs about which the provider gives no answer. Each question then takes all
    the time that it is given, by a clock that nothing else moves on. Holds those times
    under `None`."""
    about: dict = {None: []}
    run, now = ComputeManager._run_helper, [0.0]

    def wait(seconds):
        now[0] += seconds

    def answer(self, prov, op, request, *rest, **limits):
        if op != "wait" or request["workdir"].rpartition("/")[2] not in about:
            return run(self, prov, op, request, *rest, **limits)
        about[None].append(limits["timeout"])
        wait(limits["timeout"])
        raise ComputeError("killed at its deadline", indeterminate=True)

    clock = vars(time) | {"monotonic": lambda: now[0], "sleep": wait}
    monkeypatch.setattr(ComputeManager, "_run_helper", answer)
    monkeypatch.setattr(manager, "time", types.SimpleNamespace(**clock))
    return about


#: All the time that there is, for two questions.
_TWICE = [ComputeManager._CANCEL_TIMEOUT_S] * 2


def _was_not_asked_about(agent, job_id) -> bool:
    row = _row(agent, job_id)
    assert row["status"] == states.CANCELLED
    assert _has_words(row["reason"]) and _shown_beside_a_stop(row["reason"])
    return "did not answer" in row["reason"]


def test_a_provider_that_hangs_is_not_asked_about_each_job(agent, cloud, hangs):
    """The sandbox bills. But what is on record then must not read as if it were known
    that these jobs had not ended."""
    jobs = [_rent(agent) for _ in range(4)]
    hangs |= dict.fromkeys(jobs)

    assert agent.cancel({"job_id": jobs[3]})["released"] == jobs[:3]

    assert hangs[None] == _TWICE
    assert all(_was_not_asked_about(agent, job_id) for job_id in jobs)
    assert cloud.running == []


def test_a_job_that_is_alone_has_all_the_time_there_is_for_one(agent, hangs):
    """`docker version` can take 25 s on a busy computer. A job that was asked about for
    22 s, and once, went on record as cancelled, with all that it had done."""
    job_id = _rent(agent)
    hangs[job_id] = None

    assert agent.cancel({"job_id": job_id}) == {"status": "cancelled"}

    assert hangs[None] == _TWICE
    assert _was_not_asked_about(agent, job_id)


def test_one_question_without_an_answer_does_not_use_up_the_time(agent, cloud, hangs):
    silent, ended, target = _rent(agent), _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    hangs[silent] = None

    assert agent.cancel({"job_id": target})["released"] == [silent]

    assert _ends(agent, ended) == [(states.SUCCEEDED, 0)]
    assert _collected_for(agent, ended) == {"answer.txt": "42\n"}
    assert _was_not_asked_about(agent, silent)
    assert _row(agent, target)["reason"] == ""


def test_a_job_that_gave_no_answer_comes_after_all_the_others(agent, cloud, hangs):
    """It used up the time again, before one was asked about that had ended meanwhile.
    That one went on record as cancelled, and what it had done was lost."""
    silent, late, ended, target = (_rent(agent) for _ in range(4))
    hangs[silent] = None
    cloud.finish(0, ended, answer_txt="1\n")

    def meanwhile():
        if cloud.requests[-1][1].get("probe_only"):
            cloud.after["wait"] = meanwhile  # that was a question, and no files
        else:
            cloud.finish(3, late, answer_txt="2\n")

    cloud.after["wait"] = meanwhile

    agent.cancel({"job_id": target})

    assert _ends(agent, late, ended) == [(states.FAILED, 3), (states.SUCCEEDED, 0)]
    assert _collected_for(agent, late) == {"answer.txt": "2\n"}
    assert _was_not_asked_about(agent, silent)
    assert cloud.running == []


@pytest.mark.parametrize("then", ["it had ended", "it is running"])
def test_a_job_that_gave_no_answer_is_asked_about_again(agent, cloud, then):
    """There is time for that while the files of another one arrive."""
    first, second, target = _rent(agent), _rent(agent), _rent(agent)
    ended = then == "it had ended"
    for job_id in (first, second) if ended else ():
        cloud.finish(0, job_id, answer_txt="42\n")
    cloud.before["wait"] = _lose_the_answer  # once

    agent.cancel({"job_id": target})

    end = (states.SUCCEEDED, 0) if ended else (states.CANCELLED, None)
    assert _ends(agent, first, second) == [end] * 2
    # In the end each of them has answered.
    assert [_row(agent, job)["reason"] for job in (first, second, target)] == [""] * 3


def test_a_job_that_never_answers_is_asked_about_twice(agent, cloud):
    """Even if no time is lost over it. The sandbox bills, and the others wait."""
    jobs = [_rent(agent) for _ in range(3)]
    cloud.refuse["wait"] = "transient"
    cloud.ops.clear()

    agent.cancel({"job_id": jobs[0]})

    assert cloud.ops.count("wait") == 2 * len(jobs)
    assert all(_was_not_asked_about(agent, job_id) for job_id in jobs)


def test_a_stop_does_not_ask_about_every_job_after_each_that_it_collects(agent, cloud):
    """Each question takes a second or two, and all the while the sandbox bills."""
    agent.set_concurrency({"max_concurrent": 20})
    running, ended = ([_rent(agent) for _ in range(8)] for _ in range(2))
    for job_id in ended:
        cloud.finish(0, job_id, answer_txt="42\n")
    cloud.ops.clear()

    agent.cancel({"job_id": running[-1]})

    assert _ends(agent, *ended) == [(states.SUCCEEDED, 0)] * 8
    assert _ends(agent, *running) == [(states.CANCELLED, None)] * 8
    assert cloud.ops.count("wait:look") <= 24, "it was 80"


# --------------------------------------------------------------------------
# what is over is cleared away
# --------------------------------------------------------------------------


def _directories(cloud) -> set[str]:
    return {Path(name).name for name in cloud.sandboxes["sbx-1"]}


def _cleared(cloud) -> list[str]:
    """What the last submit asked to be cleared away."""
    sent = [request for op, request in cloud.requests if op == "submit"]
    return [Path(name).name for name in sent[-1]["clear"]]


def test_a_directory_goes_with_the_first_submit_after_its_job_was_collected(
    agent, cloud
):
    """Or a sandbox that is used all day fills up. Whatever may still be wanted
    stays: a job that runs, one that nobody has asked about yet, and one whose
    submit had no answer."""
    ours, the_pages, waits = _rent(agent), _rent(agent), _rent(agent)
    cloud.refuse["submit"] = "transient"
    with pytest.raises(ComputeError):
        _rent(agent)
    cloud.refuse.clear()
    for exit_code, job_id in ((0, ours), (3, the_pages), (0, waits)):
        cloud.finish(exit_code, job_id, answer_txt="42\n")
    agent.result({"job_id": ours})
    assert _directories(cloud) == {ours, the_pages, waits}

    fourth = _rent(agent)
    assert _cleared(cloud) == [ours]
    assert _directories(cloud) == {the_pages, waits, fourth}

    _page(agent).result({"job_id": the_pages})
    fifth = _rent(agent)
    assert _cleared(cloud) == [the_pages], "each is cleared away once"
    assert _directories(cloud) == {waits, fourth, fifth}
    assert agent.result({"job_id": waits})["status"] == states.SUCCEEDED


def test_only_a_directory_that_this_app_names_is_cleared_away(agent, cloud):
    """Whatever else is on record there, the helper would refuse it, and with it every
    job that is sent to this sandbox."""
    first = _rent(agent)
    cloud.finish(0, first, answer_txt="42\n")
    agent.result({"job_id": first})
    with agent._store._lock, agent._store._conn as db:
        db.execute("UPDATE compute_jobs SET workdir='/work' WHERE job_id=?", (first,))

    _rent(agent)

    assert _cleared(cloud) == []


def test_what_could_not_be_cleared_away_is_tried_again(agent, cloud):
    first = _rent(agent)
    cloud.finish(0, first, answer_txt="42\n")
    agent.result({"job_id": first})
    for kind in ("unauthorized", "transient"):
        cloud.refuse["submit"] = kind
        with pytest.raises(ComputeError):
            _rent(agent)
        assert _cleared(cloud) == [first]
    cloud.refuse.clear()

    _rent(agent)
    assert _cleared(cloud) == [first]
    _rent(agent)
    assert _cleared(cloud) == []


def test_only_the_sandbox_that_a_job_goes_to_is_cleared(agent, cloud):
    first = _rent(agent)
    cloud.finish(0, first, answer_txt="42\n")
    agent.result({"job_id": first})
    cloud.expire()
    _rent(agent)
    assert cloud.running == ["sbx-2"]
    assert _cleared(cloud) == []


def test_a_job_does_not_fail_over_what_is_on_record_of_the_others(
    agent, cloud, monkeypatch
):
    first = _rent(agent)
    cloud.finish(0, first, answer_txt="42\n")
    agent.result({"job_id": first})
    store = get_store(agent.cfg.db_path)
    monkeypatch.setattr(store, "compute_jobs_in_sandbox", _locked)

    second = _rent(agent)

    assert _cleared(cloud) == []
    cloud.finish(0, second, answer_txt="43\n")
    assert agent.result({"job_id": second})["status"] == states.SUCCEEDED
    assert _collected_for(agent, second) == {"answer.txt": "43\n"}


# --------------------------------------------------------------------------
# with the helper, the wrapper and the commands as they are
# --------------------------------------------------------------------------


def _send(session, command: str, **spec) -> str:
    spec = {"provider": "byoc:folders", "command": command, **spec}
    return session.submit(spec)["job_id"]


def _work(folders, session, job_id) -> Path:
    """What is `/work` in the sandbox of this job."""
    return folders.sandboxes / _row(session, job_id)["sandbox_id"] / "work"


def _wait_for(work: Path, *jobs: str) -> None:
    for job_id in jobs:
        _until((work / job_id / ".phase").exists, f"the end of {job_id}")


@pytest.mark.parametrize(
    "ends", ["before the next is sent", "after the next has ended"]
)
def test_two_jobs_work_side_by_side(folders, ends):
    """Each with its own input, output, logs and exit code, all under the same names.
    And with its own secrets, which are hidden in what an answer quotes of its logs."""
    session = folders("ws")
    waits = "for _ in $(seq 400); do [ -e ../go ] && break; sleep 0.05; done; "
    work, jobs = None, {}
    for word, command in (
        ("older", ("" if ends.startswith("before") else waits) + "{}; exit 3"),
        ("newer", "{}"),
    ):
        given = session._workspace / word
        given.mkdir(parents=True)
        (given / "input.txt").write_text(f"{word}\n")
        # OSW_JOB is a name that the wrapper needs for itself.
        (given / "job.env").write_text(f"HF_TOKEN=hf_of_the_{word}_job\nOSW_JOB=its\n")
        jobs[word] = _send(
            session,
            command.format("cat input.txt | tee out/answer.txt; echo $HF_TOKEN >&2"),
            inputs=[
                {"src": str(given / "input.txt"), "dst_filename": "input.txt"},
                {"src": str(given / "job.env"), "dst_filename": ".job_env"},
            ],
        )
        work = _work(folders, session, jobs[word])
        if word == "newer" or ends.startswith("before"):
            _wait_for(work, jobs[word])
    (work / "go").touch()
    _wait_for(work, jobs["older"])
    assert len([*folders.sandboxes.iterdir()]) == 1

    for word, end in (("older", (states.FAILED, 3)), ("newer", (states.SUCCEEDED, 0))):
        reply = session.result({"job_id": jobs[word]})
        assert (reply["status"], reply["exit_code"]) == end
        assert (reply["stdout_tail"], reply["stderr_tail"]) == (f"{word}\n", "***\n")
        assert _collected_for(session, jobs[word]) == {
            "answer.txt": f"{word}\n",
            "stdout.log": f"{word}\n",
            "stderr.log": f"hf_of_the_{word}_job\n",
        }


def test_only_the_directories_of_jobs_that_are_over_go(folders):
    """What a job puts beside them is there for the next one, and is not collected."""
    session = folders("ws")
    first = _send(session, "echo 42 > ../kept.txt")
    work = _work(folders, session, first)
    _wait_for(work, first)
    assert session.result({"job_id": first})["status"] == states.SUCCEEDED

    second = _send(session, "cp ../kept.txt out/answer.txt")
    _wait_for(work, second)

    assert {entry.name for entry in work.iterdir()} == {"kept.txt", second}
    session.result({"job_id": second})
    assert _collected_for(session, second)["answer.txt"] == "42\n"


@pytest.mark.parametrize(
    "command, there",
    [
        ("mkdir results; echo 42 > results/answer.txt", "results/answer.txt"),
        # An archive with a link in it is refused as a whole.
        ("echo 42 > out/42.txt; ln -s 42.txt out/answer.txt", "out/answer.txt"),
        ("echo 42 > out/42.txt; ln -s 42.txt out/answer.txt; exit 3", "out/answer.txt"),
        ("echo 42 > answer.txt; rm -r out", "answer.txt"),
    ],
    ids=["beside out", "a link", "a link, then an error", "no archive"],
)
def test_files_that_did_not_arrive_are_there_for_the_next_job(folders, command, there):
    """To look for them takes another job, and the submit of that one deleted them."""
    session = folders("ws")
    first = _send(session, command, outputs=["*.txt"])
    work = _work(folders, session, first)
    _wait_for(work, first)
    reply = session.result({"job_id": first})
    exit_code = 3 if command.endswith("exit 3") else 0
    assert (reply["status"], reply["exit_code"]) == (states.FAILED, exit_code)
    assert f"/work/{first}" in reply["hint"]
    # The page may have asked first.
    assert session.result({"job_id": first})["hint"] == reply["hint"]
    assert not (work / first / "out.tar.gz.tmp").exists(), "it takes up room"

    for wrong_path in ("no/", ""):
        copy = f"cp ../{first}/{wrong_path}{there} out/"
        second = _send(session, copy, outputs=["*.txt"])
        _wait_for(work, second)
        end = session.result({"job_id": second})["status"]
        assert end == (states.FAILED if wrong_path else states.SUCCEEDED)

    assert _collected_for(session, second)["answer.txt"] == "42\n"
    session.close({"provider": "byoc:folders"})
    assert "hint" not in session.result({"job_id": first}), "they went with the sandbox"


def test_what_a_job_had_saved_when_its_time_ran_out_is_kept(folders):
    """Beside `out/`, to go on from. Its record says that the command was stopped and
    nothing went wrong, and the submit of the job that was to go on deleted it."""
    session = folders("ws")
    first = _send(session, "echo 42 > checkpoint; sleep 60", timeout_seconds=2)
    work = _work(folders, session, first)
    _wait_for(work, first)
    reply = session.result({"job_id": first})
    assert reply["status"] == states.TIMED_OUT
    assert f"/work/{first}" in reply["hint"]

    second = _send(session, f"cp ../{first}/checkpoint out/")

    _wait_for(work, second)
    assert session.result({"job_id": second})["status"] == states.SUCCEEDED
    assert _collected_for(session, second)["checkpoint"] == "42\n"


@pytest.mark.parametrize(
    "mark, limit",
    [
        (".deadline_fired", states.REASON_SANDBOX_DEADLINE),
        (".job_timeout_fired", None),
    ],
)
def test_each_job_has_a_mark_of_its_own_when_its_time_ran_out(folders, mark, limit):
    """Its wrapper left that before the exit code. One in `/work` itself says nothing of
    the jobs that have a directory."""
    session = folders("ws")
    stopped, failed = _send(session, "exit 143"), _send(session, "exit 143")
    work = _work(folders, session, stopped)
    _wait_for(work, stopped, failed)
    (work / ".phase").write_text("done:143")
    for directory in (work / stopped, work):
        (directory / mark).touch()
        os.utime(directory / mark, (0, 0))

    session.result({"job_id": stopped})
    session.result({"job_id": failed})

    assert _ends(session, stopped, failed) == [
        (states.TIMED_OUT, 143),
        (states.FAILED, 143),
    ]
    assert _row(session, stopped)["termination_reason"] == limit


@pytest.mark.parametrize(
    "who, left, way_out",
    [
        ("the agent", None, "another job there can copy what you need"),
        ("the agent", 600, "if it is submitted within 9 min"),
        ("the agent", -10, "the next job is likely to destroy that"),
        ("the agent, after a restart", None, "no other job of yours is sent there"),
    ],
)
def test_the_way_to_what_did_not_arrive_does_not_destroy_it(
    agent, cloud, who, left, way_out
):
    """Each time the advice was to copy it with another job. If that job destroys the
    sandbox first, the files are lost, and to one in a new sandbox they are nowhere."""
    job = {"provider": "byoc:fake", "command": "train.py"}
    first = agent.submit({**job, "outputs": ["*.txt"]})["job_id"]
    cloud.finish(0, first)
    if left:
        agent._sandbox_deadlines["fake"] = (
            time.time() + HARVEST_MARGIN_S + MIN_RUN_S + left
        )
    if who != "the agent":
        agent = _page(agent)

    hint = agent.result({"job_id": first})["hint"]

    assert way_out in hint and f"in /work/{first}" in hint
    second = agent.submit(job)["job_id"]
    same = _row(agent, second)["sandbox_id"] == "sbx-1"
    assert same is ("another job there can copy" in hint)
    assert ("sbx-1" in cloud.running) is ("likely to destroy that" not in hint)


@pytest.mark.parametrize("gone", ["stopped", "sandbox", None])
def test_the_way_leads_nowhere_once_the_sandbox_is_known_to_be_out_of_reach(
    agent, cloud, monkeypatch, gone
):
    """A poll of another job had just found that out. The advice was still to send a job
    there. That one got a new sandbox, and failed there."""
    first = agent.submit(
        {"provider": "byoc:fake", "command": "train.py", "outputs": ["*.txt"]}
    )["job_id"]
    cloud.finish(0, first)
    assert "another job there can copy" in agent.result({"job_id": first})["hint"]
    other = _rent(agent)
    if gone:
        monkeypatch.setattr(
            cloud, "_run", lambda *_: {"ok": True, "ready": False, "gone": gone}
        )
    else:
        cloud.refuse["wait"] = "not_found"

    agent.result({"job_id": other})

    hint = agent.result({"job_id": first}).get("hint", "")
    assert "another job there" not in hint
    # `docker cp` reads a container that was stopped too.
    assert ("docker cp" in hint and first in hint) is (gone == "stopped")


def test_a_job_that_fails_again_and_again_does_not_fill_the_sandbox(folders):
    """None of what it promised ever arrives. But its command says itself that it did
    not get there."""
    session = folders("ws")
    for _ in range(3):
        job_id = _send(session, "exit 1", outputs=["*.txt"])
        work = _work(folders, session, job_id)
        _wait_for(work, job_id)
        reply = session.result({"job_id": job_id})
        assert reply["unharvested_outputs"] == ["*.txt"] and "hint" not in reply
        assert [entry.name for entry in work.iterdir()] == [job_id]


def test_a_directory_that_does_not_go_does_not_stop_the_next_job(folders, monkeypatch):
    """Nobody reads what `rm` prints while the upload is fed to it. With a line for
    each file that stays, it would fill the pipe, and nothing would go on."""
    session = folders("ws")
    monkeypatch.setattr(session, "_HELPER_TIMEOUT_S", 60)
    names = "a-file-that-stays-{1..2000}"
    first = _send(session, f"mkdir kept && cd kept && touch {names} && chmod a-w .")
    work = _work(folders, session, first)
    _wait_for(work, first)
    assert session.result({"job_id": first})["status"] == states.SUCCEEDED

    second = _send(session, "echo 42 > out/answer.txt")
    _wait_for(work, second)

    assert session.result({"job_id": second})["status"] == states.SUCCEEDED
    (work / first / "kept").chmod(0o755)  # or pytest cannot delete it


def test_an_upload_that_fails_leaves_nothing_behind(folders, monkeypatch):
    """Nor does it touch what another job has there."""
    session = folders("ws")
    first = _send(session, "echo 42 > out/answer.txt")
    work = _work(folders, session, first)
    _wait_for(work, first)

    def spoil(stage, *_args, **_fields):
        (stage / "in.tar.gz").write_bytes(b"not an archive")

    with monkeypatch.context() as patched:
        patched.setattr(session, "_stage_inputs", spoil)
        with pytest.raises(ComputeError) as refused:
            _send(session, "true")

    assert refused.value.error_kind == "invalid_request"
    assert [entry.name for entry in work.iterdir()] == [first]
    assert session.result({"job_id": first})["status"] == states.SUCCEEDED
    assert _collected_for(session, first)["answer.txt"] == "42\n"


def test_a_manager_from_before_goes_on_as_it_did(folders, monkeypatch):
    """After an upgrade in place it is still in memory, while the helper is read from
    disk each time. It names no directory, and all its jobs use the one."""
    session = folders("ws")
    run = session._run_helper

    def as_before(prov, op, request, *args, **kw):
        request = {k: v for k, v in request.items() if k not in ("workdir", "clear")}
        return run(prov, op, request, *args, **kw)

    monkeypatch.setattr(session, "_run_helper", as_before)
    monkeypatch.setattr(_constants, "STAGE_PREFIX", "openai4s-byoc-stage-")
    for word in ("first", "second"):
        job_id = _send(session, f"echo {word} > out/{word}.txt; touch {word}")
        work = _work(folders, session, job_id)
        _until((work / ".phase").exists, "the job to end")
        assert session.result({"job_id": job_id})["status"] == states.SUCCEEDED
        assert _collected_for(session, job_id)[f"{word}.txt"] == f"{word}\n"
        assert not (work / job_id).exists()
    assert (work / "second").exists() and not (work / "first").exists()


class _Sandbox:
    """One that does whatever it is told, except for the step that fails."""

    token_scrub_regex = re.compile("(?!)")

    def __init__(self, fails: str = ""):
        self.fails, self.done = fails, []

    def read_owner(self, sandbox_id):
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        self.done.append(argv[-1])
        steps = {"upload": "tar -x", "launch": "_openai4s_wrapper"}
        if self.fails and steps[self.fails] in argv[-1]:
            raise ByocError("transient", "the stream broke")
        says = b"openai4s-unpacked" if steps["upload"] in argv[-1] else b"."
        return types.SimpleNamespace(stdout=[says], wait=lambda: 0)


def _ask_helper(sandbox, op, **request):
    helper = ByocResident(sandbox)
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        helper._started_on = stage
        request |= {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        return getattr(helper, f"_op_{op}")(request)


@pytest.mark.parametrize(
    "named",
    [
        "/work",
        "/work/",
        "/work/.",
        "/work/..",
        "/work/../etc",
        "/work/job-1/out",
        "/work/job 1",
        "/work/$(id)",
        "/work/-rf",
        "/work/job-1\n",
        "/etc",
        "/home/job-1",
        "job-1",
        "",
        1,
    ],
)
@pytest.mark.parametrize("asked", ["to run", "to look", "to clear"])
def test_the_helper_takes_only_the_directory_of_a_job(named, asked):
    """The name goes into a shell command, and `rm -rf` is one of them."""
    sandbox = _Sandbox()
    op, request = "submit", {"workdir": named}
    if asked == "to look":
        op = "wait"
    elif asked == "to clear":
        request = {"workdir": "/work/job-2", "clear": ["/work/job-1", named]}

    with pytest.raises(ByocError) as refused:
        _ask_helper(sandbox, op, **request)

    assert refused.value.kind == "invalid_request"
    assert sandbox.done == []


def test_the_helper_follows_the_logs_of_the_job_it_is_asked_for(tmp_path, monkeypatch):
    """The manager does not ask for that yet."""
    lines = os.open(tmp_path / "lines", os.O_WRONLY | os.O_CREAT)
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(fileno=lambda: lines))
    sandbox = _Sandbox()

    _ask_helper(sandbox, "tail", workdir="/work/job-1")

    assert sorted(sandbox.done) == ["/work/job-1/stderr.log", "/work/job-1/stdout.log"]


def test_the_helper_looks_in_work_itself_when_nobody_names_a_job():
    """Nor for the state of many sandboxes at once. All jobs worked there before."""
    sandbox = _Sandbox()

    reply = _ask_helper(sandbox, "probe_many", sandbox_ids=["s"])

    assert [slot["ready"] for slot in reply["results"]] == [True]
    assert "[ -f /work/.phase ]" in sandbox.done[0]


@pytest.mark.parametrize(
    "workdir, fails, undone",
    [
        ("/work/job-1", "upload", ["rm -rf /work/job-1"]),
        # It may be running, and then it needs them. The next look at it tells.
        ("/work/job-1", "launch", []),
        ("/work/job-1", "", ["rm -rf /work/job-1"]),
        # The files of the job before it may still be in there.
        (None, "upload", ["rm -f /work/run.sh"]),
    ],
    ids=["upload", "launch", "no time left", "a manager from before"],
)
def test_a_job_that_was_not_started_leaves_no_files(workdir, fails, undone):
    sandbox = _Sandbox(fails)
    request = {"workdir": workdir}
    if not fails:
        request |= {"min_run_s": 30, "sandbox_deadline_epoch": int(time.time())}
    with pytest.raises(ByocError):
        _ask_helper(sandbox, "submit", **request)
    assert [done for done in sandbox.done if " && " not in done] == undone


# --------------------------------------------------------------------------
# records from before
# --------------------------------------------------------------------------

#: What was on record of a submit that did not go through.
_REFUSED = {
    "status": states.FAILED,
    "termination_reason": states.REASON_SUBMIT_REJECTED,
    "submitted_at": None,
}
_UNANSWERED = {
    "status": states.UNKNOWN,
    "termination_reason": states.REASON_SUBMIT_INDETERMINATE,
    "reason": "the stream broke",
    "submitted_at": None,
}
_CUT_SHORT = {"status": states.STAGING, "sandbox_id": None, "submitted_at": None}


@pytest.fixture
def before(agent, cloud):
    """Puts jobs on record that all worked in `/work`. A job had ended in there."""
    store = get_store(agent.cfg.db_path)
    # One name for each test: this process remembers which sandboxes it destroyed.
    sandbox_id = f"sbx-{agent.cfg.data_dir.name}"
    ended = {"phase": 0, "files": {"answer_txt": "42\n"}}
    cloud.sandboxes[sandbox_id] = {"/work": ended}
    names = (f"job-before-{number}" for number in range(1000))

    def job(**record) -> str:
        job_id = next(names)
        store.create_compute_job(
            job_id=job_id,
            provider=record.pop("provider", "byoc:fake"),
            status=states.STAGING,
            owner_key=record.pop("owner_key", agent._owner_key),
        )
        there = {"sandbox_id": sandbox_id, "status": states.RUNNING, "submitted_at": 1}
        store.update_compute_job(job_id, **{**there, **record})
        return job_id

    return job


@pytest.mark.parametrize("clock", ["goes on", "was set back"])
def test_a_job_from_before_is_not_given_the_results_of_a_later_one(
    agent, cloud, before, clock
):
    """Every submit had wiped `/work`, so its own are gone. Nobody can ever read them,
    and left open it would hold its slot for good."""
    older = before()
    if clock == "was set back":
        get_store(agent.cfg.db_path)._compute_jobs._clock_ms = lambda: 1
    newer = before()

    reply = _page(agent).result({"job_id": older})

    row = _row(agent, older)
    assert (row["status"], row["exit_code"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_NO_EXIT_CODE
    assert row["terminal_at"] and not row["artifact_manifest"]
    assert _has_words(row["reason"]) and row["reason"].endswith(newer)
    assert _events(agent, older).count(states.FAILED) == 1
    assert cloud.ops == [], "there is nothing of it left to ask for"
    assert (reply["status"], reply["exit_code"]) == (states.FAILED, None)
    assert reply["reason"] == row["reason"]
    assert reply["output_files"] == reply["featured_files"] == []
    assert harvest_artifact_receipts(reply, workspace=agent._workspace) == []

    assert _page(agent).result({"job_id": newer})["status"] == states.SUCCEEDED
    assert _collected_for(agent, newer) == {"answer.txt": "42\n"}
    assert _collected_for(agent, older) == {}


def test_a_job_from_before_keeps_an_exit_code_that_was_read(agent, cloud, before):
    """A cancel had read it, and could not collect the files. Then another job came."""
    older = before()
    cloud.fail["wait"] = "stream reset"
    with pytest.raises(ComputeError):
        _page(agent).cancel({"job_id": older})
    before()

    reply = _page(agent).result({"job_id": older})

    row = _row(agent, older)
    assert (row["status"], row["exit_code"]) == (states.FAILED, 0)
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert reply["exit_code"] == 0 and reply["reason"] == row["reason"]
    assert "stream reset" in row["reason"] and _has_words(row["reason"])


@pytest.mark.parametrize(
    "later", [_UNANSWERED, _CUT_SHORT], ids=["no answer", "a restart"]
)
def test_nobody_is_given_what_may_be_of_either_of_two_jobs(agent, cloud, before, later):
    """Nobody knows whether the second one got in there. Neither is told, and a cancel
    ends them."""
    first, second = before(), before(**later)

    for job_id in (first, second):
        reply = _page(agent).result({"job_id": job_id})
        assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
        assert reply["error_kind"] == "unknown_state"

    assert cloud.ops == []
    assert _collected_for(agent, first) == _collected_for(agent, second) == {}
    row = _row(agent, first)
    assert states.is_live(row["status"]) and _has_words(row["reason"])
    assert _row(agent, second)["reason"] == later.get("reason")

    assert _page(agent).cancel({"job_id": first})["status"] == states.CANCELLED

    assert cloud.ops == ["terminate"], "a stop goes by the same rule"
    assert not _row(agent, first)["reason"]
    if later is _UNANSWERED:
        assert _row(agent, second)["status"] == states.CANCELLED


def test_a_poll_leaves_on_record_what_a_stop_has_said(agent, cloud, before):
    """The provider does not know the sandbox. A cancel says so, and that the next one
    gives the jobs up. Then the page asked about this one, wrote that nobody can tell
    whose results are in there, and the next cancel was the first again, each time."""
    first, _second = before(), before(**_UNANSWERED)
    cloud.expire()
    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        _page(agent).cancel({"job_id": first})

    assert _page(agent).result({"job_id": first})["status"] == states.UNKNOWN

    assert "does not know the sandbox" in _row(agent, first)["reason"]
    assert _page(agent).cancel({"job_id": first})["status"] == states.FAILED


def test_a_job_that_was_never_in_there_does_not_matter(agent, cloud, before):
    """However many of them there are, and whatever became of them."""
    job_id = before()
    before(**_REFUSED)
    before(owner_key="/another/session")
    for _ in range(210):
        before(sandbox_id="sbx-9")
    before(provider="byoc:other")
    replies = []
    # And one that is on its way to a sandbox of its own right now.
    cloud.before["create"] = lambda: replies.append(
        _page(agent).result({"job_id": job_id})
    )
    _rent(agent)

    assert [reply["status"] for reply in replies] == [states.SUCCEEDED]
    assert _collected_for(agent, job_id) == {"answer.txt": "42\n"}


def test_a_job_from_before_has_no_directory_to_clear_away(agent, cloud):
    first = _rent(agent)
    cloud.finish(0, first, answer_txt="42\n")
    agent.result({"job_id": first})
    get_store(agent.cfg.db_path).update_compute_job(first, workdir=None)

    _rent(agent)

    assert cloud.running == ["sbx-1"]
    assert _cleared(cloud) == []


def test_a_stop_collects_only_the_last_job_from_before(agent, cloud, before):
    older, newer = before(), before()

    reply = _page(agent).cancel({"job_id": older})

    assert reply["status"] == states.CANCELLED
    assert cloud.ops == ["wait:look", "wait", "terminate"]
    assert _ends(agent, older, newer) == [
        (states.CANCELLED, None),
        (states.SUCCEEDED, 0),
    ]
    assert _collected_for(agent, newer) == {"answer.txt": "42\n"}
    assert _collected_for(agent, older) == {}


def test_a_record_with_another_spelling_of_the_workspace_is_no_exception(
    agent, cloud, before, tmp_path
):
    """From before the data directory moved, for instance, and left a link behind."""
    (tmp_path / "old").symlink_to(tmp_path)
    then = str(tmp_path / "old" / agent._workspace.name)
    older, newer = before(owner_key=then), before(owner_key=then)

    assert _page(agent).result({"job_id": older})["status"] == states.FAILED

    assert _row(agent, older)["reason"].endswith(newer)
    assert _collected_for(agent, older) == {}


def test_a_record_that_cannot_be_read_decides_nothing(
    agent, cloud, before, monkeypatch
):
    older, newer = before(), before()
    page = _page(agent)
    with monkeypatch.context() as patched:
        patched.setattr(
            get_store(agent.cfg.db_path), "compute_jobs_in_sandbox", _locked
        )
        with pytest.raises(sqlite3.OperationalError):
            page.result({"job_id": older})
    assert _ends(agent, older) == [(states.RUNNING, None)]

    page.result({"job_id": older})
    assert _row(agent, older)["reason"].endswith(newer)
