"""The agent asks after a remote job, and which files that puts on the list.

A poll collects a job that is over. The agent's own poll, `compute_result`, took
for the job's files whatever had changed in the workspace while it asked. A
background Cell goes on writing all the while. So a file that it had not finished
got a version each time the agent asked, also while the job was still running, and
one more when the Cell was over.

Now the poll registers what it brought in, as a refresh on the page and the
agent's own cancel do.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own. Stage 11, where each file comes with a receipt, and
Stage 1, where a file that cannot be registered fails the call, are looked at too.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import threading
from contextlib import nullcontext
from functools import partial
from pathlib import Path

import pytest

from openai4s.agent.actions import NativeToolBatch, NativeToolCall
from openai4s.agent.engine import ModelReply, RunState
from openai4s.agent.runtime import LocalActionExecutor
from openai4s.compute import manager as compute
from openai4s.compute import states
from openai4s.compute.manager import ComputeError, ComputeManager
from openai4s.host.run_evidence import RUN_EVIDENCE, RunEvidence
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.artifacts import (
    PAGE_PREVIEW_STAGING,
    VECTOR_TWIN_STAGING,
    ArtifactManager,
    ArtifactOperationError,
    BackgroundCaptureLifetime,
    page_preview_staged_name,
    vector_twin_staged_name,
)
from openai4s.tools.registry import execute_tool_call
from tests import test_compute_cancel_ended_job as cancel_tests
from tests import test_compute_refresh_ended_job as refresh_tests
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _at_once,
    _collected,
    _ended,
    _Failed,
    _is_transfer,
    _refresh,
    _source,
    _submit,
    _until,
    _vanished,
)
from tests.test_compute_refresh_ended_job import (
    EVERY_FLAG,
    STAGE_1,
    _collect_under_a_poll,
    _history,
    _locked,
    _machines,
    _nothing,
    _registered,
    _results_of,
)
from tests.test_compute_task_centre import _cancel

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

lab, client = cancel_tests.lab, refresh_tests.client
busy_cell = refresh_tests.busy_cell

DEFAULT = pytest.mark.parametrize("client", [None], ids=["default"], indirect=True)


def _agent(client, frame):
    """The session with the agent's own dispatcher, before it asks for anything."""
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)
    return state


def _the_call(job_id) -> NativeToolCall:
    """What a model says that asks after a job."""
    arguments = {"provider": "ssh:lab", "job_id": job_id}
    return NativeToolCall(
        id="call-1",
        wire_id="call-1",
        name="compute_result",
        ordinal=0,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
    )


def _poll(client, state, job_id, emit=_nothing) -> tuple[str, bool]:
    """As a turn does it, which hands on the call that the model made."""
    call = _the_call(job_id)
    asked = {"name": call.name, "arguments": call.arguments}
    return client.runner._invoke_control_with_artifacts(
        state, call, emit, lambda: execute_tool_call(state.dispatcher, asked)
    )


def _poll_while(client, state, job_id, happens) -> tuple[str, bool]:
    """The agent asks, and before it is answered, something else ``happens``.

    That is not the agent's doing, so it has a thread of its own.
    """
    manager = state.dispatcher.compute
    result = manager.result

    def answer_after_it(kw):
        manager.result = result
        [failed] = _at_once(happens)
        assert not isinstance(failed, BaseException), failed
        return result(kw)

    manager.result = answer_after_it
    return _poll(client, state, job_id)


def _refresh_while(client, monkeypatch, frame, job_id, happens):
    """A person refreshes, and before that is answered, something else ``happens``."""
    result = ComputeManager.result

    def answer_after_it(self, kw):
        monkeypatch.setattr(ComputeManager, "result", result)
        [failed] = _at_once(happens)
        assert not isinstance(failed, BaseException), failed
        return result(self, kw)

    monkeypatch.setattr(ComputeManager, "result", answer_after_it)
    return _refresh(client, frame, job_id)


def _ask_while(client, monkeypatch, state, job_id, person, happens) -> None:
    """One of the two, and it is told that the job is over."""
    if person:
        frame = state.root_frame_id
        status, _task = _refresh_while(client, monkeypatch, frame, job_id, happens)
        assert status == 200
    else:
        assert _poll_while(client, state, job_id, happens)[1] is True


def _when_it_comes_to(monkeypatch, step, name, happens) -> None:
    """Something ``happens``, once, right before this ``step`` is taken with a file."""
    take, yet_to_come = getattr(ArtifactManager, step), [happens]

    def first(self, *args, **kwargs):
        if yet_to_come and any(Path(str(one)).name == name for one in args):
            yet_to_come.pop()()
        return take(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, step, first)


def _background_cell(client, state, exec_id="exec-1") -> BackgroundCaptureLifetime:
    """What lists the files of a background Cell when that is over."""
    lease = state.trusted_capture.background()
    cell = BackgroundCaptureLifetime(client.runner.artifacts, state, lease, _nothing)
    cell.bind_background_exec(exec_id)
    return cell


def _sub_agent(client, state):
    """Its frame, and a dispatcher of its own in the same workspace."""
    frame = client.store.new_frame(
        parent_id=state.root_frame_id,
        kind="delegate",
        project_id=state.project_id,
        status="ready",
    )
    return frame, build_dispatcher(
        client.cfg, frame_id=frame, workspace=state.workspace
    )


def _of(path: Path) -> str:
    """The name on the list of a file in a job's folder."""
    return str(Path(*path.parts[-3:]))


def _versions(client, frame, path) -> list[tuple[str, str | None]]:
    """What each version of a file holds and which Cell made it, oldest first."""
    kept = [
        client.store.version_meta(version["version_id"])
        for version in reversed(_history(client, frame, _of(path)))
    ]
    return [
        (Path(one["snapshot_path"]).read_text(), one["producing_cell_id"])
        for one in kept
    ]


def _copies_without_a_version(client, frame) -> set[str]:
    kept = {
        client.store.version_meta(version["version_id"])["snapshot_path"]
        for name in _registered(client, frame)
        for version in _history(client, frame, name)
    }
    stored = client.runner.artifacts.versions_dir().iterdir()
    return {str(path) for path in stored} - kept


def _another_branch(client, frame) -> str:
    base = f"/frames/{frame}/branches"
    status, made = client.post(f"{base}/checkpoints", {"reason": "before"})
    assert status in (200, 201), made
    fork = {"from_checkpoint_id": made["checkpoint_id"], "name": "other"}
    status, forked = client.post(f"{base}/fork", fork)
    assert status in (200, 201), forked
    return forked["branch_id"]


def _open(client, frame, branch):
    """The person switches, and the agent goes on there."""
    status, body = client.post(f"/frames/{frame}/branches/{branch}/activate")
    assert status == 200, body
    return _agent(client, frame)


def _listed(client, frame) -> list[str]:
    """What the page shows for the branch that is open."""
    status, rows = client.get(f"/frames/{frame}/artifacts")
    assert status == 200, rows
    return sorted(row["filename"] for row in rows)


