"""Refreshing a remote job, and whose files the ones it brings back are.

Nothing polls a remote job, so the page learns how one is doing when a person
presses Refresh. Two things went wrong there:

  * a job whose process was gone, and that had left no exit code, stayed
    "running" however often it was refreshed, and nothing said why;
  * a refresh registered whatever changed in the workspace meanwhile, so a file
    that a Cell was still writing became a result of the job.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own. What goes through the workbench runs with Stage 11
off and on, which register the collected files in different ways.
"""

from __future__ import annotations

import errno
import io
import os
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from openai4s.compute import registry, states
from openai4s.compute.manager import ComputeManager
from openai4s.server import compute_tasks
from openai4s.server.artifacts import ArtifactManager
from tests import test_compute_cancel_ended_job as cancel_tests
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _at_once,
    _collected,
    _ended,
    _ends_recorded,
    _Failed,
    _has_words,
    _is_probe,
    _is_transfer,
    _refresh,
    _rent,
    _row,
    _source,
    _submit,
    _vanished,
)
from tests.test_compute_task_centre import _cancel, _Client

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

# The same machine and the same sandbox provider, as fixtures of this module.
lab, cloud, rented = cancel_tests.lab, cancel_tests.cloud, cancel_tests.rented

EITHER_STOP = pytest.mark.parametrize(
    "ask", [_refresh, _cancel], ids=["refresh", "cancel"]
)
THREE_FILES = ["answer.txt", "stderr.log", "stdout.log"]


@pytest.fixture(params=[None, STAGE_11], ids=["default", "stage 11"])
def client(request, tmp_path, monkeypatch):
    if request.param:
        monkeypatch.setenv(request.param, "1")
    made = _Client(tmp_path)
    made.stage11 = request.param == STAGE_11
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


# --------------------------------------------------------------------------
# the process is gone and there is no exit code
# --------------------------------------------------------------------------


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


# --------------------------------------------------------------------------
# a refresh registers the files it collected, and no others
# --------------------------------------------------------------------------


@pytest.fixture
def busy_cell(client, monkeypatch):
    """A Cell of the same session that writes a new file at every opportunity.

    Whenever the remote is asked something, whenever the workspace is looked at,
    and right after the job's files arrive. It writes in the job's own folder as
    well, which a Cell may do.
    """
    written: list[Path] = []

    def write(folder: Path, name: str = "draft") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        written.append(folder / f"{name}-{len(written)}.txt")
        written[-1].write_text("a Cell is still writing this")

    look, publish = ArtifactManager.snapshot, ComputeManager._publish_harvest

    def snapshot(self, workspace, *args, **kwargs):
        seen = look(self, workspace, *args, **kwargs)
        write(Path(workspace))
        return seen

    def published(self, staging, dest):
        publish(self, staging, dest)
        write(dest)
        write(dest.parent)

    def start(lab, frame, job_id) -> list[Path]:
        root = Path(client.owner_key(frame))

        def answer(script, run):
            write(root)
            write(root / "hpc" / job_id)
            return None

        lab.answer = answer
        monkeypatch.setattr(ArtifactManager, "snapshot", snapshot)
        monkeypatch.setattr(ComputeManager, "_publish_harvest", published)
        return written

    return start


@EITHER_STOP
def test_only_the_collected_files_are_registered(client, lab, busy_cell, ask):
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    drafts = busy_cell(lab, frame, job_id)

    assert ask(client, frame, job_id)[0] in (200, 409)

    assert any(path.exists() and path.parent.name == job_id for path in drafts)
    assert _registered(client, frame) == _results_of(job_id)
    if client.stage11:
        source = _source(client, frame, f"hpc/{job_id}/answer.txt")
        assert (source["kind"], source["job_id"]) == ("remote_compute", job_id)


@pytest.mark.parametrize("make", [_submit, _vanished], ids=["running", "vanished"])
def test_a_refresh_that_collected_nothing_registers_nothing(
    client, lab, busy_cell, make
):
    frame = client.session()
    if make is _vanished:
        job_id = _vanished(client, lab, frame)
    else:
        job_id = _submit(client, frame, "sleep 600")
    drafts = busy_cell(lab, frame, job_id)
    status, task = _refresh(client, frame, job_id)
    assert (status, task["live"]) == (200, True)
    assert drafts and all(path.exists() for path in drafts)
    assert _registered(client, frame) == {}


