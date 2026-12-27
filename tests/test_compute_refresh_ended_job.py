"""Refreshing a remote job, and whose files the ones it brings back are.

Nothing polls a remote job, so the page learns how one is doing when a person
presses Refresh. Four things went wrong there:

  * a job whose process was gone, and that had left no exit code, stayed
    "running" however often it was refreshed, and nothing said why;
  * a refresh registered whatever changed in the workspace meanwhile, so a file
    that a Cell was still writing became a result of the job;
  * a Cell that was running at the time registered the job's files once more
    when it ended, as its own. A cancel that collected files had the same
    effect;
  * both took what that Cell had noted about where its own results were computed
    (`host.fold`), and put it on the job's files.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own. What goes through the workbench runs with Stage 11
off and on, which register the collected files in different ways.
"""

from __future__ import annotations

import errno
import gc
import io
import os
import shutil
import signal
import sqlite3
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute import manager as compute_manager
from openai4s.compute import registry, states
from openai4s.compute.manager import ComputeError, ComputeManager
from openai4s.config import Config
from openai4s.project_history import ProjectHistoryService
from openai4s.sdk.bash import _workspace_snapshot
from openai4s.server import compute_tasks
from openai4s.server.artifacts import ArtifactManager, BackgroundCaptureLifetime
from openai4s.storage.snapshots import WorkspaceCAS
from openai4s.tools.registry import execute_tool_call
from tests import test_compute_cancel_ended_job as cancel_tests
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _at_once,
    _collected,
    _ended,
    _ends_recorded,
    _Failed,
    _group_is_gone,
    _has_words,
    _is_probe,
    _is_stop,
    _is_transfer,
    _refresh,
    _rent,
    _row,
    _source,
    _stop_call,
    _submit,
    _until,
    _vanished,
)
from tests.test_compute_task_centre import _cancel, _Client
from tests.test_host_remote_science_service import FakeRunner, fold_output, process

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

# The same machine and the same sandbox provider, as fixtures of this module.
lab, cloud, rented = cancel_tests.lab, cancel_tests.cloud, cancel_tests.rented

STAGE_1 = "OPENAI4S_STAGE1_TRUSTED_DELIVERY"
EVERY_FLAG = pytest.mark.parametrize(
    "client",
    [None, STAGE_1, STAGE_11],
    ids=["default", "stage 1", "stage 11"],
    indirect=True,
)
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


def _history(client, frame, filename) -> list[dict]:
    """The versions of one file, newest first."""
    artifact = client.store.artifact_by_filename(filename, frame, strict=True)
    return client.store.list_versions(artifact["artifact_id"]) if artifact else []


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
        "none of the processes recorded for this job was found" in note
        and "no exit code" in note
        and "outcome is not known" in note
        and "says running until a cancel is confirmed" in note
        and note.endswith(f" ~/.openai4s-jobs/{task['job_id']}")
        and _has_words(note)
    )


def _is_gone(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    return False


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


@pytest.mark.parametrize("known_to", ["both", "the record", "the host"])
def test_a_job_that_outlived_its_wrapper_is_still_running(client, lab, known_to):
    """Only the wrapper writes `.rc`, so none will come, but the work goes on.

    A stop that lets the job save its files makes the same state: it ends the
    wrapper at once and the rest up to ten seconds later. Saying that nothing of
    the job is there would send a person off to submit it a second time.
    """
    frame = client.session()
    job_id = _submit(client, frame, "echo half > partial.txt; sleep 600")
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    row = client.store.get_compute_job(job_id)
    os.kill(int(row["pid"]), signal.SIGKILL)
    _until(lambda: _is_gone(row["pid"]), "the wrapper to go")
    assert not _group_is_gone(row["pgid"])
    if known_to == "the record":
        (lab.own(job_id) / "pgid").unlink()
    elif known_to == "the host":
        # A submit gives up on reading it back after ten seconds.
        client.store.update_compute_job(job_id, pgid="")

    try:
        status, task = _refresh(client, frame, job_id)
        assert (status, task["status"]) == (200, states.RUNNING)
        assert "reason" not in task
    finally:
        os.killpg(int(row["pgid"]), signal.SIGKILL)

    _until(lambda: _group_is_gone(row["pgid"]), "the rest of the job to go")
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])