@EVERY_FLAG
def test_only_the_jobs_own_files_are_registered(client, lab, busy_cell):
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    drafts = busy_cell(lab, frame, job_id)

    observation, ok = _poll(client, state, job_id)

    assert ok is True, observation
    assert client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
    assert any(path.exists() and path.parent.name == job_id for path in drafts)
    assert _registered(client, frame) == _results_of(job_id)
    # The conversation shows them, and nothing else.
    [saved] = [s for s in client.store.list_steps(frame) if s["kind"] == "artifact"]
    assert sorted(saved["input"]["files"]) == sorted(_results_of(job_id))
    if client.stage11:
        source = _source(client, frame, f"hpc/{job_id}/answer.txt")
        assert (source["kind"], source["job_id"]) == ("remote_compute", job_id)


@pytest.mark.parametrize("make", [_submit, _vanished], ids=["running", "vanished"])
def test_a_poll_that_collected_nothing_registers_nothing(
    client, lab, busy_cell, monkeypatch, make
):
    """The agent asks again and again while it waits for a job. So it does not look
    through the whole workspace each time either, which may hold a great many files."""
    frame = client.session()
    state = _agent(client, frame)
    if make is _vanished:
        job_id = _vanished(client, lab, frame)
    else:
        job_id = _submit(client, frame, "sleep 600")
    drafts = busy_cell(lab, frame, job_id)
    looks, look = [], ArtifactManager._file_identities

    def count(self, workspace):
        looks.append(workspace)
        return look(self, workspace)

    monkeypatch.setattr(ArtifactManager, "_file_identities", count)
    for _attempt in range(3):
        _poll(client, state, job_id)

    assert looks == []
    assert drafts and all(path.exists() for path in drafts)
    assert _registered(client, frame) == {}
    assert [s for s in client.store.list_steps(frame) if s["kind"] == "artifact"] == []


def test_a_file_that_a_background_cell_is_writing_gets_one_version(client, lab):
    """...once that Cell is over, however often the agent has asked meanwhile."""
    frame = client.session()
    state = _agent(client, frame)
    root = Path(client.owner_key(frame))
    job_id = _submit(
        client,
        frame,
        "until [ -e go ]; do sleep 0.05; done; rm go; echo 42 > answer.txt",
    )
    code = (
        "import pathlib, time\n"
        "written = 0\n"
        "while not pathlib.Path('.stop').exists():\n"
        "    written += 1\n"
        "    pathlib.Path('draft.txt').write_text(f'{written} lines so far')\n"
        "    time.sleep(0.01)\n"
    )
    launched = state.dispatcher._m_exec_background({"code": code, "origin": "agent"})
    cell = state.dispatcher._bg()._get(launched["exec_id"])
    try:
        _until((root / "draft.txt").exists, "the background Cell", 60)
        for _attempt in range(3):
            assert _poll(client, state, job_id)[1] is True
        assert _registered(client, frame) == {}

        (lab.job_dir(job_id) / "go").touch()
        _until((lab.own(job_id) / "rc").exists, "the job to end")
        assert _poll(client, state, job_id)[1] is True
        assert _registered(client, frame) == _results_of(job_id)
    finally:
        (root / ".stop").touch()
        assert cell.finished.wait(60), "the background Cell never ended"

    assert cell.status == "done", cell.error
    assert _registered(client, frame) == {**_results_of(job_id), "draft.txt": 1}
    assert _history(client, frame, "draft.txt")[0]["producing_cell_id"]
    of_the_job = _history(client, frame, f"hpc/{job_id}/answer.txt")[0]
    assert of_the_job["producing_cell_id"] is None
    # The Notebook has it under a number of its own. The polls took none.
    [logged] = client.store.list_cells(frame)
    assert logged["producing_cell_id"] == launched["exec_id"]
    assert (logged["state_revision"], logged["files_written"]) == (1, ["draft.txt"])
    assert state.cell_index == 0


def _it_is_refused_in_the_end(client, monkeypatch) -> list[str]:
    """The manager's own refusals are answers, and not exceptions."""
    publish = ComputeManager._publish_harvest

    def refuse(self, staging, dest):
        publish(self, staging, dest)
        raise ComputeError("refusing the harvest", "unsafe_archive")

    monkeypatch.setattr(ComputeManager, "_publish_harvest", refuse)
    return refresh_tests.THREE_FILES


@pytest.mark.parametrize(
    "fail",
    [
        refresh_tests._the_record_cannot_be_written,
        refresh_tests._the_disk_is_full_halfway,
        _it_is_refused_in_the_end,
    ],
    ids=["record", "disk", "refused"],
)
def test_files_that_arrived_before_a_poll_failed_are_registered(
    client, lab, monkeypatch, fail
):
    """They are in the workspace, and no other list a person sees has them."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))

    def write_meanwhile(script, run):
        if _is_transfer(script):
            (root / "notes.txt").write_text("a Cell is still writing this")

    lab.answer = write_meanwhile
    with monkeypatch.context() as broken:
        arrived = fail(client, broken)
        _poll(client, state, job_id)

    status = client.store.get_compute_job(job_id)["status"]
    assert not states.is_terminal(status), "the poll was meant to fail"
    assert (root / "notes.txt").exists()
    assert _collected(client, frame, job_id) == arrived
    assert _registered(client, frame) == _results_of(job_id, arrived)

    # The next one brings the same files in once more. That makes no new version,
    # unless it comes with proof of where they are from.
    lab.answer = lambda *_asked: None
    assert _poll(client, state, job_id)[1] is True
    assert client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
    versions = _registered(client, frame)
    again = dict.fromkeys(_results_of(job_id, arrived), 2 if client.stage11 else 1)
    assert versions == {**_results_of(job_id), **again}


@pytest.mark.parametrize("what", ["the transfer", "no room for it"])
def test_a_poll_that_brought_nothing_in_leaves_the_folder_to_the_cell(
    client, lab, monkeypatch, what
):
    """The agent asks on one manager for as long as the session lasts. That it has
    collected another job before says nothing about this one."""
    frame = client.session()
    state = _agent(client, frame)
    first, second = (
        _ended(client, lab, frame, "echo 42 > answer.txt") for _ in range(2)
    )
    assert _poll(client, state, first)[1] is True
    folder = Path(client.owner_key(frame)) / "hpc" / second

    def write_meanwhile():
        folder.mkdir(parents=True)
        (folder / "notes.txt").write_text("a Cell is still writing this")

    def break_off(script, run):
        if _is_transfer(script):
            write_meanwhile()
            return _Failed()

    def no_room(self, job_id):
        write_meanwhile()
        raise OSError(errno.ENOSPC, "no space left on device")

    with monkeypatch.context() as broken:
        if what == "the transfer":
            broken.setattr(lab, "answer", break_off)
        else:
            broken.setattr(ComputeManager, "_host_staging_dir", no_room)
        _poll(client, state, second)

    assert (folder / "notes.txt").exists()
    assert _registered(client, frame) == _results_of(first)

    # The next one replaces the folder, and brings in what this one could not.
    assert _poll(client, state, second)[1] is True
    assert _registered(client, frame) == {**_results_of(first), **_results_of(second)}


def test_a_job_that_was_collected_before_brings_in_nothing(client, lab):
    """The agent may ask again, for the list of files. A Cell is working on them now,
    and has replaced one. That is the Cell's own work, and not finished."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    assert _poll(client, state, job_id)[1] is True
    answer = Path(client.owner_key(frame)) / "hpc" / job_id / "answer.txt"
    cell = client.runner.artifacts.snapshot(state.workspace)
    result = state.dispatcher.compute.result

    def rewrite_meanwhile(kw):
        answer.write_text("42 and still counting")
        return result(kw)

    state.dispatcher.compute.result = rewrite_meanwhile
    assert _poll(client, state, job_id)[1] is True
    assert _registered(client, frame) == _results_of(job_id)

    client.runner.artifacts.capture_background(state, "exec-1", cell, _nothing)
    assert [v["producing_cell_id"] for v in _history(client, frame, _of(answer))] == [
        "exec-1",
        None,
    ]


