"""Remote jobs of a session whose data directory is reached through a link.

One column ties a remote job to a session: the path of the session's workspace.
The agent writes it with every link resolved, and the page asks with the path as
it is configured. The two differ when `OPENAI4S_DATA_DIR` names a link, when the
home directory is one (common on a cluster), and for all of `/tmp` on macOS. The
page then

  * listed no job that a Cell had submitted, and counted none as running;
  * answered "no such job" to a refresh or a cancel of one that had ended;
  * left all of them out of "Needs attention", which shows a job whose state
    nobody knows.

What is on record here is written by the session's own agent, as in real use. A
test that writes a row with the path the page uses hides the fault.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from openai4s.compute import registry, states
from openai4s.compute.manager import ComputeError
from openai4s.server import compute_tasks
from openai4s.store import get_store
from tests import test_compute_cancel_ended_job as cancel_tests
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _collected,
    _ends_recorded,
    _refresh,
    _until,
)
from tests.test_compute_task_centre import _cancel, _Client, _page_ids, _tasks_path

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

lab = cancel_tests.lab

THREE_FILES = ["answer.txt", "stderr.log", "stdout.log"]


def _direct(root: Path) -> Path:
    return root / "data"


def _through_a_link(root: Path) -> Path:
    (root / "real").mkdir()
    (root / "data").symlink_to(root / "real")
    return root / "data"


def _in_a_linked_home(root: Path) -> Path:
    (root / "real").mkdir()
    (root / "home").symlink_to("real")
    return root / "home" / ".openai4s"


WAYS = {
    "direct": _direct,
    "through a link": _through_a_link,
    "in a linked home": _in_a_linked_home,
}


@pytest.fixture(params=[None, STAGE_11], ids=["default", "stage 11"])
def stage(request, monkeypatch):
    if request.param:
        monkeypatch.setenv(request.param, "1")


@pytest.fixture
def started(stage):
    """Starts the workbench on a data directory, and closes what it started."""
    running: list[_Client] = []

    def start(data_dir: Path) -> _Client:
        made = _Client(data_dir)
        running.append(made)
        if registry.get_host("lab", data_dir=data_dir) is None:
            registry.add_host("lab", data_dir=data_dir)
        return made

    yield start
    for made in running:
        made.runner.close()


@pytest.fixture(params=["direct", "through a link"])
def client(request, started, tmp_path):
    return started(WAYS[request.param](tmp_path))


def _agent(client, frame):
    """The session's own manager, as its Cells and its tools reach it."""
    state = client.runner._state(frame, client.project_id)
    client.runner._ensure_runtime(state)
    return state.dispatcher.compute


def _submit(client, frame, command="sleep 600", **spec) -> str:
    spec = {"provider": "ssh:lab", "command": command, **spec}
    return _agent(client, frame).submit(spec)["job_id"]


def _over(client, lab, frame) -> str:
    """A job that ended, was refreshed, and is on record as finished."""
    job_id = _submit(client, frame, "echo 42 > answer.txt")
    _until((lab.job_dir(job_id) / ".rc").exists, "the job to end")
    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"]) == (200, states.SUCCEEDED), task
    return job_id


def _listing(client, frame, **query) -> dict:
    status, body = client.get(_tasks_path(frame, **query))
    assert status == 200, body
    return body


def _walk(client, frame, **query) -> list[dict]:
    """Every page of the list, one job on each."""
    pages = [_listing(client, frame, limit=1, **query)]
    while pages[-1]["next_cursor"]:
        assert len(pages) < 20, "the list never ends"
        cursor = pages[-1]["next_cursor"]
        pages.append(_listing(client, frame, limit=1, cursor=cursor, **query))
    return pages


def _attention(client, frame) -> dict[str, dict]:
    status, body = client.get("/attention")
    assert status == 200, body
    return {
        item["source_id"]: item
        for item in body["items"]
        if (item["frame_id"], item["source_kind"]) == (frame, "compute")
    }


def _needs_attention(client, frame) -> list[str]:
    return sorted(_attention(client, frame))


# --------------------------------------------------------------------------
# what a person sees of the session's own jobs
# --------------------------------------------------------------------------