@pytest.mark.parametrize("left", [True, False], ids=["work goes on", "all is gone"])
def test_the_agent_is_told_whether_anything_of_the_job_still_runs(client, lab, left):
    """It reads the answer to its poll, not the note. Told that the process is no
    longer alive, it sends the job once more, beside the one that is running."""
    frame = client.session()
    job_id = _submit(client, frame, "echo half > partial.txt; sleep 600")
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    row = client.store.get_compute_job(job_id)
    if left:
        os.kill(int(row["pid"]), signal.SIGKILL)
        _until(lambda: _is_gone(row["pid"]), "the wrapper to go")
    else:
        os.killpg(int(row["pgid"]), signal.SIGKILL)
        _until(lambda: _group_is_gone(row["pgid"]), "the job to go")

    answer = _agent(client, frame).result({"job_id": job_id})

    assert (answer["status"], answer["exit_code"]) == (states.UNKNOWN, None)
    assert ("may still be running" in answer["reason"]) is left
    assert ("no longer alive" in answer["reason"]) is not left


@pytest.mark.parametrize("number", ["", "0", "1", "-1", "garbage"])
def test_a_number_that_names_no_group_does_not_keep_a_job_running(client, lab, number):
    """To `kill`, 0 is the group that asks and 1 is every process there is."""
    frame = client.session()
    job_id = _vanished(client, lab, frame)
    on_the_host = lab.own(job_id) / "pgid"
    on_the_host.write_text(f"{number}\n")
    client.store.update_compute_job(job_id, pgid=number)

    task = _refresh(client, frame, job_id)[1]
    on_the_host.unlink()  # the lab reads it when it cleans up
    assert _says_that_nobody_knows(task)


def test_a_job_that_left_a_process_behind_is_over_all_the_same(client, lab):
    """A daemon that a job started must not keep the job running for ever."""
    frame = client.session()
    job_id = _submit(client, frame, "echo 42 > answer.txt; sleep 600 &")
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    row = client.store.get_compute_job(job_id)
    _until(lambda: _is_gone(row["pid"]), "the wrapper to go")
    assert not _group_is_gone(row["pgid"])

    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"]) == (200, states.SUCCEEDED)
    assert _registered(client, frame) == _results_of(job_id)


def _agent(client, frame) -> ComputeManager:
    """The session's jobs, as the agent of that session reaches them."""
    workspace = client.runner.active_workspace_for(frame)
    return ComputeManager(client.cfg, store=client.store, workspace=workspace)


def _stopped_without_a_word(client, lab, frame, how="cancel") -> str:
    """A job that a stop ended, while the answer to the stop was lost.

    The page then says that the cancel was not confirmed, and to refresh later.
    """
    job_id = _submit(client, frame, "sleep 600")

    def lose_the_answer(script, run):
        if not _is_stop(script):
            return None
        run().wait()
        return _Failed()

    lab.answer = lose_the_answer
    if how == "cancel":
        assert _cancel(client, frame, job_id)[0] == 202
    else:
        named = {"provider": "ssh:lab", "job_ids": [job_id]}
        reply = _agent(client, frame).close(named)
        assert [left["job_id"] for left in reply["unreleased"]] == [job_id]
    lab.answer = lambda script, run: None
    return job_id