@pytest.mark.parametrize("folder", ["hpc", "HPC"])
def test_a_background_cell_that_ends_before_they_are_registered_leaves_them_alone(
    client, lab, monkeypatch, folder
):
    """They are in the workspace by then. But they are not that Cell's work."""
    frame = client.session()
    (Path(client.owner_key(frame)) / folder).mkdir(parents=True)
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    before = artifacts.snapshot(state.workspace)
    register, took = ArtifactManager.capture_collected, []

    def end_first(self, *args, **kwargs):
        assert len(_collected(client, frame, job_id)) == 3
        took.append(artifacts.capture_background(state, "exec-1", before, _nothing))
        return register(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "capture_collected", end_first)
    assert _poll(client, state, job_id)[1] is True

    assert took == [[]]
    assert _registered(client, frame) == _listed_as(client, frame, job_id)


@pytest.mark.parametrize("person", [False, True], ids=["agent", "person"])
def test_files_that_are_copied_from_another_disk_are_not_the_cells_either(
    client, lab, monkeypatch, person
):
    """A copy takes a while, and what arrives are other files than the first ones."""
    frame = client.session()
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    refresh_tests._on_another_disk(monkeypatch)
    first, second = (artifacts.snapshot(state.workspace) for _ in range(2))
    copy, register = compute._copytree_at, ArtifactManager.capture_collected
    took = []

    def ends(cell, before):
        took.append(artifacts.capture_background(state, cell, before, _nothing))

    def end_during_the_copy(staging, parent_fd, name):
        monkeypatch.setattr(compute, "_copytree_at", copy)
        copy(staging, parent_fd, name)
        ends("exec-1", first)

    def end_after_it(self, *args, **kwargs):
        assert len(_collected(client, frame, job_id)) == 3
        ends("exec-2", second)
        return register(self, *args, **kwargs)

    monkeypatch.setattr(compute, "_copytree_at", end_during_the_copy)
    monkeypatch.setattr(ArtifactManager, "capture_collected", end_after_it)
    if person:
        assert _refresh(client, frame, job_id)[0] == 200
    else:
        assert _poll(client, state, job_id)[1] is True

    assert took == [[], []]
    assert _registered(client, frame) == _results_of(job_id)


def _listed_as(client, frame, job_id) -> dict[str, int]:
    """The job's files, by the name that a look through the workspace finds."""
    root = Path(client.owner_key(frame))
    [folder] = [one.name for one in root.iterdir() if (one / job_id).is_dir()]
    names = _collected(client, frame, job_id)
    return {f"{folder}/{job_id}/{name}": 1 for name in names}


@EVERY_FLAG
@pytest.mark.parametrize(
    "ask", [None, _refresh, _cancel], ids=["the agent", "refresh", "cancel"]
)
def test_a_folder_that_is_called_almost_the_same(client, lab, ask):
    """On a Mac ``hpc`` opens a folder ``HPC`` that the person has made, and then the
    files are in there. The list goes by that name, and none of them is missing."""
    frame = client.session()
    root = Path(client.owner_key(frame))
    (root / "HPC").mkdir(parents=True)
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    artifacts = client.runner.artifacts
    cell = artifacts.snapshot(state.workspace)

    if ask is None:
        assert _poll(client, state, job_id)[1] is True
    else:
        assert ask(client, frame, job_id)[0] in (200, 409)

    assert client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
    listed = _listed_as(client, frame, job_id)
    assert len(listed) == 3
    assert _registered(client, frame) == listed
    assert artifacts.capture_background(state, "exec-1", cell, _nothing) == []


# --------------------------------------------------------------------------
# somebody else brings the files in while the agent is asking
# --------------------------------------------------------------------------


WHO_WAITS = pytest.mark.parametrize("person", [False, True], ids=["agent", "person"])


@WHO_WAITS
@DEFAULT
def test_what_a_background_cell_has_brought_in_is_listed_at_once(
    client, lab, monkeypatch, person
):
    """The Cell would do it when it ends. That can be hours from now, and whoever asks
    has just been told that the job is over."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    result, manager = ComputeManager.result, state.dispatcher.compute

    def collect():
        return result(manager, {"job_id": job_id})

    with _background_cell(client, state):
        if person:
            status, task = _refresh_while(client, monkeypatch, frame, job_id, collect)
            assert (status, task["status"]) == (200, states.SUCCEEDED)
        else:
            polled = _poll_while(client, state, job_id, collect)
            assert polled == ("[Tool: compute_result]\nexit_code=0", True)
        assert _registered(client, frame) == _results_of(job_id)

    assert lab.count(_is_transfer) == 1
    assert _registered(client, frame) == _results_of(job_id)


@DEFAULT
def test_what_it_had_brought_in_before_is_left_to_the_cell(client, lab):
    """The agent did not wait for that. It may be asking for the third time, while the
    Cell works on the files."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")

    with _background_cell(client, state):
        state.dispatcher.compute.result({"job_id": job_id})
        assert _poll(client, state, job_id)[1] is True
        assert _registered(client, frame) == {}

    assert _registered(client, frame) == _results_of(job_id)
    [only] = _history(client, frame, f"hpc/{job_id}/answer.txt")
    assert only["producing_cell_id"] == "exec-1"


