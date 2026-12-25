"""Refreshing a remote job, and what its record then says.

Nothing polls a remote job, so the page learns how one is doing when a person
presses Refresh. A job whose process was gone, and that had left no exit code,
stayed "running" however often it was refreshed, and nothing said why.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own. Everything here runs with Stage 11 off and on, which
register the collected files in different ways.
"""

from __future__ import annotations

import io

import pytest

from openai4s.compute import registry, states
from openai4s.server import compute_tasks
from tests import test_compute_cancel_ended_job as cancel_tests
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _collected,
    _ended,
    _ends_recorded,
    _Failed,
    _has_words,
    _is_probe,
    _refresh,
    _rent,
    _row,
    _submit,
    _vanished,
)
from tests.test_compute_task_centre import _cancel, _Client

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

# The same machine and the same sandbox provider, as fixtures of this module.
lab, cloud, rented = cancel_tests.lab, cancel_tests.cloud, cancel_tests.rented

THREE_FILES = ["answer.txt", "stderr.log", "stdout.log"]


@pytest.fixture(params=[None, STAGE_11], ids=["default", "stage 11"])
def client(request, tmp_path, monkeypatch):
    if request.param:
        monkeypatch.setenv(request.param, "1")
    made = _Client(tmp_path)
    registry.add_host("lab", data_dir=made.cfg.data_dir)
    yield made
    made.runner.close()


def _registered(client, frame) -> dict[str, int]:
    """Every file on the session's list, with how many versions it has."""
    return {
        artifact["filename"]: len(client.store.list_versions(artifact["artifact_id"]))
        for artifact in client.store.list_artifacts({"root_frame_id": frame})
    }


def _results_of(job_id, names=THREE_FILES) -> dict[str, int]:
    return {f"hpc/{job_id}/{name}": 1 for name in names}


def _says_that_nobody_knows(task) -> bool:
    """The note a person needs: what was found, and what they can do.

    It names the job's directory, since the page itself shortens the job's id.
    """
    note = task.get("reason", "")
    return (
        "no process" in note
        and "no exit code" in note
        and "outcome is not known" in note
        and "cancelling records it as failed" in note
        and note.endswith(f" ~/.openai4s-jobs/{task['job_id']}")
        and _has_words(note)
    )


def test_a_refresh_says_that_the_process_is_gone(client, lab):
    """...and leaves the judgement open: the job may have done all its work."""
    frame = client.session()
    job_id = _vanished(client, lab, frame)

    for _attempt in range(2):
        status, task = _refresh(client, frame, job_id)
        assert status == 200, task
        assert _says_that_nobody_knows(task), task
        assert (task["status"], task["live"]) == (states.RUNNING, True)
        assert "termination_reason" not in task

    # The list says it too, to whoever opens the page later, and says all of it.
    [listed] = client.get(f"/frames/{frame}/compute/tasks")[1]["tasks"]
    assert listed["reason"] == task["reason"]
    assert len(task["reason"]) <= compute_tasks.MAX_TEXT_CHARS
    assert _ends_recorded(client, job_id) == []
    assert _collected(client, frame, job_id) == []
    assert _registered(client, frame) == {}


def test_an_exit_code_that_turns_up_later_still_settles_the_job(client, lab):
    """A shared home directory can show `.rc` a while after it was written."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    exit_code = lab.job_dir(job_id) / ".rc"
    exit_code.rename(exit_code.with_name(".hidden"))
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])

    exit_code.with_name(".hidden").rename(exit_code)
    status, task = _refresh(client, frame, job_id)

    assert (status, task["status"]) == (200, states.SUCCEEDED)
    assert "reason" not in task
    assert _registered(client, frame) == _results_of(job_id)


def _says_to_a_probe(text: bytes):
    """A remote that gives this answer when it is asked how the job is doing."""

    def answer(script, run):
        if not _is_probe(script):
            return None
        reply = _Failed(returncode=0, stderr=b"")
        reply.stdout = io.BytesIO(text)
        return reply

    return answer


def test_the_note_goes_when_the_process_is_there_after_all(client, lab):
    """One name can stand for several login nodes, and a refresh reaches one."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")

    lab.answer = _says_to_a_probe(b"NORC\n")
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])

    lab.answer = lambda script, run: None
    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"]) == (200, states.RUNNING)
    assert "reason" not in task


def test_a_running_job_keeps_the_note_that_its_cancel_was_not_confirmed(client, lab):
    """Only the note about a missing process is taken back by a process."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")

    def no_connection(script, run):
        raise OSError("connection refused")

    lab.answer = no_connection
    assert _cancel(client, frame, job_id)[0] == 202

    lab.answer = lambda script, run: None
    task = _refresh(client, frame, job_id)[1]
    assert task["status"] == states.RUNNING
    assert task["reason"].startswith("cancel could not be confirmed")


@pytest.mark.parametrize("left", ["", "garbage"])
def test_an_exit_code_that_cannot_be_read_gets_the_same_note(client, lab, left):
    """A full disk can leave `.rc` empty. It proves an end and no outcome."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    (lab.job_dir(job_id) / ".rc").write_text(left)
    status, task = _refresh(client, frame, job_id)
    assert (status, task["live"]) == (200, True)
    assert _says_that_nobody_knows(task), task


def test_an_answer_that_cannot_be_read_says_nothing_about_the_process(client, lab):
    """A login profile that prints something makes the answer unreadable. The
    job may well be running, so the page must not say that it is gone."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _says_to_a_probe(b"Welcome to lab\nRUNNING\n")
    status, task = _refresh(client, frame, job_id)
    assert (status, task["live"]) == (200, True)
    assert "reason" not in task
    assert lab.count(_is_probe) == 1


def test_a_sandbox_job_without_a_readable_exit_code_says_so(rented, cloud):
    """The same dead end for a sandbox, which goes on billing meanwhile."""
    job_id = _rent(rented)
    cloud.finish(None)

    assert rented.result({"job_id": job_id})["status"] == states.UNKNOWN

    row = _row(rented, job_id)
    note = row["reason"] or ""
    assert row["status"] == states.RUNNING
    assert "no exit code" in note and "may still be billing" in note
    assert _has_words(note) and len(note) <= compute_tasks.MAX_TEXT_CHARS

    # What it says about a cancel is what a cancel does.
    assert "records the job as failed and destroys the sandbox" in note
    assert rented.cancel({"job_id": job_id})["status"] == states.FAILED
    assert list(cloud.sandboxes.values()) == [None]


def test_a_sandbox_that_went_to_another_job_says_nothing_about_this_one(rented, cloud):
    """Every submit empties a reused sandbox, so what it reports is the other's."""
    first, second = _rent(rented), _rent(rented)
    cloud.finish(None)
    assert len(cloud.sandboxes) == 1

    for job_id in (first, second):
        assert rented.result({"job_id": job_id})["status"] == states.UNKNOWN
    assert not _row(rented, first)["reason"]
    assert "no exit code" in _row(rented, second)["reason"]