def test_the_note_does_not_promise_what_a_cancel_will_record(client, lab):
    """The probe cannot tell a job that somebody killed from one that a stop
    ended, and a cancel can."""
    frame = client.session()
    job_id = _vanished(client, lab, frame)

    task = _refresh(client, frame, job_id)[1]
    assert _says_that_nobody_knows(task), task
    assert "failed" not in task["reason"]

    status, reply = _cancel(client, frame, job_id)
    assert (status, reply["task"]["status"]) == (409, states.FAILED)


@pytest.mark.parametrize("how", ["cancel", "close"])
def test_a_stop_that_was_not_confirmed_keeps_its_warning(client, lab, how):
    """What such a stop has left can be out of a poll's sight. So the row goes on
    saying that the job may still run and cost money. The next cancel can tell."""
    frame = client.session()
    job_id = _stopped_without_a_word(client, lab, frame, how)
    warning = client.store.get_compute_job(job_id)["reason"]
    assert warning.startswith(f"{how} could not ") and _has_words(warning)

    for _attempt in range(2):
        status, task = _refresh(client, frame, job_id)
        assert (status, task["status"]) == (200, states.RUNNING)
        assert task["reason"] == warning

    status, reply = _cancel(client, frame, job_id)
    assert (status, reply["task"]["status"]) == (200, states.CANCELLED)


@pytest.mark.parametrize("lost", ["the answer", "the number"])
def test_a_job_that_perhaps_never_started_is_not_called_lost(client, lab, lost):
    """Its submit was not confirmed, so no process is on record that could be
    missing, and the host has nothing of it either. Perhaps that is still to come."""
    frame = client.session()
    manager = _agent(client, frame)

    def lose(script, run):
        if lost == "the answer":
            raise subprocess.TimeoutExpired("ssh", 60)
        reply = _Failed(returncode=0, stderr=b"")
        reply.stdout = io.BytesIO(b"\nOPENAI4S_READY\n")
        return reply

    lab.answer = lose
    with pytest.raises(ComputeError) as error:
        manager.submit({"provider": "ssh:lab", "command": "sleep 600"})
    assert error.value.indeterminate is True
    lab.answer = lambda script, run: None
    [before] = client.store.list_compute_jobs()
    assert before["status"] == states.UNKNOWN and _has_words(before["reason"])

    said = manager.result({"job_id": before["job_id"]})

    after = client.store.get_compute_job(before["job_id"])
    assert said["status"] == after["status"] == states.UNKNOWN
    assert said["reason"] == after["reason"] and _has_words(after["reason"])
    assert "cancel it, which keeps it from starting" in after["reason"]


def test_an_exit_code_that_turns_up_later_still_settles_the_job(client, lab):
    """A shared home directory can show `.rc` a while after it was written."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    exit_code = lab.own(job_id) / "rc"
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

    lab.answer = _says_to_a_probe(b"OPENAI4S_PROBE NORC\n")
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
    (lab.own(job_id) / "rc").write_text(left)
    status, task = _refresh(client, frame, job_id)
    assert (status, task["live"]) == (200, True)
    assert _says_that_nobody_knows(task), task


def test_an_answer_that_cannot_be_read_says_nothing_about_the_process(client, lab):
    """Something else ran in the place of the probe, such as a forced command.
    The job may well be running, so the page must not say that it is gone."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _says_to_a_probe(b"Welcome to lab\nRUNNING\n")
    status, task = _refresh(client, frame, job_id)
    assert (status, task["live"]) == (200, True)
    assert "no process" not in task["reason"]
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
    assert "a cancel destroys the sandbox with everything in it" in note
    assert rented.cancel({"job_id": job_id})["status"] == states.FAILED
    assert list(cloud.sandboxes.values()) == [None]


def test_what_another_job_in_the_sandbox_left_says_nothing_about_this_one(
    rented, cloud
):
    first, second = _rent(rented), _rent(rented)
    cloud.finish(None)
    assert len(cloud.sandboxes) == 1

    assert rented.result({"job_id": first})["status"] == states.RUNNING
    assert rented.result({"job_id": second})["status"] == states.UNKNOWN
    assert _row(rented, first)["reason"] is None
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