@WHO_WAITS
@EVERY_FLAG
@pytest.mark.parametrize("wrote", ["", "42 seconds"], ids=["as it came", "changed"])
def test_what_a_sub_agent_has_brought_in_is_listed(
    client, lab, monkeypatch, person, wrote
):
    """It went on by itself, so nobody looks at what it leaves in the workspace. That
    goes for a file that it has changed since, too: no Cell is there to list it."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    answer = Path(client.owner_key(frame)) / "hpc" / job_id / "answer.txt"
    _frame, dispatcher = _sub_agent(client, state)
    sub_agent = LocalActionExecutor(None, dispatcher, _no_cell, _no_cell)

    def ask_and_go_on():
        sub_agent.execute(
            NativeToolBatch((_the_call(job_id),)), ModelReply(), RunState([])
        )
        assert answer.read_text() == "42\n"
        if wrote:
            answer.write_text(wrote)

    _ask_while(client, monkeypatch, state, job_id, person, ask_and_go_on)

    assert lab.count(_is_transfer) == 1
    assert _registered(client, frame) == _results_of(job_id)
    assert _versions(client, frame, answer) == [(wrote or "42\n", None)]
    assert _copies_without_a_version(client, frame) == set()


def _no_cell(*_args):
    raise AssertionError("it only asks after a job")


@DEFAULT
def test_a_cell_that_ends_at_that_moment_does_not_list_them_again(
    client, lab, monkeypatch
):
    """It has found them before the agent could say that they are taken care of. So
    both are at it, and neither sees a version of the other's."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    collect, register = state.dispatcher.compute.result, ArtifactManager.register_file
    agent = threading.current_thread()
    ending, polled = threading.Event(), threading.Event()

    def slowly(self, *args, **kwargs):
        if threading.current_thread() is not agent and not ending.is_set():
            ending.set()
            polled.wait(1)
        return register(self, *args, **kwargs)

    cell = _background_cell(client, state)
    cell.__enter__()
    end = threading.Thread(target=cell.__exit__, args=(None, None, None), daemon=True)

    def brought_in():
        collect({"job_id": job_id})
        end.start()
        assert ending.wait(60), "the Cell has found nothing"

    monkeypatch.setattr(ArtifactManager, "register_file", slowly)
    assert _poll_while(client, state, job_id, brought_in)[1] is True
    polled.set()
    end.join(60)

    assert not end.is_alive()
    assert _registered(client, frame) == _results_of(job_id)


@WHO_WAITS
@DEFAULT
@pytest.mark.parametrize("who", ["the Cell", "a refresh that could not list it"])
def test_a_file_that_the_cell_has_written_to_since_is_left_to_it(
    client, lab, monkeypatch, person, who
):
    """What is in it now is not what the job has left there, and is not finished."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    collect = state.dispatcher.compute.result
    answer = Path(client.owner_key(frame)) / "hpc" / job_id / "answer.txt"

    def it_comes_and_the_cell_goes_on():
        if who == "the Cell":
            collect({"job_id": job_id})
        else:
            with monkeypatch.context() as broken:
                broken.setattr(ArtifactManager, "register_file", _locked)
                _refresh(client, frame, job_id)
        answer.write_text("42 and still counting")

    happens = it_comes_and_the_cell_goes_on
    with _background_cell(client, state):
        _ask_while(client, monkeypatch, state, job_id, person, happens)
        untouched = ["stderr.log", "stdout.log"]
        assert _registered(client, frame) == _results_of(job_id, untouched)
        answer.write_text("43")

    assert _registered(client, frame) == _results_of(job_id)
    assert _versions(client, frame, answer) == [("43", "exec-1")]
    assert _copies_without_a_version(client, frame) == set()


@WHO_WAITS
@DEFAULT
@pytest.mark.parametrize(
    "step, at, to, was_taken",
    [
        ("register_file", "a.csv", "b.csv", False),
        ("freeze_capture_snapshot", "b.csv", "b.csv", False),
        ("register_file", "b.csv", "b.csv", True),
        ("register_file", "b.csv", "a.csv", True),
    ],
    ids=["at the one before", "about to take it", "has taken it", "at the next one"],
)
def test_what_the_cell_writes_while_the_poll_is_at_it_is_the_cells(
    client, lab, monkeypatch, person, step, at, to, was_taken
):
    """A poll takes seconds over many files, and the Cell goes on. What it had only
    half written got on the list, and as nobody's work.

    What the job had left there is listed if the poll has taken it by then.
    """
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 1 > a.csv; echo 1 > b.csv")
    table = Path(client.owner_key(frame)) / "hpc" / job_id / to
    collect = partial(state.dispatcher.compute.result, {"job_id": job_id})

    with _background_cell(client, state):
        with monkeypatch.context() as meanwhile:
            _when_it_comes_to(meanwhile, step, at, lambda: table.write_text("2"))
            _ask_while(client, meanwhile, state, job_id, person, collect)
        assert table.read_text() == "2"
        of_the_job = [("1\n", None)] if was_taken else []
        assert _versions(client, frame, table) == of_the_job

    assert _versions(client, frame, table) == [*of_the_job, ("2", "exec-1")]
    assert _copies_without_a_version(client, frame) == set()


@WHO_WAITS
@DEFAULT
@pytest.mark.parametrize("who", ["the Cell", "a sub-agent"])
def test_what_somebody_saves_while_the_poll_is_at_another_file_stays_current(
    client, lab, monkeypatch, person, who
):
    """The poll had taken the bytes of all files first. So those that the job had left
    in this one came on top of the newer ones."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 1 > a.csv; echo 1 > b.csv")
    table = Path(client.owner_key(frame)) / "hpc" / job_id / "b.csv"
    dispatcher, under_way = state.dispatcher, _background_cell(client, state)
    if who == "a sub-agent":
        dispatcher, under_way = _sub_agent(client, state)[1], nullcontext()

    def save():
        table.write_text("2")
        dispatcher("save_artifact", [{"path": _of(table), "filename": _of(table)}])

    collect = partial(dispatcher.compute.result, {"job_id": job_id})
    with under_way:
        with monkeypatch.context() as meanwhile:
            _when_it_comes_to(meanwhile, "register_file", "a.csv", save)
            _ask_while(client, meanwhile, state, job_id, person, collect)
        assert _versions(client, frame, table) == [("2", None)]

    assert _registered(client, frame) == _results_of(
        job_id, ["a.csv", "b.csv", "stderr.log", "stdout.log"]
    )
    assert _versions(client, frame, table) == [("2", None)]
    assert _copies_without_a_version(client, frame) == set()


