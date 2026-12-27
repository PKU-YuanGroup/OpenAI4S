"""Deleting a session, a branch or a project in which remote jobs still run.

`DELETE` answered 200 and said nothing of them. An ssh job went on, a rented sandbox
went on billing, and from then on their list and their cancel answered 404, no other
session could reach them, and their record said `running` for good. Nor could the person
have known: the page did not mention jobs, and one that was started on another branch is
not on the list of the branch that is open.

The first request is refused now. It says how many jobs there are and where, and one with
`leave_remote_jobs=1` deletes as before. A job that can never be shown to have ended would
otherwise keep its session for good.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from openai4s.compute import states
from openai4s.execution import ExecutionCancelled
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.server.session_deletion import MAX_JOB_PLACES, branch_workspace
from tests.test_compute_task_centre import _cancel, _Client
from tests.test_compute_warm_sandbox import _Web, cloud  # noqa: F401  (fixture reuse)
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _body_json,
    _fast_pbkdf2,
    _login,
    _speak,
    _TeamDaemon,
)

LEAVE = "?leave_remote_jobs=1"


@pytest.fixture
def client(tmp_path):
    return _Client(tmp_path)


def _delete(client, path):
    return client._call("DELETE", path, None)


def _branch(client, frame, name):
    base = f"/frames/{frame}/branches"
    status, checkpoint = client.post(f"{base}/checkpoints", {"reason": "manual"})
    assert status == 200, checkpoint
    fork = {"from_checkpoint_id": checkpoint["checkpoint_id"], "name": name}
    status, branch = client.post(f"{base}/fork", fork)
    assert status == 200, branch
    return branch["branch_id"]


def _job(client, frame, job_id, *, branch=None, status=states.RUNNING, folder=None):
    """On record as an agent leaves it there: under the folder of its branch, with
    every link in the path resolved."""
    if folder is None:
        runner = client.runner
        folder = runner.workspace_for_branch(frame, branch or frame).resolve()
    client.store.create_compute_job(
        job_id=job_id, provider="ssh:lab", status="queued", owner_key=str(folder)
    )
    for step in dict.fromkeys(("staging", status)):
        if step != "queued":
            client.store.update_compute_job(job_id, status=step)


def _refused(answer, live, places):
    """`places` is (session, branch, its name, jobs) for each of them, in order."""
    status, body = answer
    assert (status, body["code"]) == (409, "remote_jobs_running"), body
    assert body["live_jobs"] == live
    assert [
        (p["frame_id"], p["branch_id"], p["branch_name"], p["live_jobs"])
        for p in body["places"]
    ] == places
    # A script reads the sentence: how many, and how to go on.
    assert f"{live} remote job{'s' if live > 1 else ''} may still be" in body["error"]
    assert "leave_remote_jobs=1" in body["error"]
    return body


# --------------------------------------------------------------------------
# the three deletions
# --------------------------------------------------------------------------


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("what", ["session", "project"])
def test_a_job_that_an_agent_started_is_told_of_and_nothing_is_deleted(
    tmp_path, cloud, what  # noqa: F811
):
    """With the real manager, which is what writes down whose job it is."""
    web = _Web(tmp_path)
    job_id = web.submit()["job_id"]
    path = {
        "session": f"/frames/{web.frame}",
        "project": f"/projects/{web.client.project_id}",
    }[what]
    web.client.store.update_frame(web.frame, name="Docking")

    body = _refused(_delete(web.client, path), 1, [(web.frame, web.frame, None, 1)])

    assert body["places"][0]["frame_name"] == "Docking"
    assert body["places"][0]["providers"] == ["byoc:nvidia"]
    # Nothing was touched: the agent keeps its runtime, the job is on the list, and
    # the person can stop it after all. Then there is nothing left to ask about.
    assert web.client.runner._sessions[web.frame] is web.state
    assert [task["job_id"] for task in web.listed()["tasks"]] == [job_id]
    assert _cancel(web.client, web.frame, job_id)[0] == 200
    assert cloud.running == []
    assert _delete(web.client, path)[0] == 200
    assert web.client.store.get_frame(web.frame) is None


@pytest.mark.stubbed_backend
def test_a_job_is_told_of_that_an_agent_started_on_another_branch(
    tmp_path, cloud  # noqa: F811
):
    """With the main line open it is not on the list. It counts for the session, and
    for that branch, but not for a third one."""
    web = _Web(tmp_path)
    client, frame = web.client, web.frame
    base = f"/frames/{frame}/branches"
    first, second = _branch(client, frame, "other dose"), _branch(client, frame, "idle")
    assert client.post(f"{base}/{first}/activate")[0] == 200
    web.state = client.runner._state(frame, client.project_id)
    web.dispatcher = client.runner._ensure_runtime(web.state)
    web.submit()
    assert client.post(f"{base}/{frame}/activate")[0] == 200
    assert web.listed()["total_live_count"] == 0

    there = [(frame, first, "other dose", 1)]
    _refused(_delete(client, f"/frames/{frame}"), 1, there)
    _refused(_delete(client, f"{base}/{first}"), 1, there)
    assert _delete(client, f"{base}/{second}")[0] == 200

    kept = [row["branch_id"] for row in client.get(base)[1]["branches"]]
    assert first in kept and second not in kept
    assert _delete(client, f"{base}/{first}{LEAVE}")[0] == 200
    assert cloud.running == ["sbx-1"], "it was left alone, as the person said"


def test_a_request_that_leaves_the_jobs_deletes_as_before(client):
    """The three of them, with what each has always answered."""
    frame = client.session()
    branch = _branch(client, frame, "b")
    _job(client, frame, "on-the-branch", branch=branch)
    _job(client, frame, "on-the-main-line")
    other = client.session()
    _job(client, other, "in-another-session", status=states.UNKNOWN)

    status, body = _delete(client, f"/frames/{frame}/branches/{branch}{LEAVE}")
    assert status == 200 and body["branch_id"] == branch and body["deleted_at"]
    assert _delete(client, f"/frames/{frame}{LEAVE}") == (200, {"ok": True})
    status, body = _delete(client, f"/projects/{client.project_id}{LEAVE}")
    assert status == 200 and body["deleted"] is True and body["freed_sessions"] == 1

    assert client.store.get_project(client.project_id) is None
    assert client.store.get_frame(frame) is client.store.get_frame(other) is None
    # Their records stay as they are: nobody has seen these jobs end.
    left = {row["job_id"]: row["status"] for row in client.store.live_compute_jobs()}
    assert left == {
        "on-the-branch": states.RUNNING,
        "on-the-main-line": states.RUNNING,
        "in-another-session": states.UNKNOWN,
    }


@pytest.mark.parametrize("value", ["", "0", "false", "no", "later"])
def test_only_a_yes_leaves_the_jobs(client, value):
    frame = client.session()
    _job(client, frame, "j")

    path = f"/frames/{frame}?leave_remote_jobs={value}"

    assert _delete(client, path)[0] == 409
    assert client.store.get_frame(frame) is not None


@pytest.mark.parametrize("status", states.TERMINAL_STATES)
def test_without_a_job_that_may_run_nothing_is_asked(client, status):
    """Neither jobs that have ended nor those of another session are in the way."""
    frame, neighbour = client.session(), client.session()
    branch = _branch(client, frame, "b")
    for number, there in enumerate((frame, branch)):
        job_id = f"over-{number}"
        _job(client, frame, job_id, branch=there)
        client.store.update_compute_job(job_id, status=status)
    _job(client, neighbour, "next-door")

    assert _delete(client, f"/frames/{frame}/branches/{branch}")[0] == 200
    assert _delete(client, f"/frames/{frame}") == (200, {"ok": True})
    # The project has the neighbour in it.
    path = f"/projects/{client.project_id}"
    _refused(_delete(client, path), 1, [(neighbour, neighbour, None, 1)])
    client.store.update_compute_job("next-door", status=status)
    assert _delete(client, path)[0] == 200


@pytest.mark.parametrize("status", states.LIVE_STATES)
def test_every_state_in_which_a_job_may_run_counts(client, status):
    """`unknown` above all: the host did not answer, and the job may be billing."""
    frame = client.session()
    _job(client, frame, "j", status=status)

    _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])


def test_a_project_counts_the_jobs_of_every_session_and_branch(client):
    first, second, idle = client.session(), client.session(), client.session()
    client.store.update_frame(first, name="Docking")
    client.store.update_frame(second, task_summary="Fold it")
    branch = _branch(client, second, "longer")
    _job(client, first, "a")
    _job(client, second, "b")
    _job(client, second, "c", branch=branch)
    _job(client, second, "d", branch=branch)

    body = _refused(
        _delete(client, f"/projects/{client.project_id}"),
        4,
        sorted(
            [
                (first, first, None, 1),
                (second, second, None, 1),
                (second, branch, "longer", 2),
            ],
            key=lambda place: client.store.project_session_ids(client.project_id).index(
                place[0]
            ),
        ),
    )

    assert {(p["frame_id"], p["frame_name"]) for p in body["places"]} == {
        (first, "Docking"),
        (second, "Fold it"),
    }
    assert client.store.get_project(client.project_id) is not None
    assert all(client.store.get_frame(root) for root in (first, second, idle))


def test_a_long_list_of_places_is_cut_and_the_number_is_not(client):
    frames = [client.session() for _ in range(MAX_JOB_PLACES + 2)]
    for number, frame in enumerate(frames):
        _job(client, frame, f"job-{number}")

    status, body = _delete(client, f"/projects/{client.project_id}")

    assert (status, body["live_jobs"]) == (409, len(frames))
    assert len(body["places"]) == MAX_JOB_PLACES


# --------------------------------------------------------------------------
# what is not asked about
# --------------------------------------------------------------------------


def test_a_branch_that_cannot_be_deleted_anyway_says_so_first(client, monkeypatch):
    """Whoever is asked and says yes must not be told then that it is not possible."""
    frame = client.session()
    branch, other = _branch(client, frame, "b"), _branch(client, frame, "c")
    for number, there in enumerate((frame, branch, other)):
        _job(client, frame, f"job-{number}", branch=there)
    base = f"/frames/{frame}/branches"

    assert _delete(client, f"{base}/br-none")[1]["code"] == "branch_not_found"
    assert _delete(client, f"{base}/{frame}")[1]["code"] == "branch_main_line"
    assert client.post(f"{base}/{branch}/activate")[0] == 200
    assert _delete(client, f"{base}/{branch}")[1]["code"] == "branch_active"
    monkeypatch.setattr(client.runner, "_execution_active", lambda _root: True)
    assert _delete(client, f"{base}/{other}")[1]["code"] == "session_busy"


def test_a_sub_agent_s_frame_is_still_no_session(client):
    frame = client.session()
    child = client.store.new_frame(
        parent_id=frame, kind="delegate", project_id=client.project_id
    )
    _job(client, frame, "j")

    status, body = _delete(client, f"/frames/{child}")

    assert (status, body["code"]) == (404, "not_a_session_root")


def test_a_session_that_is_gone_is_not_asked_about(client):
    """To delete it once more has always answered 200, whatever it left behind."""
    frame = client.session()
    _job(client, frame, "j")
    assert _delete(client, f"/frames/{frame}{LEAVE}")[0] == 200

    assert _delete(client, f"/frames/{frame}") == (200, {"ok": True})


def test_the_jobs_of_a_branch_that_was_deleted_are_not_told_of_again(client):
    """They were left on purpose, and no list has them. A session with one would ask
    for good, and its answer could never be to stop them."""
    frame = client.session()
    branch = _branch(client, frame, "b")
    _job(client, frame, "j", branch=branch)
    assert _delete(client, f"/frames/{frame}/branches/{branch}{LEAVE}")[0] == 200

    assert _delete(client, f"/frames/{frame}") == (200, {"ok": True})


def test_the_daemon_can_still_retire_an_old_example_when_it_starts(client):
    """Nobody is there to be asked."""
    frame = client.session()
    _job(client, frame, "j")

    gateway_mod._retire_demo_frame(client.runner, frame)

    assert client.store.get_frame(frame) is None


# --------------------------------------------------------------------------
# when it must not go wrong
# --------------------------------------------------------------------------


@pytest.mark.parametrize("what", ["session", "project"])
def test_a_job_submitted_while_the_session_is_stopped_is_told_of_too(
    client, monkeypatch, what
):
    """A Cell may run until its kernel is stopped, and what it submits by then is on
    record. The first look came too early for it."""
    frame = client.session()
    path = {"session": f"/frames/{frame}", "project": f"/projects/{client.project_id}"}
    stop = client.runner.drop_session

    def submit_then_stop(root, **kwargs):
        _job(client, root, "last-minute", status="staging")
        return stop(root, **kwargs)

    released, revoked = [], []
    service = client.runner.deletions
    with monkeypatch.context() as patch:
        patch.setattr(client.runner, "drop_session", submit_then_stop)
        patch.setattr(service, "_release_compute", released.append)
        patch.setattr(service, "_revoke_shares", revoked.append)
        _refused(_delete(client, path[what]), 1, [(frame, frame, None, 1)])

    assert (released, revoked) == ([], []), "nothing but the runtime was given up"
    assert client.store.get_frame(frame) is not None
    # The job is on the list, and the session can still be deleted.
    assert client.get(f"/frames/{frame}/compute/tasks")[1]["total_live_count"] == 1
    assert _delete(client, path[what] + LEAVE)[0] == 200


def test_a_job_submitted_before_the_branch_is_reached_is_told_of_too(
    client, monkeypatch
):
    """Another tab can open the branch, start one and go back while this request waits
    for its turn. So the look is behind that wait."""
    frame = client.session()
    branch = _branch(client, frame, "b")
    wait = client.runner.mutate_session_domain

    def submit_meanwhile(*args, **kwargs):
        _job(client, frame, "meanwhile", branch=branch)
        return wait(*args, **kwargs)

    monkeypatch.setattr(client.runner, "mutate_session_domain", submit_meanwhile)

    answer = _delete(client, f"/frames/{frame}/branches/{branch}")

    _refused(answer, 1, [(frame, branch, "b", 1)])


@pytest.mark.parametrize("what", ["session", "project"])
def test_a_refusal_gives_everything_back(client, what):
    """Or the next request finds a deletion in progress that is over."""
    frame = client.session()
    _job(client, frame, "j")
    path = {"session": f"/frames/{frame}", "project": f"/projects/{client.project_id}"}

    for _ in range(2):
        _refused(_delete(client, path[what]), 1, [(frame, frame, None, 1)])

    runner = client.runner
    assert runner._deleting_sessions == runner._deleting_projects == set()
    assert runner._frameless_deletion_active is False


def test_a_record_that_cannot_be_read_is_not_no_jobs(client, monkeypatch):
    frame = client.session()
    branch = _branch(client, frame, "b")
    _job(client, frame, "j")

    def broken(*_args, **_kwargs):
        raise sqlite3.DatabaseError("database disk image is malformed at /secret/path")

    monkeypatch.setattr(client.store, "live_compute_jobs", broken)
    for path in (
        f"/frames/{frame}/branches/{branch}",
        f"/frames/{frame}",
        f"/projects/{client.project_id}",
    ):
        status, body = _delete(client, path)
        assert (status, body["code"]) == (503, "compute_record_unavailable"), path
        assert "secret" not in json.dumps(body)
        # It does not keep anybody from deleting.
        assert _delete(client, path + LEAVE)[0] == 200


@pytest.mark.parametrize("gone", [False, True], ids=["folder there", "folder gone"])
@pytest.mark.parametrize("link", ["", "data", "data/agent-workspaces"])
def test_jobs_are_found_behind_a_link_and_without_their_folder(tmp_path, link, gone):
    """The agent writes the resolved path down. The daemon may be configured with
    another one, or somebody removed the folder, and the job runs all the same."""
    data = tmp_path / "data"
    if link:
        (tmp_path / "elsewhere").mkdir()
        (tmp_path / link).parent.mkdir(exist_ok=True)
        (tmp_path / link).symlink_to(tmp_path / "elsewhere")
    client = _Client(data)
    frame = client.session()
    branch = _branch(client, frame, "b")
    _job(client, frame, "j")
    _job(client, frame, "k", branch=branch)
    runner = client.runner
    folders = [runner.workspace_for(frame), runner.workspace_for_branch(frame, branch)]
    if gone:
        for folder in folders:
            folder.rmdir()

    _refused(
        _delete(client, f"/frames/{frame}"),
        2,
        [(frame, frame, None, 1), (frame, branch, "b", 1)],
    )

    assert [folder.exists() for folder in folders] == [not gone] * 2, "it only asks"


def test_a_branch_keeps_its_folder_after_an_update(client):
    """The daemon and the count use one formula, so no other test sees it change. The
    folders and the records of jobs that are there already would all be lost."""
    data = client.runner._ws_root
    hashed = "3defc6e632408e5aedde2b90/1e48e7f960a7daccd1e40c3d"

    assert branch_workspace(data, "f-1", "br-1") == data / ".branches" / hashed
    assert client.runner.workspace_for_branch("f-1", "br-1") == (
        data / ".branches" / hashed
    )
    assert client.runner.workspace_for_branch("f-1", "f-1") == data / "f-1"


def test_a_large_project_without_jobs_costs_one_look(client, monkeypatch):
    for _ in range(5):
        client.session()
    looks = []
    read = client.store.live_compute_jobs
    branches = client.store.list_session_branches
    monkeypatch.setattr(
        client.store,
        "live_compute_jobs",
        lambda *a, **k: looks.append("jobs") or read(*a, **k),
    )
    monkeypatch.setattr(
        client.store,
        "list_session_branches",
        lambda root: looks.append(root) or branches(root),
    )

    client.runner.deletions.refuse_while_jobs_run(
        client.store.project_session_ids(client.project_id)
    )

    assert looks == ["jobs"]


# --------------------------------------------------------------------------
# a session that was stopped for its deletion and is kept
# --------------------------------------------------------------------------


def _takes_work(client, frame) -> bool:
    """A checkpoint waits in the queue that every Cell and every message waits in."""
    path = f"/frames/{frame}/branches/checkpoints"
    status, body = client.post(path, {"reason": "manual"})
    assert status == 200, body
    return True


def _background(client, frame):
    """What runs the background Cells of a session."""
    state = client.runner._state(frame, client.project_id)
    return client.runner._ensure_runtime(state)._bg()


def _fails_once_stopped(client, patch, why):
    """Let a deletion fail when it has stopped its sessions. Returns its answer, and
    the sessions as they are stopped."""
    runner, store, over = client.runner, client.store, []
    stop = runner.drop_session

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    def stop_and_then(root, **kwargs):
        if why == "one more job":
            _job(client, root, f"last-minute-{root}", status="staging")
        assert stop(root, **kwargs)
        over.append(root)
        if why == "the record of jobs is unreadable":
            patch.setattr(store, "live_compute_jobs", broken)
        if why == "the project folder is gone":
            failed = {"state": "error", "error": "it cannot be written"}
            autosave = runner.project_history_autosave
            patch.setattr(autosave, "flush_session", lambda *_a, **_k: failed)

    patch.setattr(runner, "drop_session", stop_and_then)
    if why == "nothing can be deleted":
        patch.setattr(store, "delete_frame", broken)
        patch.setattr(store, "delete_project", broken)
    answer = {
        "one more job": (409, "remote_jobs_running"),
        "the record of jobs is unreadable": (503, "compute_record_unavailable"),
        "the project folder is gone": (409, "project_history_save_failed"),
        "nothing can be deleted": (500, "internal_error"),
    }[why]
    return answer, over


@pytest.mark.parametrize("what", ["session", "project"])
@pytest.mark.parametrize(
    "why",
    [
        "one more job",
        "the record of jobs is unreadable",
        "the project folder is gone",
        "nothing can be deleted",
    ],
)
def test_a_session_that_is_kept_takes_work_again(client, monkeypatch, what, why):
    """Its queue stayed closed. Each Cell, message, checkpoint and switch to another
    branch answered 500 until the daemon was restarted, and in a project those of all
    its sessions, whichever of them had the job."""
    frame, neighbour = client.session(), client.session()
    assert _takes_work(client, frame) and _takes_work(client, neighbour)
    path = {"session": f"/frames/{frame}", "project": f"/projects/{client.project_id}"}
    told = []

    with monkeypatch.context() as patch:
        answer, stopped = _fails_once_stopped(client, patch, why)
        patch.setattr(
            client.runner.hub,
            "emitter",
            lambda root: lambda event: told.append((root, dict(event))),
        )
        status, body = _delete(client, path[what])
        assert (status, body["code"]) == answer, body

    # The history is saved one session after the other, so the first ends it there.
    alone = what == "session" or why == "the project folder is gone"
    assert len(stopped) == (1 if alone else 2)
    assert _takes_work(client, frame) and _takes_work(client, neighbour)
    # An open page hears that the kernel is gone, as after an idle release.
    ended = [
        (root, event["state"], event["ended_reason"])
        for root, event in told
        if event["type"] == "kernel_status"
    ]
    reason = {"session": "frame_deleted", "project": "project_deleted"}[what]
    assert ended == [(root, "ended", reason) for root in stopped]
    # And it can still be deleted.
    if what == "session":
        gone = client.runner.delete_session(frame, leave_remote_jobs=True)
    else:
        gone = client.runner.delete_project(client.project_id, leave_remote_jobs=True)
    assert gone["ok"] is True
    assert client.store.get_frame(frame) is None
    assert (client.store.get_frame(neighbour) is None) is (what == "project")


def test_a_session_that_is_kept_runs_its_next_cell(client, monkeypatch):
    """With real kernels. What the first one knew is gone, as after an idle release."""
    frame = client.session()

    def run(code):
        job = client.runner.submit_repl(frame, client.project_id, code)
        assert job.done.wait(60)
        assert job.result["status"] == "completed", (job.result, job.error)
        return job.result["cell"]["stdout"].strip()

    assert run("dose = 41; print(dose + 1)") == "42"
    with monkeypatch.context() as patch:
        _fails_once_stopped(client, patch, "one more job")
        _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])

    assert run("print('dose' in globals())") == "False"
    assert _delete(client, f"/frames/{frame}{LEAVE}")[0] == 200


def test_a_session_that_the_deletion_did_not_reach_is_left_alone(client, monkeypatch):
    """The second of three cannot be stopped. What runs in the third goes on, and
    what waits there keeps its place."""
    for _ in range(3):
        assert _takes_work(client, client.session())
    first, second, third = client.store.project_session_ids(client.project_id)
    queue = client.runner.executions
    running, waiting = (queue.submit(third, owner="agent") for _ in range(2))
    background = _background(client, third)
    launched = background.launch("import time; time.sleep(60)")["exec_id"]
    service = client.runner.deletions
    stop = service._drop_runtime

    def stop_all_but_the_second(root, reason):
        if root == second:
            raise GatewayError(409, "its history could not be saved", "no")
        stop(root, reason)

    monkeypatch.setattr(service, "_drop_runtime", stop_all_but_the_second)
    status, body = _delete(client, f"/projects/{client.project_id}")

    assert (status, body["code"]) == (409, "no")
    assert _takes_work(client, first) and _takes_work(client, second)
    assert (running.status, waiting.status) == ("running", "queued")
    assert not running.cancellation.is_set() and not waiting.cancellation.is_set()
    job = background._get(launched)
    assert (job.status, job.stop_requested) == ("running", False)
    background.shutdown()


def test_the_next_session_is_not_left_when_one_cannot_be_kept(client, monkeypatch):
    """Whatever ended the deletion, and also when that fails for the one before it."""
    for _ in range(2):
        assert _takes_work(client, client.session())
    first, second = client.store.project_session_ids(client.project_id)
    service = client.runner.deletions
    resume = service._resume_session

    def resume_all_but_the_first(root, reason):
        if root == first:
            raise RuntimeError("no")
        resume(root, reason)

    def interrupted(_project_id):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(service, "_resume_session", resume_all_but_the_first)
        patch.setattr(client.store, "delete_project", interrupted)
        with pytest.raises(KeyboardInterrupt):
            client.runner.delete_project(client.project_id)

    assert _takes_work(client, second)


def test_a_session_whose_stop_breaks_off_has_its_background_cells_back(
    client, monkeypatch
):
    """They are closed first. When the disk is full, or the scheduler does not answer,
    the rest fails, and the session stays as it is with nothing to replace it."""
    frame = client.session()
    background = _background(client, frame)

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(client.runner, "_release_bound_compute_in_execution", broken)
        assert _delete(client, f"/frames/{frame}")[0] == 500

    assert _takes_work(client, frame)
    assert _background(client, frame) is background
    launched = background.launch("print(6 * 7)")["exec_id"]
    background.wait(launched, 60)
    assert background.peek(launched)["stdout"].strip() == "42"
    assert _delete(client, f"/frames/{frame}")[0] == 200


def test_what_a_stopped_background_cell_had_asked_is_withdrawn(client, monkeypatch):
    """Its card stayed for a quarter of an hour. The session went on saying that it
    waited for an answer, "Allow" did nothing, and an idle release passed it over."""
    frame = client.session()
    background = _background(client, frame)
    background.launch("host.bash('echo hello')")
    asked = time.monotonic()
    while not client.runner.approval_waiting(frame):
        assert time.monotonic() < asked + 60, background.list_jobs()
        time.sleep(0.02)

    with monkeypatch.context() as patch:
        _fails_once_stopped(client, patch, "one more job")
        _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])

    ended = time.monotonic()
    while client.runner.approval_waiting(frame):
        assert time.monotonic() < ended + 5, "nobody waits for the answer any more"
        time.sleep(0.02)
    status, body = client._call("GET", f"/frames/{frame}/approvals", None)
    assert status == 200
    assert [approval["state"] for approval in body["approvals"]] == ["cancelled"]


def test_a_background_cell_that_an_interrupted_cell_starts_ends_with_it(
    client, monkeypatch
):
    """It is the first one of its session, so there was none to stop until then. It ran
    on without a session, and could submit jobs that nobody would have been told of."""
    frame = client.session()
    client.store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="exec_background",
        pattern="*",
        decision="allow",
    )
    state = client.runner._state(frame, client.project_id)
    workspace = client.runner.workspace_for(frame)
    stop_background = client.runner._interrupt_background

    def stops_what_there_is(st):
        stopped = stop_background(st)
        (workspace / "there was none").touch()
        return stopped

    # If the Cell were faster than that, its background Cell would be refused.
    monkeypatch.setattr(client.runner, "_interrupt_background", stops_what_there_is)
    cell = client.runner.submit_repl(
        frame,
        client.project_id,
        "import os, time\n"
        "try:\n"
        "    open('began', 'w').close()\n"
        "    time.sleep(60)\n"
        "except KeyboardInterrupt:\n"
        "    while not os.path.exists('there was none'):\n"
        "        time.sleep(0.01)\n"
        "    host.exec_background('import time; time.sleep(60)')\n"
        "    print('started one')\n",
    )
    while not (workspace / "began").exists():
        assert not cell.done.wait(0.05), (cell.result, cell.error)

    assert _delete(client, f"/frames/{frame}")[0] == 200

    assert cell.done.wait(60)
    assert "started one" in cell.result["cell"]["stdout"], cell.result["cell"]
    background = state.dispatcher._bg_executor
    (started,) = background.list_jobs()
    # "failed" if it had to be killed: a worker ignores an interrupt that comes before
    # its Cell begins, and the deletion waits five seconds for it.
    ended = background.wait(started["exec_id"], 20)["status"]
    assert ended in ("interrupted", "failed")


def test_a_request_that_waited_for_the_stop_does_not_go_on_with_what_was_stopped(
    client, monkeypatch
):
    """It had looked the session up before the deletion began. A kernel that it
    started now would belong to nobody: no Stop and no idle release would reach it."""
    runner = client.runner
    frame = client.session()
    assert _takes_work(client, frame)
    held = runner._state(frame, client.project_id)
    answers = []

    def late():
        try:
            answers.append(
                runner._queue_execution(
                    held, owner="user_repl", owner_id="late", reason="a Cell"
                )
            )
        except GatewayError as error:
            answers.append(error)

    waits = threading.Thread(target=late, daemon=True)
    with monkeypatch.context() as patch:
        _fails_once_stopped(client, patch, "one more job")
        # Called in the middle of a stop.
        patch.setattr(runner, "cancel_review", lambda _root: waits.start())
        _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])
    waits.join(20)

    assert [getattr(answer, "code", answer) for answer in answers] == [409]
    assert runner.executions.snapshot(frame)["owner"] is None
    assert runner._state(frame, client.project_id) is not held
    assert _takes_work(client, frame)


def test_a_request_that_enters_the_queue_with_the_stop_is_cancelled_there(
    client, monkeypatch
):
    """It had asked for the stop just before that began. The stop waits until it is in
    the queue. Otherwise it would get there when that has been opened again."""
    runner = client.runner
    frame = client.session()
    assert _takes_work(client, frame)
    held = runner._state(frame, client.project_id)
    submit = runner.executions.submit
    enters, answered, cancelled = threading.Event(), threading.Event(), []

    def slowly(*args, **kwargs):
        enters.set()
        answered.wait(0.5)  # in vain, if the deletion waits for this
        return submit(*args, **kwargs)

    def late():
        ticket = runner._queue_execution(
            held, owner="user_repl", owner_id="late", reason="a Cell"
        )
        assert ticket.cancellation.wait(20)
        cancelled.append(ticket.cancellation.reason)
        with runner.executions.admitted(ticket, cancel_event=held.cancel):
            pass

    comes_in = threading.Thread(target=late, daemon=True)
    with monkeypatch.context() as patch:
        _fails_once_stopped(client, patch, "one more job")
        patch.setattr(runner.executions, "submit", slowly)
        comes_in.start()
        assert enters.wait(20)
        _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])
        answered.set()
    comes_in.join(30)

    assert cancelled == ["frame_deleted"]
    assert _takes_work(client, frame)


def test_a_request_that_was_about_to_start_a_kernel_starts_none(client, monkeypatch):
    """It had its turn in the queue when the stop came, and went on after it: with a
    kernel of a session that was gone, or that had got new ones since. The stop waits
    for it now, and it does not begin."""
    runner = client.runner
    frame = client.session()
    assert _takes_work(client, frame)
    held = runner._state(frame, client.project_id)
    barrier = held.execution_barrier
    has_its_turn, answered = threading.Event(), threading.Event()
    started, ended = [], []

    def slowly(**kwargs):
        has_its_turn.set()
        answered.wait(1)  # in vain, as the deletion waits for this
        return barrier(**kwargs)

    def start():
        try:
            runner.start_kernel(frame, client.project_id)
        except ExecutionCancelled as error:
            ended.append(str(error))

    waits = threading.Thread(target=start, daemon=True)
    monkeypatch.setattr(runner, "_ensure_kernel", started.append)
    with monkeypatch.context() as patch:
        _fails_once_stopped(client, patch, "one more job")
        patch.setattr(held, "execution_barrier", slowly)
        waits.start()
        assert has_its_turn.wait(20)
        _refused(_delete(client, f"/frames/{frame}"), 1, [(frame, frame, None, 1)])
        answered.set()
        waits.join(20)

    assert (started, ended) == ([], ["frame_deleted"])
    # The next one gets a kernel, on what the session has now.
    assert runner.start_kernel(frame, client.project_id)["ok"] is True
    assert started == [runner._state(frame, client.project_id)] != [held]


# --------------------------------------------------------------------------
# a team server
# --------------------------------------------------------------------------


def test_private_sessions_do_not_push_the_others_off_the_list(client):
    """The list is cut only when those are off it that may not be named."""
    for number in range(MAX_JOB_PLACES + 1):
        _job(client, client.session(), f"job-{number}")
    roots = client.store.project_session_ids(client.project_id)

    with pytest.raises(GatewayError) as refused:
        client.runner.deletions.refuse_while_jobs_run(
            roots, may_name=lambda root: root == roots[-1]
        )

    assert refused.value.details["live_jobs"] == len(roots)
    named = [place["frame_id"] for place in refused.value.details["places"]]
    assert named == [roots[-1]]


@pytest.mark.parametrize("when", ["before", "while the sessions are stopped"])
def test_a_member_is_told_of_jobs_in_a_private_session_but_not_whose(
    tmp_path, monkeypatch, when
):
    """Deleting a project takes the private sessions of others with it. Their jobs
    would be left as well, so they count. Which sessions these are stays a secret."""
    daemon = _TeamDaemon(tmp_path)
    try:
        people = {
            name: daemon.seed_user(name, f"fake-pw-{name}") for name in ("alice", "bob")
        }
        store = daemon.store
        project = store.create_project(name="Shared", description="", context="")
        project_id = project["project_id"]
        for user in people.values():
            store.governance.set_member(project_id, user["id"])
        frames = {}
        for name, user in people.items():
            frames[name] = store.new_frame(kind="turn", project_id=project_id)
            store.update_frame(frames[name], name=f"work of {name}")
            store.team.set_session_owner(
                frames[name], user["id"], project_id=project_id
            )
        store.team.set_session_visibility(
            frames["alice"], "private", user_id=people["alice"]["id"]
        )

        def submit():
            for name, frame in frames.items():
                _job(daemon, frame, f"job-{name}")

        if when == "before":
            submit()
        else:
            once, stop = iter([submit]), daemon.runner.drop_session
            monkeypatch.setattr(
                daemon.runner,
                "drop_session",
                lambda root, **kw: [go() for go in once] and None or stop(root, **kw),
            )
        cookie = _login(daemon, "bob", "fake-pw-bob")

        def delete(path):
            head = (
                f"DELETE /api/v1{path} HTTP/1.1\r\nHost: 127.0.0.1:{daemon.port}\r\n"
                f"Cookie: {cookie}\r\nConnection: close\r\n\r\n"
            )
            status, raw = _speak(daemon.port, head.encode("ascii"))
            return status, _body_json(raw)

        status, body = delete(f"/projects/{project_id}")
        assert (status, body["code"], body["live_jobs"]) == (
            409,
            "remote_jobs_running",
            2,
        )
        assert [place["frame_name"] for place in body["places"]] == ["work of bob"]
        assert frames["alice"] not in json.dumps(body)
        assert "alice" not in json.dumps(body)
        # Their own session is asked about as anybody's, and another's is not there.
        assert delete(f"/frames/{frames['bob']}")[1]["live_jobs"] == 1
        assert delete(f"/frames/{frames['alice']}")[0] == 404
        assert delete(f"/projects/{project_id}{LEAVE}")[0] == 200
    finally:
        daemon.close()