def _on_another_disk(monkeypatch) -> None:
    """The workspace is there, so a job's files are copied and not moved."""
    rename = os.rename

    def across_disks(src, dst, **where):
        if "dst_dir_fd" in where and "src_dir_fd" not in where:
            raise OSError(errno.EXDEV, "cross-device link")
        return rename(src, dst, **where)

    monkeypatch.setattr("openai4s.compute.manager.os.rename", across_disks)


def _the_disk_is_full_halfway(client, monkeypatch) -> list[str]:
    """One of the files still fits. Half of a job's files is not shown as the job's."""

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

    _on_another_disk(monkeypatch)
    monkeypatch.setattr("openai4s.compute.manager._copytree_at", copy)
    return []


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
    with monkeypatch.context() as failing:
        arrived = fail(client, failing)
        status, body = _refresh(client, frame, job_id)

    assert (status, body["code"]) == (502, "refresh_failed")
    assert _collected(client, frame, job_id) == arrived
    assert _registered(client, frame) == _results_of(job_id, arrived)
    assert [p.name for p in (root / "hpc").iterdir()] == ([job_id] if arrived else [])

    # Once that is over, the next refresh brings them all in. A receipt (Stage 11)
    # is for a version of its own.
    assert _refresh(client, frame, job_id)[0] == 200
    assert _collected(client, frame, job_id) == THREE_FILES
    assert _registered(client, frame).keys() == _results_of(job_id).keys()