@DEFAULT
@pytest.mark.parametrize(
    "name, folder, staged_name, beside, found",
    [
        (
            *("plot.png", VECTOR_TWIN_STAGING, vector_twin_staged_name),
            *(b"%PDF-1.4", "vector_twin_file"),
        ),
        (
            *("plot.pdf", PAGE_PREVIEW_STAGING, page_preview_staged_name),
            *(b"\x89PNG\r\n\x1a\n", "page_preview_file"),
        ),
    ],
    ids=["a picture", "a PDF"],
)
def test_the_jobs_figure_does_not_get_what_belongs_to_a_later_one(
    client, lab, monkeypatch, name, folder, staged_name, beside, found
):
    """A kernel puts a PDF beside a picture that it saves, and a picture beside a PDF.
    It waits there for the version. When the Cell draws the job's figure anew while the
    refresh lists the job's own, that got it."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, f"echo 1 > {name}")
    figure = state.workspace / "hpc" / job_id / name
    staged = state.workspace.joinpath(*folder, staged_name(_of(figure)))
    artifacts = client.runner.artifacts
    before = artifacts.snapshot(state.workspace)

    def draw():
        figure.write_text("2")
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(beside)

    collect = partial(state.dispatcher.compute.result, {"job_id": job_id})
    with monkeypatch.context() as meanwhile:
        _when_it_comes_to(meanwhile, "register_file", name, draw)
        _refresh_while(client, meanwhile, frame, job_id, collect)
    client.runner._capture_artifacts(state, 1, "exec-1", before, _nothing, "python")

    assert _versions(client, frame, figure) == [("1\n", None), ("2", "exec-1")]
    of_the_cell, of_the_job = _history(client, frame, _of(figure))
    has = getattr(artifacts, found)
    assert has(client.store.version_meta(of_the_job["version_id"])) is None
    kept = has(client.store.version_meta(of_the_cell["version_id"]))
    assert kept.read_bytes() == beside


@DEFAULT
def test_a_file_names_the_machine_that_its_own_bytes_are_from(client, lab, monkeypatch):
    """A sub-agent folds, and writes that over the job's file while the poll is at
    another one. The bytes of the job were listed, and with the name of the machine."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 1 > a.pdb; echo 1 > b.pdb")
    model = Path(client.owner_key(frame)) / "hpc" / job_id / "b.pdb"
    client.runner._wire_delegation(state)
    written = state.delegation_runner._tree.written_files
    _its_frame, dispatcher = _sub_agent(client, state)

    def fold():
        model.write_text("2")
        written.record_remote(str(model), [{"host": "gpu-box", "service": "esmfold"}])

    _when_it_comes_to(monkeypatch, "register_file", "a.pdb", fold)
    collect = partial(dispatcher.compute.result, {"job_id": job_id})
    _poll_while(client, state, job_id, collect)

    assert _versions(client, frame, model) == [("2", None)]
    assert _machines(client, frame, _of(model)) == ["gpu-box"]
    assert _machines(client, frame, _of(model.with_name("a.pdb"))) == []