@pytest.mark.parametrize("first", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_a_refresh_that_only_waited_registers_nothing(client, lab, monkeypatch, first):
    """The request that collected the job registers its files, and once is enough."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    collecting, waiting = threading.Event(), threading.Event()
    protect = ArtifactManager.protect_latest

    def hold(script, run):
        if _is_transfer(script):
            collecting.set()
            assert waiting.wait(30), "the second request never began"
        return None

    def begun(self, session):
        protect(self, session)
        if collecting.is_set():
            waiting.set()

    def second():
        assert collecting.wait(30), "nothing was collected"
        return _refresh(client, frame, job_id)

    lab.answer = hold
    monkeypatch.setattr(ArtifactManager, "protect_latest", begun)
    answers = _at_once(lambda: first(client, frame, job_id), second)

    assert [status for status, _body in answers] in ([200, 200], [409, 200])
    assert lab.count(_is_transfer) == 1
    assert _registered(client, frame) == _results_of(job_id)


def _the_record_cannot_be_written(client, monkeypatch) -> list[str]:
    """Every file has arrived by the time that the outcome is to be recorded."""
    store = type(client.store)
    update = store.update_compute_job

    def refuse(self, job_id, **fields):
        if fields.get("status") in states.TERMINAL_STATES:
            raise sqlite3.OperationalError("database is locked")
        return update(self, job_id, **fields)

    monkeypatch.setattr(store, "update_compute_job", refuse)
    return THREE_FILES


def _the_disk_is_full_halfway(client, monkeypatch) -> list[str]:
    """The workspace is on another disk, and one of the files still fits."""
    rename = os.rename

    def across_disks(src, dst, **where):
        if "dst_dir_fd" in where:
            raise OSError(errno.EXDEV, "cross-device link")
        return rename(src, dst, **where)

    def copy(staging, root_fd, name):
        os.mkdir(name, dir_fd=root_fd)
        at = os.open(name, os.O_RDONLY, dir_fd=root_fd)
        here = os.getcwd()
        try:
            os.fchdir(at)
            shutil.copyfile(Path(staging) / "answer.txt", "answer.txt")
        finally:
            os.chdir(here)
            os.close(at)
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr("openai4s.compute.manager.os.rename", across_disks)
    monkeypatch.setattr("openai4s.compute.manager._copytree_at", copy)
    return ["answer.txt"]


@pytest.mark.parametrize(
    "fail",
    [_the_record_cannot_be_written, _the_disk_is_full_halfway],
    ids=["record", "disk"],
)
def test_files_that_arrived_before_a_refresh_failed_are_registered(
    client, lab, monkeypatch, fail
):
    """They are in the workspace, and no other list a person sees has them."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))

    def write_meanwhile(script, run):
        if _is_transfer(script):
            (root / "notes.txt").write_text("a Cell is still writing this")
        return None

    lab.answer = write_meanwhile
    arrived = fail(client, monkeypatch)

    status, body = _refresh(client, frame, job_id)

    assert (status, body["code"]) == (502, "refresh_failed")
    assert _collected(client, frame, job_id) == arrived
    assert _registered(client, frame) == _results_of(job_id, arrived)


def test_a_folder_that_is_a_link_brings_in_nobody_elses_files(client, lab):
    """Collecting through it is refused. What lies behind it is a Cell's own."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))
    (root / "drafts").mkdir()
    (root / "hpc" / job_id).symlink_to(root / "drafts")

    def write_meanwhile(script, run):
        if _is_transfer(script):
            (root / "drafts" / "notes.txt").write_text("a Cell is still writing this")
        return None

    lab.answer = write_meanwhile
    status, body = _refresh(client, frame, job_id)

    assert (status, body["code"]) == (502, "refresh_failed")
    assert (root / "drafts" / "notes.txt").exists()
    assert _registered(client, frame) == {}