def test_files_that_are_still_arriving_are_taken_for_nobodys(
    client, lab, monkeypatch, tmp_path
):
    """Whoever looks at the folder meanwhile would keep them under a hidden name."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))
    (root / "notes.txt").write_text("mine")
    copytree, seen = compute_manager._copytree_at, []

    def copy(staging, root_fd, name):
        copytree(staging, root_fd, name)
        assert (root / "hpc" / name / "answer.txt").exists()
        history = ProjectHistoryService(client.store, Config(data_dir=tmp_path / "h"))
        kept = WorkspaceCAS(tmp_path / "cas").capture(root)
        seen.append([entry["path"] for entry in kept["entries"]])
        seen.append(sorted(_workspace_snapshot(root)[0]))
        saved = history._file_sources(frame, root, [])
        seen.append([str(path) for _row, _root, path in saved])

    _on_another_disk(monkeypatch)
    monkeypatch.setattr(compute_manager, "_copytree_at", copy)

    assert _refresh(client, frame, job_id)[0] == 200
    assert seen == [["notes.txt"]] * 3
    assert _collected(client, frame, job_id) == THREE_FILES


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


# --------------------------------------------------------------------------
# a Cell that was running all the while
# --------------------------------------------------------------------------


@contextmanager
def _while_a_cell_waits(client, state, first="", then=""):
    """A real Cell does ``first``, waits for the body of this, and does ``then``.

    Names with a leading dot are not deliverables, so nothing registers them.
    """
    code = (
        "import pathlib, time\n"
        f"{first}"
        "pathlib.Path('.started').touch()\n"
        "while not pathlib.Path('.go').exists():\n"
        "    time.sleep(0.02)\n"
        f"{then}"
    )
    started, go = (Path(state.workspace) / name for name in (".started", ".go"))
    ran: dict = {}

    def run():
        ran.update(client.runner._execute_and_log(state, code, "agent", _nothing))

    cell = threading.Thread(target=run, daemon=True)
    cell.start()
    try:
        _until(lambda: started.exists() or not cell.is_alive(), "the Cell", 60)
        assert started.exists(), ran
        yield ran
    finally:
        go.touch()
        cell.join(timeout=60)
    assert not cell.is_alive(), "the Cell never ended"
    assert not ran["result"]["error"], ran


@EVERY_FLAG
@EITHER_STOP
@pytest.mark.parametrize("rewrites", [False, True], ids=["leaves", "rewrites"])
def test_a_cell_registers_a_collected_file_only_if_it_wrote_it(
    client, lab, monkeypatch, ask, rewrites
):
    """A real Cell, which waits while a person refreshes or cancels the job."""
    # Stage 1 asks for the full scientific environment before any Cell runs.
    monkeypatch.setattr(
        client.runner, "require_standard_profile_readiness", lambda: None
    )
    frame = client.session()
    state = client.runner._state(frame, "default")
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    answer = f"hpc/{job_id}/answer.txt"
    writes = "pathlib.Path('mine.txt').write_text('from the Cell')\n"
    if rewrites:
        writes += f"pathlib.Path({answer!r}).write_text('43\\n')\n"

    with _while_a_cell_waits(client, state, then=writes) as ran:
        assert ask(client, frame, job_id)[0] in (200, 409)
        assert _registered(client, frame) == _results_of(job_id)

    wrote = ["mine.txt", *([answer] if rewrites else [])]
    assert sorted(ran["files_written"]) == sorted(wrote)
    assert sorted(item["filename"] for item in ran["saved"]) == sorted(wrote)
    assert _registered(client, frame) == {
        **_results_of(job_id),
        "mine.txt": 1,
        answer: 2 if rewrites else 1,
    }
    collected_as = _history(client, frame, answer)[-1]
    assert collected_as["producing_cell_id"] is None
    if rewrites:
        newest = _history(client, frame, answer)[0]
        assert newest["producing_cell_id"] == ran["cell_id"]
        assert newest["checksum"] != collected_as["checksum"]


def _nothing(_event) -> None:
    return None


def _end_cell(client, state, before, cell_id="cell-1"):
    """What a foreground Cell does with the workspace when it is over."""
    return client.runner.artifacts.capture(
        state, 1, cell_id, before, _nothing, language="r"
    )


@EVERY_FLAG
@EITHER_STOP
def test_no_other_kind_of_run_registers_them_either(client, lab, ask):
    """A sub-agent's Cell inside its parent's, and a job in the background."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    artifacts = client.runner.artifacts
    child = client.store.new_frame(
        parent_id=frame, kind="delegate", project_id=state.project_id, status="ready"
    )
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    hooks = artifacts.delegated_cell_hooks(state, child, _nothing)
    action = SimpleNamespace(language="python")
    background = BackgroundCaptureLifetime(
        artifacts, state, state.trusted_capture.background(), _nothing
    )

    with background:
        parent = artifacts.snapshot(state.workspace)
        token = hooks.before(action)
        assert ask(client, frame, job_id)[0] in (200, 409)
        (state.workspace / "child.txt").write_text("the sub-agent's own")
        hooks.after(action, token, {"id": "child-cell"})
        captured = _end_cell(client, state, parent)

    assert captured.files_written == []
    assert _registered(client, frame) == {**_results_of(job_id), "child.txt": 1}