@DEFAULT
def test_a_cell_that_folded_a_file_can_still_say_so(client, lab, monkeypatch):
    """Another Cell has ended first and listed the file, without a machine. That is
    neither what the job had left there, nor the poll's to take care of."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 1 > model.pdb")
    model = Path(client.owner_key(frame)) / "hpc" / job_id / "model.pdb"
    collect = state.dispatcher.compute.result
    folds = _background_cell(client, state)
    other = _background_cell(client, state, "exec-2")
    evidence = RunEvidence()
    evidence.remote.append({"host": "gpu-box", "service": "esmfold"})
    evidence.written.add(_of(model))

    def fold_and_the_other_ends():
        collect({"job_id": job_id})
        model.write_text("2")
        other.__exit__(None, None, None)

    with folds:
        other.__enter__()
        _poll_while(client, state, job_id, fold_and_the_other_ends)
        assert _versions(client, frame, model) == [("2", "exec-2")]
        folds.record_background_outcome({RUN_EVIDENCE: evidence, "code": "fold()"})

    assert _versions(client, frame, model) == [("2", "exec-2"), ("2", "exec-1")]
    assert _machines(client, frame, _of(model)) == ["gpu-box"]


@DEFAULT
@pytest.mark.parametrize("cell", [True, False], ids=["a Cell is at it", "nobody is"])
def test_what_could_not_be_listed_of_another_job_is_left_to_the_cell_at_it(
    client, lab, monkeypatch, cell
):
    """A refresh has brought it in while the agent waits for a job of its own. If no
    run will list those files, the poll is the last one that can. If a Cell will, one
    of them got a version of what that had written so far."""
    frame = client.session()
    state = _agent(client, frame)
    other_job = _ended(client, lab, frame, "echo 42 > answer.txt")
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    answer = Path(client.owner_key(frame)) / "hpc" / other_job / "answer.txt"
    both = _results_of(job_id) | _results_of(other_job)

    def the_other_one_comes():
        with monkeypatch.context() as broken:
            broken.setattr(ArtifactManager, "register_file", _locked)
            _refresh(client, frame, other_job)
        if cell:
            answer.write_text("42 and still counting")

    with _background_cell(client, state) if cell else nullcontext():
        _poll_while(client, state, job_id, the_other_one_comes)
        listed = _results_of(job_id) if cell else both
        assert _registered(client, frame) == listed
        if cell:
            answer.write_text("43")

    assert _registered(client, frame) == both
    last = ("43", "exec-1") if cell else ("42\n", None)
    assert _versions(client, frame, answer) == [last]


def _files_of_a_job(state, *names) -> list[Path]:
    """They are in the workspace, and hold ``1``."""
    folder = state.workspace / "hpc" / "job-1"
    folder.mkdir(parents=True)
    for name in names:
        (folder / name).write_text("1")
    return [folder / name for name in names]


def _as_it_came(path: Path) -> dict[str, str]:
    return {str(path): hashlib.sha256(b"1").hexdigest()}


def _write_on(monkeypatch, path, times) -> None:
    """Somebody adds to a file so many times, always when a copy is being made of it."""
    fsync, left = os.fsync, iter(range(times))

    def meanwhile(descriptor):
        if next(left, None) is not None:
            with path.open("a") as file:
                file.write("2")
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", meanwhile)


@DEFAULT
@pytest.mark.parametrize("changing", [False, True], ids=["changed", "changing"])
@pytest.mark.parametrize(
    "run", ["began before", "began since", "of another session", "over since"]
)
def test_a_changed_file_is_left_to_a_run_only_if_that_lists_it(
    client, monkeypatch, run, changing
):
    """If nobody does, the file is listed as it is. That is so as well when it changes
    in the middle of being copied."""
    frame = client.session()
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    [answer] = _files_of_a_job(state, "answer.txt")
    came = _as_it_came(answer)
    elsewhere = _agent(client, client.session()).workspace

    if run == "began since" and not changing:
        answer.write_text("12")
    under_way = artifacts.snapshot(
        elsewhere if run == "of another session" else state.workspace
    )
    if run == "over since":
        artifacts.capture_background(state, "exec-1", under_way, _nothing)
    if changing:
        _write_on(monkeypatch, answer, 1)
    elif run != "began since":
        answer.write_text("12")
    artifacts.capture_collected(state, came, _nothing)

    assert answer.read_text() == "12"
    left = run == "began before" or (run == "began since" and changing)
    assert _versions(client, frame, answer) == ([] if left else [("12", None)])
    assert _copies_without_a_version(client, frame) == set()


@DEFAULT
def test_a_file_that_somebody_goes_on_writing_to_gets_no_version(client, monkeypatch):
    """The copy that a version keeps was made in the middle of it, and did not fit the
    checksum of that version. The other files are listed all the same."""
    frame = client.session()
    state = _agent(client, frame)
    restless, other = _files_of_a_job(state, "a.csv", "b.csv")
    came = _as_it_came(restless) | _as_it_came(other)

    _write_on(monkeypatch, restless, 1000)
    client.runner.artifacts.capture_collected(state, came, _nothing)

    assert _registered(client, frame) == {_of(other): 1}
    assert _copies_without_a_version(client, frame) == set()


@DEFAULT
def test_a_file_of_which_no_copy_can_be_made_is_listed_as_any_other(
    client, monkeypatch
):
    """Nobody writes to it, but there is no room for the copy, for one."""
    frame = client.session()
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    [table] = _files_of_a_job(state, "a.csv")

    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(artifacts, "freeze_capture_snapshot", full)
    artifacts.capture_collected(state, _as_it_came(table), _nothing)

    assert _versions(client, frame, table) == [("1", None)]


@DEFAULT
@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a file it cannot read",
)
def test_a_file_that_cannot_be_read_by_then_is_left_to_the_cell(client):
    """The others are listed all the same."""
    frame = client.session()
    state = _agent(client, frame)
    under_way = client.runner.artifacts.snapshot(state.workspace)
    closed, other = _files_of_a_job(state, "a.csv", "b.csv")
    came = _as_it_came(closed) | _as_it_came(other)

    closed.chmod(0)
    client.runner.artifacts.capture_collected(state, came, _nothing)
    closed.chmod(0o600)

    assert _registered(client, frame) == {_of(other): 1}
    client.runner.artifacts.capture_background(state, "exec-1", under_way, _nothing)
    assert _versions(client, frame, closed) == [("1", "exec-1")]
    assert _versions(client, frame, other) == [("1", None)]


@DEFAULT
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_pipe_in_the_place_of_a_file_does_not_hold_up_the_poll(client, monkeypatch):
    """Opening one for reading takes until somebody writes to it."""
    frame = client.session()
    state = _agent(client, frame)
    table, other = _files_of_a_job(state, "a.csv", "b.csv")
    came = _as_it_came(table) | _as_it_came(other)

    def put_a_pipe_there():
        table.unlink()
        os.mkfifo(table)

    _when_it_comes_to(monkeypatch, "freeze_capture_snapshot", "a.csv", put_a_pipe_there)
    register = partial(client.runner.artifacts.capture_collected, state, came, _nothing)
    poll = threading.Thread(target=register, daemon=True)
    poll.start()
    poll.join(30)

    assert not poll.is_alive()
    assert _registered(client, frame) == {_of(other): 1}


@DEFAULT
def test_a_file_that_the_list_has_by_then_is_done_with(client, monkeypatch):
    """A Cell has ended and listed it. If somebody writes to it while the poll looks at
    the next one, that is not for the poll to list."""
    frame = client.session()
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    listed, other = _files_of_a_job(state, "a.csv", "b.csv")
    artifacts.register_file(state, listed, "exec-1", _nothing)
    freeze = artifacts.freeze_capture_snapshot

    def go_on(name, path):
        listed.write_text("2")
        return freeze(name, path)

    monkeypatch.setattr(artifacts, "freeze_capture_snapshot", go_on)
    artifacts.capture_collected(
        state, _as_it_came(listed) | _as_it_came(other), _nothing
    )

    assert _versions(client, frame, listed) == [("1", "exec-1")]
    assert _versions(client, frame, other) == [("1", None)]


@DEFAULT
def test_a_receipt_that_does_not_fit_keeps_no_file_off_the_list(client):
    """It is for a file of the poll's own. That one is listed without it, and what
    somebody else brought in meanwhile is listed as well."""
    frame = client.session()
    state = _agent(client, frame)
    own, other = _files_of_a_job(state, "a.csv", "b.csv")
    receipt = {"filename": _of(own), "checksum": "0" * 64, "source": {}}

    with pytest.raises(ArtifactOperationError, match="did not match captured bytes"):
        client.runner.artifacts.capture_collected(
            state,
            {str(own): None} | _as_it_came(other),
            _nothing,
            artifact_receipts={_of(own): receipt},
        )

    assert _versions(client, frame, own) == [("1", None)]
    assert _versions(client, frame, other) == [("1", None)]
    assert _copies_without_a_version(client, frame) == set()


@DEFAULT
def test_a_file_that_could_not_be_read_when_it_came_is_not_taken(client):
    """The job's record has no checksum of it. Where delivery is guaranteed, the poll
    would fail because of it."""
    arrived = {"a.csv": None, "b.csv": "0" * 64}
    assert client.runner.artifacts.left_unregistered({}, arrived) == {"b.csv": "0" * 64}


@DEFAULT
def test_a_cell_that_is_over_by_then_lists_what_it_has_written(
    client, lab, monkeypatch
):
    """It knows which files that are, and has not come to them yet."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    answer = Path(client.owner_key(frame)) / "hpc" / job_id / "answer.txt"
    collect, settle = state.dispatcher.compute.result, ArtifactManager._settle_run
    agent = threading.current_thread()
    is_over, polled = threading.Event(), threading.Event()

    def then_wait(self, *args, **kwargs):
        settle(self, *args, **kwargs)
        if threading.current_thread() is not agent:
            is_over.set()
            assert polled.wait(60), "the agent was never answered"

    cell = _background_cell(client, state)
    cell.__enter__()
    end = threading.Thread(target=cell.__exit__, args=(None, None, None), daemon=True)

    def collect_and_end():
        collect({"job_id": job_id})
        answer.write_text("43")
        end.start()
        assert is_over.wait(60), "the Cell did not end"

    monkeypatch.setattr(ArtifactManager, "_settle_run", then_wait)
    _poll_while(client, state, job_id, collect_and_end)
    polled.set()
    end.join(60)

    assert not end.is_alive()
    assert _registered(client, frame) == _results_of(job_id)
    assert _versions(client, frame, answer) == [("43", "exec-1")]