@pytest.mark.parametrize("client", WAYS, indirect=True)
def test_the_page_shows_what_a_cell_submitted(client, lab):
    """The report, with a real Cell: it submits two jobs, the page listed none."""
    client.store.set_permission_rule(
        scope="global", scope_id="", tool="compute_submit", decision="allow"
    )
    frame = client.session()
    state = client.runner._state(frame, client.project_id)
    code = (
        "box = host.compute.create('ssh:lab')\n"
        "ends = box.submit_job(command='echo 42 > answer.txt', intent='probe')\n"
        "runs = box.submit_job(command='sleep 600', intent='probe')\n"
        "print('JOBS', ends.job_id, runs.job_id)\n"
    )
    ran = client.runner._execute_and_log(state, code, "agent", lambda event: None)
    assert not ran["result"]["error"], ran
    ends, runs = ran["result"]["stdout"].split("JOBS ")[1].split()
    _until((lab.job_dir(ends) / ".rc").exists, "the job to end")

    body = _listing(client, frame)
    assert sorted(_page_ids(body)) == sorted([ends, runs])
    assert body["live_count"] == body["total_live_count"] == 2

    status, task = _refresh(client, frame, ends)
    assert (status, task["status"]) == (200, states.SUCCEEDED), task
    assert _collected(client, frame, ends) == THREE_FILES
    listed = {task["job_id"]: task for task in _listing(client, frame)["tasks"]}
    assert listed[ends]["status"] == states.SUCCEEDED
    assert listed[runs]["status"] == states.RUNNING


@pytest.mark.parametrize("state", ["all", "live"])
def test_the_pages_and_the_filter_cover_the_same_jobs(client, lab, state):
    frame = client.session()
    first = _submit(client, frame)
    over = _over(client, lab, frame)
    last = _submit(client, frame)

    pages = _walk(client, frame, state=state)

    expected = [last, over, first] if state == "all" else [last, first]
    assert [_page_ids(page) for page in pages] == [[job] for job in expected]
    assert {page["total_live_count"] for page in pages} == {2}


@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_a_finished_job_is_answered_from_its_record(client, lab, ask):
    """No manager holds a finished job, so the answer needs the row itself."""
    frame = client.session()
    job_id = _over(client, lab, frame)
    asked = len(lab.scripts)

    status, body = ask(client, frame, job_id)

    if ask is _cancel:
        assert (status, body["code"]) == (409, "already_terminal"), body
        body = body["task"]
    else:
        assert status == 200, body
    assert (body["job_id"], body["status"]) == (job_id, states.SUCCEEDED)
    assert len(lab.scripts) == asked, "the host has nothing to add"
    assert _ends_recorded(client, job_id) == [states.SUCCEEDED]


def test_a_job_that_is_not_over_needs_attention(client, lab):
    """The dashboard shows the one in an unknown state: the answer to its submit
    was lost, so it may be running and costing money."""
    frame = client.session()
    _over(client, lab, frame)
    runs = _submit(client, frame)

    def lose_the_answer(script, run):
        raise subprocess.TimeoutExpired("ssh", 60)

    lab.answer = lose_the_answer
    with pytest.raises(ComputeError):
        _submit(client, frame)
    lab.answer = lambda script, run: None
    rows = client.store.list_compute_jobs()
    [lost] = [row["job_id"] for row in rows if row["status"] == states.UNKNOWN]

    items = _attention(client, frame)
    assert {job: (item["state"], item["severity"]) for job, item in items.items()} == {
        runs: (states.RUNNING, "medium"),
        lost: (states.UNKNOWN, "high"),
    }
    assert _cancel(client, frame, runs)[0] == 200
    assert _needs_attention(client, frame) == [lost]


def test_the_jobs_are_there_after_a_restart(client, lab, started):
    frame = client.session()
    over = _over(client, lab, frame)
    runs = _submit(client, frame)
    client.runner.close()

    client = started(client.cfg.data_dir)
    body = _listing(client, frame)
    assert (_page_ids(body), body["total_live_count"]) == ([runs, over], 1)
    assert _needs_attention(client, frame) == [runs]
    assert _refresh(client, frame, over)[0] == 200
    assert _cancel(client, frame, over)[0] == 409
    status, task = _refresh(client, frame, runs)
    assert (status, task["status"]) == (200, states.RUNNING), task
    status, reply = _cancel(client, frame, runs)
    assert (status, reply["task"]["status"]) == (200, states.CANCELLED), reply