@EITHER_STOP
def test_a_sub_agent_that_failed_does_not_take_the_collected_files_with_it(
    client, lab, ask
):
    """Its own files stay locked, as before; these were never its files."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    child = client.store.new_frame(
        parent_id=frame, kind="delegate", project_id=state.project_id, status="ready"
    )
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    hooks = client.runner.artifacts.delegated_cell_hooks(state, child, _nothing)
    action = SimpleNamespace(language="python")
    parent = client.runner.artifacts.snapshot(state.workspace)
    token = hooks.before(action)
    assert ask(client, frame, job_id)[0] in (200, 409)
    with pytest.raises(Exception, match="receipt evidence is invalid"):
        hooks.after(action, token, {"_openai4s_artifact_receipts": "not a list"})

    # It wrote nothing, so there is nothing of its own to lock.
    assert client.runner.artifacts._delegated_claims == {}
    assert _end_cell(client, state, parent).files_written == []
    assert _registered(client, frame) == _results_of(job_id)


@EITHER_STOP
def test_a_cell_that_starts_while_the_files_arrive_leaves_them_alone(
    client, lab, ask, monkeypatch
):
    """Its look at the workspace takes time, and they come in behind it."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    seen_late = Path(client.owner_key(frame)) / "hpc" / "earlier" / "seen-late.txt"
    seen_late.parent.mkdir(parents=True)
    seen_late.write_text("from an earlier job")
    look = ArtifactManager._live_fingerprint
    answers = []

    def slow_look(path):
        if path == seen_late and not answers:
            answers.append(None)
            answers[0] = ask(client, frame, job_id)[0]
        return look(path)

    monkeypatch.setattr(ArtifactManager, "_live_fingerprint", staticmethod(slow_look))
    before = client.runner.artifacts.snapshot(state.workspace)
    assert answers and answers[0] in (200, 409)
    # `hpc` had been listed before the job's folder appeared in it.
    assert not any(job_id in path for path in before)

    assert _end_cell(client, state, before).files_written == []
    assert _registered(client, frame) == _results_of(job_id)


@pytest.mark.parametrize("what", ["a Cell", "a background job"])
@EITHER_STOP
def test_a_run_that_ends_while_they_are_being_registered_leaves_them_alone(
    client, lab, ask, monkeypatch, what
):
    """A large file takes seconds to register, and a run can end in them."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    artifacts = client.runner.artifacts
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    before = artifacts.snapshot(state.workspace)
    register = ArtifactManager.register_file
    took = []

    def end():
        if what == "a Cell":
            return _end_cell(client, state, before).files_written
        return artifacts.capture_background(state, "exec-1", before, _nothing)

    def slowly(self, *args, **kwargs):
        if not took:
            took.append(None)
            took[0] = end()
        return register(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "register_file", slowly)
    assert ask(client, frame, job_id)[0] in (200, 409)

    assert took == [[]]
    assert _registered(client, frame) == _results_of(job_id)


def test_a_run_that_ends_between_two_collected_jobs_leaves_both_alone(client, lab):
    """A close collects one job after another, and the files of the first one were
    not registered before it was through with all of them."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)
    artifacts = client.runner.artifacts
    spec = {"provider": "ssh:lab", "command": "echo 42 > answer.txt"}
    jobs = [state.dispatcher.compute.submit(spec)["job_id"] for _ in range(2)]
    for job_id in jobs:
        _until((lab.own(job_id) / "rc").exists, "the job to end")
    before = artifacts.snapshot(state.workspace)
    took = []

    def between(script, run):
        if _is_transfer(script) and len(list(state.workspace.glob("hpc/*/*.txt"))) == 1:
            took.append(artifacts.capture_background(state, "exec-1", before, _nothing))
        return None

    lab.answer = between
    call = _stop_call("compute_close", "")
    call["arguments"]["job_ids"] = jobs
    assert _call_tool(client, state, call)[1] is True

    assert took == [[]]
    assert _registered(client, frame) == {
        **_results_of(jobs[0]),
        **_results_of(jobs[1]),
    }