@DEFAULT
@pytest.mark.parametrize("fails", ["", "answer.txt", "stdout.log"])
def test_a_cell_that_has_found_them_by_then_does_not_list_them_again(
    client, lab, monkeypatch, fails
):
    """A foreground Cell has collected the job and is over. It has looked for its files
    before the refresh says that it takes care of them, and comes to them later. What
    the refresh could not list, because one ``fails``, is left to the Cell."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    artifacts, collect = client.runner.artifacts, state.dispatcher.compute.result
    before = artifacts.snapshot(state.workspace)
    look, settle, register = (
        getattr(ArtifactManager, step)
        for step in ("_not_left_to_a_run", "_settle_run", "register_file")
    )
    waited = threading.current_thread()
    has_found_them, is_at_it = threading.Event(), threading.Event()
    ended: list = []

    def end():
        client.runner._capture_artifacts(state, 1, "exec-1", before, _nothing, "python")

    cell = threading.Thread(target=lambda: ended.extend(_at_once(end)), daemon=True)

    def first_the_cell(self, *args):
        cell.start()
        assert has_found_them.wait(60), "the Cell did not end"
        return look(self, *args)

    def then_wait(self, session, run, *args):
        settle(self, session, run, *args)
        if run is before:
            has_found_them.set()
            assert is_at_it.wait(60), "the refresh has nothing to list"

    def while_the_cell_goes_on(self, session, path, *args, **kwargs):
        if threading.current_thread() is waited:
            is_at_it.set()
            cell.join(0.3)
            if path.name == fails:
                raise sqlite3.OperationalError("database is locked")
        return register(self, session, path, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "_not_left_to_a_run", first_the_cell)
    monkeypatch.setattr(ArtifactManager, "_settle_run", then_wait)
    monkeypatch.setattr(ArtifactManager, "register_file", while_the_cell_goes_on)
    happens = partial(collect, {"job_id": job_id})
    _refresh_while(client, monkeypatch, frame, job_id, happens)
    cell.join(60)

    assert ended == [None]
    assert _registered(client, frame) == _results_of(job_id)
    by = {
        Path(name).name: _history(client, frame, name)[0]["producing_cell_id"]
        for name in _results_of(job_id)
    }
    in_order = ["answer.txt", "stderr.log", "stdout.log"]
    first = in_order.index(fails) if fails else len(in_order)
    assert by == dict.fromkeys(in_order[:first]) | dict.fromkeys(
        in_order[first:], "exec-1"
    )


@DEFAULT
def test_a_cell_that_has_written_the_same_again_lists_its_work(client, lab):
    """The bytes are those that a refresh has listed, but the Cell wrote them since."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    before = client.runner.artifacts.snapshot(state.workspace)
    assert _refresh(client, frame, job_id)[0] == 200
    answer = state.workspace / f"hpc/{job_id}/answer.txt"

    answer.write_text("42\n")
    client.runner._capture_artifacts(state, 1, "exec-1", before, _nothing, "python")

    assert _versions(client, frame, answer) == [("42\n", None), ("42\n", "exec-1")]
    assert _registered(client, frame) == _results_of(job_id) | {_of(answer): 2}


@pytest.fixture
def whose(request, monkeypatch):
    """Whose Cell it is. A sub-agent's lists its files where delivery is guaranteed."""
    if request.param == "a sub-agent's":
        monkeypatch.setenv(STAGE_1, "1")
    return request.param


@pytest.mark.parametrize("client", [STAGE_11], ids=["stage 11"], indirect=True)
@pytest.mark.parametrize("whose", ["the agent's", "a sub-agent's"], indirect=True)
@pytest.mark.parametrize("ends", ["later", "while they are being listed"])
def test_a_cell_lists_the_files_that_it_has_receipts_for(
    whose, client, lab, monkeypatch, ends
):
    """With Stage 11 a Cell that collects a job gets a receipt for each file, and fails
    if one is left over. So it did when somebody who waited for the same job, a person
    or the agent, had listed the files by then. They come without a word of where they
    are from, and the Cell adds that."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    artifacts, receipts = client.runner.artifacts, []
    of_a_sub_agent = whose == "a sub-agent's"
    dispatcher = state.dispatcher
    if of_a_sub_agent:
        its_frame, dispatcher = _sub_agent(client, state)
        hooks = artifacts.delegated_cell_hooks(state, its_frame, _nothing)
        token = hooks.before(None)
    else:
        before = artifacts.snapshot(state.workspace)

    def collect():
        with dispatcher.bind_artifact_receipt_scope() as scope:
            dispatcher("compute_result", [{"provider": "ssh:lab", "job_id": job_id}])
        receipts.extend(scope)

    def end():
        (state.workspace / "notes.txt").write_text("It is 42.")
        if of_a_sub_agent:
            came = {"id": "exec-1", "_openai4s_artifact_receipts": receipts}
            hooks.after(None, token, came)
        else:
            client.runner._capture_artifacts(
                state, 1, "exec-1", before, _nothing, "python", receipts
            )

    register, waited = ArtifactManager.register_file, threading.current_thread()
    ended: list = []
    cell = threading.Thread(target=lambda: ended.extend(_at_once(end)), daemon=True)

    def meanwhile(self, *args, **kwargs):
        if ends != "later" and threading.current_thread() is waited and not cell.ident:
            cell.start()
            cell.join(1)
        return register(self, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "register_file", meanwhile)
    _ask_while(client, monkeypatch, state, job_id, not of_a_sub_agent, collect)
    if ends == "later":
        assert _registered(client, frame) == _results_of(job_id)
        cell.start()
    cell.join(60)

    assert ended == [None]
    files = _results_of(job_id)
    assert _registered(client, frame) == dict.fromkeys(files, 2) | {"notes.txt": 1}
    for name in files:
        assert _history(client, frame, name)[0]["producing_cell_id"] == "exec-1"
        source = _source(client, frame, name)
        assert (source["kind"], source["job_id"]) == ("remote_compute", job_id)
    assert _copies_without_a_version(client, frame) == set()


@EVERY_FLAG
def test_a_poll_that_cannot_wait_any_longer_leaves_them_to_the_refresh(
    client, lab, monkeypatch
):
    """The outcome is on record by then, and the refresh is still at the files."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    register, agent = ArtifactManager.register_file, threading.current_thread()
    begun, polled = threading.Event(), threading.Event()
    answers: list = []

    def slowly(self, *args, **kwargs):
        if threading.current_thread() is not agent:
            begun.set()
            assert polled.wait(60), "the agent was never answered"
        return register(self, *args, **kwargs)

    refresh = threading.Thread(
        target=lambda: answers.append(_refresh(client, frame, job_id)), daemon=True
    )

    def refreshed():
        refresh.start()
        assert begun.wait(60), "the refresh has nothing to list"
        monkeypatch.setattr(ComputeManager, "_HELPER_TIMEOUT_S", 0.1)

    monkeypatch.setattr(ArtifactManager, "register_file", slowly)
    assert _poll_while(client, state, job_id, refreshed)[1] is True
    listed_by_then = _registered(client, frame)
    polled.set()
    refresh.join(60)

    assert [status for status, _task in answers] == [200]
    assert listed_by_then == {}
    assert _registered(client, frame) == _results_of(job_id)