def test_a_branch_shows_the_jobs_of_its_own_workspace(client, lab, started):
    """A branch works in a directory of its own, `.branches/<hash>/<hash>`."""
    frame = client.session()
    on_main = _submit(client, frame)

    base = f"/frames/{frame}/branches"
    checkpoint = client.post(f"{base}/checkpoints", {"reason": "before"})[1]
    fork = {"from_checkpoint_id": checkpoint["checkpoint_id"], "name": "other"}
    branch = client.post(f"{base}/fork", fork)[1]["branch_id"]
    status, body = client.post(f"{base}/{branch}/activate")
    assert status == 200, body
    assert ".branches" in client.owner_key(frame)

    assert _page_ids(_listing(client, frame)) == []
    on_branch = _submit(client, frame)
    over = _over(client, lab, frame)

    # The session that switched holds the path as the switch wrote it. After a
    # restart it is the configured one again.
    client.runner.close()
    client = started(client.cfg.data_dir)
    assert _page_ids(_listing(client, frame)) == [over, on_branch]
    assert _needs_attention(client, frame) == [on_branch]
    assert _refresh(client, frame, over)[0] == 200
    assert _cancel(client, frame, over)[0] == 409
    assert _cancel(client, frame, on_main)[0] == 404


# --------------------------------------------------------------------------
# a data directory that has moved
# --------------------------------------------------------------------------


@pytest.mark.parametrize("started_at", ["the old place", "the new place"])
def test_a_job_from_before_the_data_directory_moved_is_still_there(
    started, lab, tmp_path, started_at
):
    """Moved to a larger disk, with a link left behind: one session then has
    jobs on record under two paths, and both lead to its workspace."""
    old, new = tmp_path / "data", tmp_path / "larger" / "data"
    client = started(old)
    frame = client.session()
    over = _over(client, lab, frame)
    runs = _submit(client, frame, idempotency_key="train-1")
    client.runner.close()

    new.parent.mkdir()
    old.rename(new)
    client = started(new)
    assert _page_ids(_listing(client, frame)) == [], "no path leads to them"
    client.runner.close()

    old.symlink_to(new)
    client = started(old if started_at == "the old place" else new)
    with pytest.raises(ComputeError) as refused:
        _submit(client, frame, idempotency_key="train-1")
    assert refused.value.error_kind == "duplicate_request"
    assert runs in str(refused.value)
    later = _submit(client, frame)

    body = _listing(client, frame)
    assert _page_ids(body) == [later, runs, over]
    assert body["total_live_count"] == 2
    assert [_page_ids(page) for page in _walk(client, frame)] == [
        [later],
        [runs],
        [over],
    ]
    assert _needs_attention(client, frame) == sorted([later, runs])

    assert _refresh(client, frame, over)[0] == 200
    assert _cancel(client, frame, over)[0] == 409
    # The agent finds its earlier job as well, and so can poll it.
    assert _agent(client, frame).result({"job_id": runs})["status"] == states.RUNNING
    status, reply = _cancel(client, frame, runs)
    assert (status, reply["task"]["status"]) == (200, states.CANCELLED), reply


# --------------------------------------------------------------------------
# and nobody else's
# --------------------------------------------------------------------------


def test_the_jobs_of_another_session_stay_out_of_reach(client, lab):
    mine, theirs = client.session(), client.session()
    over = _over(client, lab, theirs)
    runs = _submit(client, theirs)
    recorded = client.store.list_compute_jobs()

    body = _listing(client, mine)
    assert (body["tasks"], body["total_live_count"]) == ([], 0)
    assert _listing(client, mine, state="live")["tasks"] == []
    assert _needs_attention(client, mine) == []
    for row in recorded:
        # A cursor is bound to the job it names, so a forged one is refused too.
        forged = compute_tasks._encode_cursor(
            frame_id=mine,
            state=compute_tasks.STATE_ALL,
            created_at=row["created_at"],
            job_id=row["job_id"],
        )
        status, refused = client.get(_tasks_path(mine, cursor=forged))
        assert (status, refused["code"]) == (400, "invalid_cursor")
        for ask in (_refresh, _cancel):
            status, refused = ask(client, mine, row["job_id"])
            assert (status, refused["code"]) == (404, "not_found")

    assert client.store.list_compute_jobs() == recorded
    # They exist, and the session that they belong to does see them.
    assert _page_ids(_listing(client, theirs)) == [runs, over]
    assert _needs_attention(client, theirs) == [runs]


def test_a_workspace_that_leads_to_another_sessions_lists_none_of_its_jobs(client, lab):
    """Both paths then name one directory, and the jobs are still not shared."""
    mine, theirs = client.session(), client.session()
    runs = _submit(client, theirs)
    workspace = Path(client.owner_key(mine))
    shutil.rmtree(workspace)
    workspace.symlink_to(client.owner_key(theirs))
    assert workspace.samefile(client.owner_key(theirs))

    body = _listing(client, mine)
    assert (body["tasks"], body["total_live_count"]) == ([], 0)
    assert _needs_attention(client, mine) == []
    assert _page_ids(_listing(client, theirs)) == [runs]