def _collect_under_a_poll(client, lab, monkeypatch, state, ask, run, broken=False):
    """``ask`` collects a job for which ``run`` is waiting, and ``run`` ends at once.

    Only one request at a time collects a job, so the other is answered as soon as
    that one lets go of it. ``broken``: the one cannot register the files.
    """
    manager = state.dispatcher.compute
    # Submitted by the agent, since its manager only knows the jobs that it saw.
    spec = {"provider": "ssh:lab", "command": "echo 42 > answer.txt"}
    job_id = manager.submit(spec)["job_id"]
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    collecting, polled, over = (threading.Event() for _ in range(3))
    result, collected = ComputeManager.result, ArtifactManager.capture_collected
    asking = []

    def hold(script, _run):
        if _is_transfer(script):
            collecting.set()
            assert polled.wait(60), "nobody polled the job"
        return None

    def poll(self, kw):
        if self is manager and threading.current_thread() not in asking:
            polled.set()
        return result(self, kw)

    def register(self, *args, **kwargs):
        if threading.current_thread() not in asking:
            return collected(self, *args, **kwargs)
        # Slower than any run, unless the run cannot end before this is done.
        over.wait(1)
        with monkeypatch.context() as patch:
            if broken:
                patch.setattr(ArtifactManager, "register_file", _locked)
            return collected(self, *args, **kwargs)

    def ask_for_it():
        asking.append(threading.current_thread())
        return ask(client, state.root_frame_id, job_id)

    def wait_for_it():
        try:
            assert collecting.wait(60), "nobody collected the job"
            return run(state, job_id)
        finally:
            over.set()

    lab.answer = hold
    monkeypatch.setattr(ComputeManager, "result", poll)
    monkeypatch.setattr(ArtifactManager, "capture_collected", register)
    asked, ran = _at_once(ask_for_it, wait_for_it)
    for answer in (asked, ran):
        assert not isinstance(answer, BaseException), answer
    assert lab.count(_is_transfer) == 1
    return job_id, asked, ran


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _call_tool(client, state, call):
    """The agent's own call, with whatever the workbench does around it."""
    return client.runner._invoke_control_with_artifacts(
        state, call, _nothing, lambda: execute_tool_call(state.dispatcher, call)
    )


@pytest.fixture(params=["the agent's tool", "a Cell"])
def waits(request, client):
    """A run of the agent's that polls one job and then ends."""

    def tool(state, job_id):
        arguments = {"provider": "ssh:lab", "job_id": job_id}
        call = {"id": "call-1", "name": "compute_result", "arguments": arguments}
        answer = _call_tool(client, state, call)
        assert answer == ("[Tool: compute_result]\nexit_code=0", True)
        return None

    def cell(state, job_id):
        code = (
            f"job = host.compute.create('ssh:lab').attach_job({job_id!r})\n"
            "assert job.result()['status'] == 'succeeded'\n"
        )
        ran = client.runner._execute_and_log(state, code, "agent", _nothing)
        assert not ran["result"]["error"], ran
        return ran["cell_id"]

    return cell if request.param == "a Cell" else tool


@EITHER_STOP
def test_a_run_that_waits_for_the_same_job_leaves_them_alone(
    client, lab, monkeypatch, ask, waits
):
    """Waiting for the job is the likeliest thing for a run to be doing."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)

    job_id, asked, _cell = _collect_under_a_poll(
        client, lab, monkeypatch, state, ask, waits
    )

    assert asked[0] in (200, 409), asked
    assert _registered(client, frame) == _results_of(job_id)
    only = _history(client, frame, f"hpc/{job_id}/answer.txt")[0]
    assert only["producing_cell_id"] is None


@EITHER_STOP
def test_a_run_that_waits_registers_what_the_other_request_could_not(
    client, lab, monkeypatch, ask, waits
):
    """It is told that the job is over only once that has been tried."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)

    job_id, _asked, cell = _collect_under_a_poll(
        client, lab, monkeypatch, state, ask, waits, broken=True
    )

    assert _registered(client, frame) == _results_of(job_id)
    only = _history(client, frame, f"hpc/{job_id}/answer.txt")[0]
    assert only["producing_cell_id"] == cell