@DEFAULT
def test_a_file_that_is_gone_by_then_does_not_keep_the_others_off_the_list(client):
    """It was on the list once, and a Cell has deleted it since."""
    frame = client.session()
    state = _agent(client, frame)
    artifacts = client.runner.artifacts
    gone, there = _files_of_a_job(state, "gone.txt", "there.txt")
    artifacts.capture_collected(state, [str(gone)], _nothing)
    gone.unlink()

    artifacts.capture_collected(state, [str(gone), str(there)], _nothing)
    assert _registered(client, frame) == {_of(gone): 1, _of(there): 1}
    there.write_text("2")
    artifacts.capture_collected(state, _as_it_came(gone) | _as_it_came(there), _nothing)
    assert _registered(client, frame) == {_of(gone): 1, _of(there): 2}


def test_only_what_the_refresh_could_not_list_is_left_to_the_poll(
    client, lab, monkeypatch
):
    """One file was on the list by then, and has its version."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    register, agent = ArtifactManager.register_file, threading.current_thread()
    tried: list[str] = []

    def second_fails(self, session, path, *args, **kwargs):
        if threading.current_thread() is not agent:
            tried.append(path.name)
            if len(tried) == 2:
                raise sqlite3.OperationalError("database is locked")
        return register(self, session, path, *args, **kwargs)

    monkeypatch.setattr(ArtifactManager, "register_file", second_fails)
    _poll_while(client, state, job_id, lambda: _refresh(client, frame, job_id))

    assert len(tried) == 2
    assert _registered(client, frame) == _results_of(job_id)


def test_a_job_of_another_branch_is_left_to_that_branch(client, lab):
    """The conversation that both have names the job. But its files belong in the
    folder of the branch that sent it, and on the list of that one only."""
    frame = client.session()
    _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    branch = _another_branch(client, frame)

    state = _open(client, frame, branch)
    observation, _ok = _poll(client, state, job_id)
    assert "no such job" in observation
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING
    assert _collected(client, frame, job_id) == []
    assert (_registered(client, frame), _listed(client, frame)) == ({}, [])

    state = _open(client, frame, frame)
    assert _poll(client, state, job_id)[1] is True
    assert _listed(client, frame) == sorted(_results_of(job_id))
    _open(client, frame, branch)
    assert _listed(client, frame) == []


def test_files_that_arrive_when_their_branch_was_left_wait_for_it(client, lab):
    """A switch waits until the turn that asks is over. Should a poll outlast its
    branch all the same, what a refresh and a cancel do in that case holds for it."""
    frame = client.session()
    left = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    _open(client, frame, _another_branch(client, frame))
    events: list[dict] = []

    _poll(client, left, job_id, events.append)

    assert client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
    assert _collected(client, frame, job_id) == [], "in the folder of the open branch"
    assert (left.workspace / "hpc" / job_id / "answer.txt").read_text() == "42\n"
    assert _registered(client, frame) == _results_of(job_id)
    assert _listed(client, frame) == []
    assert [event for event in events if event["type"] == "artifact_created"] == []

    _open(client, frame, frame)
    assert _listed(client, frame) == sorted(_results_of(job_id))


def test_they_wait_for_it_also_when_the_open_branch_has_the_same(client, lab):
    """The list is that of the open branch. A file on it with the same name and the
    same bytes does not say that the branch which was left has one."""
    frame = client.session()
    left = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    opened = _open(client, frame, _another_branch(client, frame))
    same = opened.workspace / "hpc" / job_id / "answer.txt"
    same.parent.mkdir(parents=True)
    same.write_text("42\n")
    client.runner.artifacts.register_file(opened, same, None, _nothing)
    assert _listed(client, frame) == [_of(same)]

    _poll(client, left, job_id)

    assert _listed(client, frame) == [_of(same)]
    _open(client, frame, frame)
    assert _listed(client, frame) == sorted(_results_of(job_id))


@DEFAULT
def test_a_poll_is_not_another_run_for_a_cell(client, lab):
    """A Cell that was alone names the machine on whatever has changed. A poll changes
    nothing outside the job's own folder, and that is not taken for the Cell's."""
    state = _agent(client, client.session())
    artifacts = client.runner.artifacts
    earlier = artifacts.watch(state.workspace, "hpc/job-1")
    cell = artifacts.snapshot(state.workspace)
    later = artifacts.watch(state.workspace, "hpc/job-2")
    assert earlier == later == {}
    assert cell.alone is True


@DEFAULT
@pytest.mark.parametrize("broken", [False, True], ids=["registered", "broken"])
def test_a_background_cell_that_waits_for_the_job(client, lab, monkeypatch, broken):
    """It is answered once the poll has put the files on the list, and leaves them
    there. When that has failed, it is the last one that can do it. With Stage 11 a
    background Cell is refused the result of a job."""
    frame = client.session()
    state = _agent(client, frame)

    def poll(client, _frame, job_id):
        return _poll(client, state, job_id)

    def background(state, job_id):
        lease = state.trusted_capture.background()
        with BackgroundCaptureLifetime(client.runner.artifacts, state, lease, _nothing):
            result = state.dispatcher.compute.result({"job_id": job_id})
        assert result["status"] == states.SUCCEEDED

    job_id, polled, _ran = _collect_under_a_poll(
        client, lab, monkeypatch, state, poll, background, broken=broken
    )

    assert polled[1] is True, polled
    assert _registered(client, frame) == _results_of(job_id)


@DEFAULT
def test_files_that_a_poll_could_not_register_are_left_to_the_background_cell(
    client, lab, monkeypatch
):
    """The agent has its answer all the same. The Cell is then the last one that
    can put them on the list."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    lease = state.trusted_capture.background()
    with BackgroundCaptureLifetime(client.runner.artifacts, state, lease, _nothing):
        with monkeypatch.context() as broken:
            broken.setattr(ArtifactManager, "register_file", _locked)
            assert _poll(client, state, job_id)[1] is True
        assert _registered(client, frame) == {}
        assert len(_collected(client, frame, job_id)) == 3
    assert _registered(client, frame) == _results_of(job_id)


@pytest.mark.parametrize(
    "client", [STAGE_1, STAGE_11], ids=["stage 1", "stage 11"], indirect=True
)
def test_where_delivery_is_guaranteed_such_a_poll_fails(client, lab, monkeypatch):
    """And it is not to be sent again, because the files have arrived."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    monkeypatch.setattr(ArtifactManager, "register_file", _locked)

    with pytest.raises(RuntimeError, match="trusted Artifact capture failed") as error:
        _poll(client, state, job_id)

    assert error.value.output_committed is True
    assert len(_collected(client, frame, job_id)) == 3
    assert _registered(client, frame) == {}


def test_the_jobs_files_do_not_get_somebody_elses_origin(client, lab):
    """What no Cell asked for waits in the session. It was not computed by the job."""
    frame = client.session()
    state = _agent(client, frame)
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    science = state.dispatcher._remote_science_service
    science.record_remote_provenance("fold", "gpu-box", "esmfold", "/tmp/fold", "{}")

    assert _poll(client, state, job_id)[1] is True

    assert _registered(client, frame) == _results_of(job_id)
    assert _machines(client, frame, f"hpc/{job_id}/answer.txt") == []