# --------------------------------------------------------------------------
# the record itself
# --------------------------------------------------------------------------


@pytest.fixture
def ledger(tmp_path):
    """Rows for one workspace under several paths, and for others close to it.

    Returns the store, the paths of the one workspace, and each row's owner.
    """
    home = tmp_path / "real" / "agent-workspaces"
    for name in ("s_1", "sx1", "xs_1", "s_1x", "s%1"):
        (home / name).mkdir(parents=True)
    (home / ".branches" / "s_1" / "s_1").mkdir(parents=True)
    (tmp_path / "elsewhere" / "agent-workspaces" / "s_1").mkdir(parents=True)
    (tmp_path / "link").symlink_to("real")
    (tmp_path / "twice").symlink_to("link")
    (home / "alias").symlink_to("s_1")
    (home / "a-s_1").symlink_to("s_1")
    mine = [
        str(home / "s_1"),
        str(tmp_path / "link" / "agent-workspaces" / "s_1"),
        str(tmp_path / "twice" / "agent-workspaces" / "s_1"),
        os.path.relpath(home / "s_1"),
    ]
    others = [
        str(home / "sx1"),
        str(home / "xs_1"),
        str(home / "s_1x"),
        str(home / "s%1"),
        # The same name elsewhere, and the same directory by another name.
        str(home / ".branches" / "s_1" / "s_1"),
        str(tmp_path / "elsewhere" / "agent-workspaces" / "s_1"),
        str(tmp_path / "gone" / "agent-workspaces" / "s_1"),
        str(home / "alias"),
        str(home / "a-s_1"),
        "s_1",
        "/",
        "",
        None,
    ]
    store = get_store(tmp_path / "ledger.db")
    owners = {}
    for number, owner in enumerate([*mine, *others]):
        for status in (states.STAGING, states.CANCELLED):
            job_id = f"job-{number:02d}-{status}"
            store.create_compute_job(
                job_id=job_id,
                provider="fake",
                status=states.STAGING,
                idempotency_key=f"key-{number}-{status}",
                owner_key=owner,
            )
            store.update_compute_job(
                job_id, status=status, sandbox_id="sbx", created_at=1
            )
            owners[job_id] = owner
    yield store, mine, owners
    store.close()


def _rows_of(store, owners, owner) -> dict[str, set[str]]:
    """What each of the seven questions about one owner finds."""
    page, live_count, _more = store.compute_jobs_page_for_owner(
        owner, limit=200, state="all"
    )
    live_page, _count, _more = store.compute_jobs_page_for_owner(
        owner, limit=200, state="live"
    )
    live = {row["job_id"] for row in live_page}
    assert live_count == len(live)
    assert live == {
        row["job_id"] for row in store.live_compute_jobs(owner_key=owner, scoped=True)
    }
    by_key = set()
    for job_id in owners:
        key = store.get_compute_job(job_id)["idempotency_key"]
        found = store.compute_job_by_idempotency_key(key, owner)
        by_key |= {found["job_id"]} if found else set()
    return {
        "page": {row["job_id"] for row in page},
        "history": {row["job_id"] for row in store.compute_jobs_for_owner(owner)},
        "one row": {job for job in owners if store.compute_job_for_owner(owner, job)},
        "cursor": {
            job
            for job in owners
            if store.compute_job_created_at_for_owner(owner, job) is not None
        },
        "key": by_key,
        "sandbox": {
            row["job_id"] for row in store.compute_jobs_in_sandbox(owner, "fake", "sbx")
        },
    }


def test_every_question_about_an_owner_finds_the_same_rows(ledger):
    """All the paths of one workspace are one owner. A name that is only alike,
    the same name in another place, and the same place by another name are not."""
    store, mine, owners = ledger
    expected = {job for job, owner in owners.items() if owner in mine}
    assert len(expected) == 2 * len(mine)
    for path in mine:
        for question, found in _rows_of(store, owners, path).items():
            assert found == expected, (question, path)


def test_every_other_owner_keeps_its_own_rows(ledger):
    """`None` is what the command line without a workspace records."""
    store, mine, owners = ledger
    for other in dict.fromkeys(owners.values()):
        if other in mine:
            continue
        expected = {job for job, owner in owners.items() if owner == other}
        for question, found in _rows_of(store, owners, other).items():
            assert found == expected, (question, other)