@pytest.mark.parametrize("name", ["compute_cancel", "compute_close"])
@pytest.mark.parametrize("client", [None], ids=["default"], indirect=True)
def test_a_background_job_that_waits_leaves_them_to_the_agents_own_stop(
    client, lab, monkeypatch, name
):
    """The agent registers what its stop collected, just as the routes do. With
    Stage 11 a background job is not allowed to collect anything."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)

    def stop(client, _frame, job_id):
        return _call_tool(client, state, _stop_call(name, job_id))

    def background(state, job_id):
        lease = state.trusted_capture.background()
        with BackgroundCaptureLifetime(client.runner.artifacts, state, lease, _nothing):
            result = state.dispatcher.compute.result({"job_id": job_id})
        assert result["status"] == states.SUCCEEDED

    job_id, _stopped, _ran = _collect_under_a_poll(
        client, lab, monkeypatch, state, stop, background
    )

    assert _registered(client, frame) == _results_of(job_id)


@EITHER_STOP
def test_files_that_could_not_be_registered_are_left_to_the_cell(
    client, lab, ask, monkeypatch
):
    """Then the running Cell is the last one that can put them on the list."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    before = client.runner.artifacts.snapshot(state.workspace)
    with monkeypatch.context() as broken:

        def refuse(self, *args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        broken.setattr(ArtifactManager, "register_file", refuse)
        ask(client, frame, job_id)
    assert _registered(client, frame) == {}
    assert len(_collected(client, frame, job_id)) == 3

    _end_cell(client, state, before)
    assert _registered(client, frame) == _results_of(job_id)


@EITHER_STOP
def test_collected_files_take_no_room_from_later_cells(client, lab, ask, monkeypatch):
    """What a session remembers about sub-agents' files is limited, and a Cell
    fails once that is full. Collected files must not count towards it, and
    nothing may be remembered about them once no Cell of the session is running."""
    monkeypatch.setattr(ArtifactManager, "_DELEGATED_CLAIM_MAX", 1)
    frame = client.session()
    state = client.runner._state(frame, "default")
    artifacts = client.runner.artifacts
    # A Cell of another session, which goes on for longer than all of this.
    elsewhere = client.runner._state(client.session(), "default").workspace
    other = artifacts.snapshot(elsewhere)
    for running in (True, False):
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
        before = artifacts.snapshot(state.workspace) if running else None
        assert ask(client, frame, job_id)[0] in (200, 409)
        if running:
            assert _end_cell(client, state, before).files_written == []
        del before
        gc.collect()
        assert artifacts._delegated_claims == {}
        assert artifacts._delegated_claim_overflow == set()
        assert [run is other for run in artifacts._open_baselines.values()] == [True]
        assert other.collected == {}


# --------------------------------------------------------------------------
# where a Cell's own results came from
# --------------------------------------------------------------------------


def _machines(client, frame, filename) -> list[str]:
    """The remote machines that the page names for this file."""
    artifact = client.store.artifact_by_filename(filename, frame, strict=True)
    status, env = client.get(f"/artifacts/{artifact['artifact_id']}/environment")
    assert (status, env["source"]) == (200, "captured"), env
    return [origin["host"] for origin in env["remote"]]


@EITHER_STOP
def test_a_cells_result_keeps_the_origin_that_the_cell_noted(
    client, lab, monkeypatch, ask
):
    """`host.fold` notes where it ran, and the Cell's files get that note when the
    Cell is over. The job's files come from the job, which only a receipt says."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)
    registry.set_capability("gpu-box", "fold", {}, data_dir=client.cfg.data_dir)
    monkeypatch.setattr(
        state.dispatcher._remote_science_service,
        "_run_command",
        FakeRunner(process(fold_output())),
    )
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    answer = f"hpc/{job_id}/answer.txt"

    with _while_a_cell_waits(
        client,
        state,
        first="folded = host.fold('ACDE')\n",
        then="pathlib.Path('model.pdb').write_text(folded['pdb'])\n",
    ):
        assert ask(client, frame, job_id)[0] in (200, 409)
        assert _registered(client, frame) == _results_of(job_id)

    assert _machines(client, frame, "model.pdb") == ["gpu-box"]
    assert _machines(client, frame, answer) == []
    source = _source(client, frame, answer) or {}
    assert source.get("job_id") == (job_id if client.stage11 else None)
