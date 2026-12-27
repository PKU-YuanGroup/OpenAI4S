"""Autosave runs independently of viewers and preserves archives before deletion."""

import shutil
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s import project_history
from openai4s.config import Config
from openai4s.server import project_history_autosave
from openai4s.server.gateway import GatewayError, SessionRunner, WSHub
from openai4s.server.project_history_autosave import ProjectHistoryAutosave


class MemoryStore:
    def __init__(self, attached=True):
        self.project = {
            "project_id": "project",
            "folder_path": "/source" if attached else None,
        }
        self.frames = {
            "one": {"frame_id": "one", "project_id": "project"},
            "two": {"frame_id": "two", "project_id": "project"},
        }
        self.settings = {}

    def list_projects(self):
        return [self.project]

    def get_project(self, _pid):
        return self.project

    def project_session_ids(self, _pid):
        return list(self.frames)

    def get_frame(self, root):
        return self.frames.get(root)

    def active_session_branch(self, root):
        return root

    def set_setting(self, key, value):
        self.settings[key] = value

    def get_setting(self, key):
        return self.settings.get(key)

    def delete_setting(self, key):
        self.settings.pop(key, None)


class RecordingService:
    def __init__(self):
        self.calls = []
        self.projects = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.block_once = False
        self.fail = False

    def sync_project(self, pid):
        self.projects.append(pid)
        return {"state": "saved"}

    def sync_session(self, root, *, workspace=None, branch_id=None):
        self.calls.append((root, workspace))
        self.started.set()
        if self.block_once:
            self.block_once = False
            assert self.release.wait(3)
        if self.fail:
            raise OSError("private path must not leak")
        return {"state": "saved"}

    def status(self, _pid, **_kwargs):
        return {"enabled": True, "state": "saved", "last_saved_at": 0}


def fake_autosave(*, debounce=0.0, attached=True):
    store, service = MemoryStore(attached), RecordingService()
    autosave = ProjectHistoryAutosave(
        service,
        store,
        workspace_for=lambda root: Path("/workspace") / root,
        debounce_seconds=debounce,
    )
    return autosave, service, store


@pytest.mark.stubbed_backend
def test_debounces_each_project_and_never_saves_text_tokens():
    autosave, service, _store = fake_autosave(debounce=5)
    try:
        for _ in range(100):
            autosave.observe("one", {"type": "text_chunk", "chunk": "token"})
        assert autosave._thread is None
        for _ in range(100):
            autosave.observe("one", {"type": "execution_state", "status": "completed"})
        assert autosave.flush_session("one")["state"] == "saved"
        assert service.projects == ["project"]
        assert service.calls == [("one", Path("/workspace/one"))]
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_in_turn_events_wait_for_the_execution_boundary():
    autosave, service, _store = fake_autosave()
    try:
        for event in (
            {"type": "frame_update", "status": "processing"},
            {"type": "execution_state", "status": "running"},
            {"type": "artifact_created"},
            {"type": "cell_result"},
            {"type": "step_update"},
        ):
            autosave.observe("one", event)
        assert autosave._thread is None and service.calls == []
        autosave.observe("one", {"type": "execution_state", "status": "completed"})
        assert autosave._wait(autosave._issued, 2)
        assert service.calls == [("one", Path("/workspace/one"))]
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_dirty_update_during_save_gets_a_later_generation_and_no_parallel_writer():
    autosave, service, _store = fake_autosave()
    service.block_once = True
    save, changed = service.sync_session, threading.Condition()
    session, running, beside, saved, answers = ["first"], [], [], [], []

    def record(root, **kwargs):
        with changed:
            beside.extend(running)
            running.append(root)
            changed.notify_all()
        # A save reads the session as it is when it starts.
        content = session[-1]
        try:
            return save(root, **kwargs)
        finally:
            saved.append(content)
            running.remove(root)

    service.sync_session = record
    asking = threading.Thread(
        target=lambda: answers.append(autosave.flush_session("one")["state"])
    )
    try:
        autosave.schedule_session("one")
        assert service.started.wait(2)
        session.append("second")
        autosave.schedule_session("one")
        # A project that is waited for needs no turn: only the save that runs keeps
        # the next one from starting.
        asking.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        handed_over(autosave)
        with changed:
            assert not changed.wait_for(lambda: beside, 0.1)
        service.release.set()
        asking.join(10)
        assert answers == ["saved"]
        assert saved == ["first", "second"]
        assert not beside
    finally:
        service.release.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_unexpected_failure_is_visible_and_can_be_retried_or_cleared():
    autosave, service, store = fake_autosave()
    try:
        service.fail = True
        assert autosave.flush_session("one")["state"] == "error"
        status = autosave.status("project")
        assert status["state"] == "error"
        assert "private path" not in status["error"]
        assert store.settings
        service.fail = False
        autosave.clear_error("project")
        assert autosave.status("project")["state"] == "saved"
        assert autosave.flush_session("one")["state"] == "saved"
    finally:
        service.fail = False
        autosave.close()


@pytest.mark.stubbed_backend
def test_failed_session_stays_failed_after_other_session_settings_and_restart():
    autosave, service, store = fake_autosave()
    try:
        service.fail = True
        assert autosave.flush_session("one")["state"] == "error"
        service.fail = False
        assert autosave.flush_session("two")["state"] == "saved"
        assert autosave.flush_project_settings("project")["state"] == "saved"
        # A newer disk timestamp belongs to the successful component only.
        service.status = lambda pid, **_kwargs: {
            "enabled": True,
            "state": "saved",
            "last_saved_at": 10**20,
        }
        assert autosave.status("project")["state"] == "error"
        # A freshly composed writer must preserve unresolved failures even
        # when the old writer no longer has their in-memory state.
        reopened = ProjectHistoryAutosave(
            service, store, workspace_for=lambda root: Path("/workspace") / root
        )
        assert reopened.status("project")["state"] == "error"
        assert reopened.flush_session("two")["state"] == "saved"
        assert reopened.status("project")["state"] == "error"
        assert reopened.flush_session("one")["state"] == "saved"
        assert reopened.status("project")["state"] == "saved"
        reopened.close()
    finally:
        service.fail = False
        autosave.close()


@pytest.mark.stubbed_backend
def test_sibling_failure_does_not_become_another_sessions_result():
    autosave, service, _store = fake_autosave(debounce=0.2)
    original = service.sync_session

    def fail_two(root, *, workspace=None, branch_id=None):
        if root == "two":
            return {"state": "error", "error": "session two failed"}
        return original(root, workspace=workspace, branch_id=branch_id)

    service.sync_session = fail_two
    try:
        # Both roots land in one debounced batch, as when a turn in `two`
        # ends just before `one` is deleted.
        autosave.schedule_session("two")
        assert autosave.flush_session("one")["state"] == "saved"
        assert autosave._wait(autosave._issued, 10)
        assert autosave.status("project")["state"] == "error"
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_settings_flush_is_not_refused_by_a_sibling_sessions_failure():
    autosave, service, _store = fake_autosave(debounce=0.2)
    service.sync_session = lambda root, *, workspace=None, branch_id=None: {
        "state": "error",
        "error": "session two failed",
    }
    try:
        # A running session's event lands in the same batch as the
        # pre-deletion settings flush; only the settings outcome counts.
        autosave.schedule_session("two")
        assert autosave.flush_project_settings("project")["state"] == "saved"
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_tracking_a_binding_without_scheduling_saves_only_what_is_asked():
    autosave, service, _store = fake_autosave()
    try:
        autosave.project_changed("project", "/source", schedule=False)
        assert autosave._thread is None
        assert autosave.flush_session("one")["state"] == "saved"
        assert [root for root, _workspace in service.calls] == ["one"]
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_startup_and_shutdown_sweep_all_sessions_with_actual_workspace():
    autosave, service, _store = fake_autosave()
    autosave.schedule_all()
    assert autosave.flush_project("project")["state"] == "saved"
    assert {root for root, _workspace in service.calls} == {"one", "two"}
    service.calls.clear()
    # The daemon has stopped the sessions by now, and says where they were.
    autosave.close(workspaces={"one": (Path("/live"), "one")})
    assert set(service.calls) == {
        ("one", Path("/live")),
        ("two", Path("/workspace/two")),
    }


@pytest.mark.stubbed_backend
def test_without_attached_folder_no_writer_thread_starts():
    autosave, service, _store = fake_autosave(attached=False)
    autosave.schedule_all()
    autosave.schedule_session("one")
    autosave.close()
    assert autosave._thread is None
    assert service.calls == []


@pytest.mark.stubbed_backend
def test_archive_placement_pins_branch_of_live_workspace_during_activation():
    runner = object.__new__(SessionRunner)
    old = SimpleNamespace(workspace=Path("/live/old"), branch_id="old")
    runner._existing_state = lambda root: old
    runner.store = MemoryStore()
    runner.store.active_session_branch = lambda root: "new"
    # The DB pointer may already name the candidate while the old runtime is
    # still installed. The archive service must see old and reject the drift.
    assert runner._project_history_placement("one") == (Path("/live/old"), "old")


def runner_with_project(tmp_path):
    cfg = Config(data_dir=tmp_path / "state")
    hub = WSHub()
    runner = SessionRunner(cfg, hub, start_idle_sweeper=False)
    folder = tmp_path / "research"
    folder.mkdir()
    pid = runner.store.create_project(name="Research", folder_path=str(folder))[
        "project_id"
    ]
    root = runner.create_session(pid)
    assert runner.project_history_autosave.flush_session(root)["state"] in {
        "saved",
        "unchanged",
    }
    return runner, hub, folder, pid, root


def wait_for_message(runner, pid, root, content):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        saved = runner.project_history.read_session(pid, root)
        if any(row.get("content") == content for row in saved.get("messages", [])):
            return saved
        time.sleep(0.01)
    raise AssertionError("durable mutation was not automatically archived")


def test_server_event_saves_without_browser_and_execution_exit_saves_without_event(
    tmp_path,
):
    runner, hub, _folder, pid, root = runner_with_project(tmp_path)
    try:
        runner.store.add_message(
            root_frame_id=root, role="user", content="no browser connected"
        )
        hub.broadcast(
            root, {"type": "frame_update", "frame_id": root, "status": "done"}
        )
        wait_for_message(runner, pid, root, "no browser connected")
        state = runner._state(root, pid)
        with runner._session_execution(
            state, owner="user", owner_id="test-edit", reason="edit"
        ):
            runner.store.add_message(
                root_frame_id=root,
                role="assistant",
                content="durable execution completed",
            )
        wait_for_message(runner, pid, root, "durable execution completed")
    finally:
        runner.close()


def test_delete_session_archives_last_bytes_before_private_workspace_cleanup(tmp_path):
    runner, _hub, folder, pid, root = runner_with_project(tmp_path)
    workspace = runner.active_workspace_for(root)
    (workspace / "result.txt").write_text("final output")
    runner.store.add_message(root_frame_id=root, role="assistant", content="last reply")
    try:
        runner.delete_session(root)
        assert runner.store.get_frame(root) is None
        assert not workspace.exists()
        archived = runner.project_history.read_session(pid, root)
        assert any(row["content"] == "last reply" for row in archived["messages"])
        assert (folder / ".openai4s" / "sessions" / root / "index.json").is_file()
    finally:
        runner.close()


def test_a_session_is_deleted_as_another_branch_of_it_is_opened(tmp_path, monkeypatch):
    """The deletion waits until that branch is open, and saves the session as it is."""
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    domain = runner.session_domain
    point = domain.create_checkpoint(root)["checkpoint_id"]
    branch = domain.fork_branch(root, from_checkpoint_id=point)["branch_id"]
    opening, deleting = threading.Event(), threading.Event()
    publish, drop = domain.publish_activation, runner.drop_session

    def publish_while_deleting(*args, **kwargs):
        opening.set()
        assert deleting.wait(60)
        return publish(*args, **kwargs)

    def drop_session(*args, **kwargs):
        deleting.set()
        return drop(*args, **kwargs)

    monkeypatch.setattr(domain, "publish_activation", publish_while_deleting)
    monkeypatch.setattr(runner, "drop_session", drop_session)
    switching = threading.Thread(
        target=runner.activate_session_branch, args=(root, pid, branch)
    )
    switching.start()
    try:
        assert opening.wait(60)
        runner.delete_session(root)
        assert runner.store.get_frame(root) is None
        archived = runner.project_history.read_session(pid, root)
        assert archived["branch_id"] == branch
    finally:
        deleting.set()
        switching.join(60)
        runner.close()


def test_failed_delete_retains_all_project_sessions_and_workspace(tmp_path):
    runner, _hub, folder, pid, root = runner_with_project(tmp_path)
    other = runner.create_session(pid)
    workspace = runner.active_workspace_for(root)
    (workspace / "result.txt").write_text("keep")
    moved = tmp_path / "disconnected"
    folder.rename(moved)
    try:
        with pytest.raises(GatewayError, match="retained"):
            runner.delete_project(pid)
        assert runner.store.get_frame(root) is not None
        assert runner.store.get_frame(other) is not None
        assert (workspace / "result.txt").read_text() == "keep"
        assert not folder.exists()
    finally:
        moved.rename(folder)
        runner.close()


def test_shutdown_saves_existing_conversation_and_restart_catches_unsaved_rows(
    tmp_path,
):
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    runner.store.add_message(
        root_frame_id=root, role="user", content="saved at shutdown"
    )
    runner.close()
    assert any(
        row["content"] == "saved at shutdown"
        for row in runner.project_history.read_session(pid, root)["messages"]
    )
    runner.store.add_message(
        root_frame_id=root, role="user", content="recovered after restart"
    )
    reopened = SessionRunner(runner.cfg, WSHub())
    try:
        wait_for_message(reopened, pid, root, "recovered after restart")
    finally:
        reopened.close()


def test_unsaveable_folder_refuses_delete_before_dropping_the_runtime(
    tmp_path, monkeypatch
):
    runner, _hub, folder, _pid, root = runner_with_project(tmp_path)
    dropped = []
    original = runner.drop_session
    monkeypatch.setattr(
        runner,
        "drop_session",
        lambda root_frame_id, **kwargs: dropped.append(root_frame_id)
        or original(root_frame_id, **kwargs),
    )
    moved = tmp_path / "disconnected"
    folder.rename(moved)
    try:
        with pytest.raises(GatewayError, match="runtime were retained"):
            runner.delete_session(root)
        assert dropped == []
        assert runner.store.get_frame(root) is not None
    finally:
        moved.rename(folder)
        runner.close()


def test_archive_limit_refusal_names_the_way_out(tmp_path, monkeypatch):
    from openai4s import project_history

    runner, _hub, _folder, _pid, root = runner_with_project(tmp_path)
    runner.store.add_message(root_frame_id=root, role="user", content="not archived")
    monkeypatch.setattr(project_history, "MAX_SCAN_ENTRIES", 1)
    try:
        with pytest.raises(GatewayError, match="unlink the project folder"):
            runner.delete_session(root)
        assert runner.store.get_frame(root) is not None
    finally:
        runner.close()


def test_full_archive_still_deletes_a_session_it_already_holds(tmp_path, monkeypatch):
    from openai4s import project_history

    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    monkeypatch.setattr(project_history, "MAX_SCAN_ENTRIES", 1)
    try:
        # The final save has nothing to add, so the limit cannot refuse it.
        runner.delete_session(root)
        assert runner.store.get_frame(root) is None
        assert runner.project_history.read_session(pid, root)["state"] == "ready"
    finally:
        runner.close()


def test_an_execution_saves_its_cells_once_and_an_unchanged_session_never(tmp_path):
    runner, hub, _folder, pid, root = runner_with_project(tmp_path)
    autosave = runner.project_history_autosave
    try:
        state = runner._state(root, pid)
        with runner._session_execution(
            state, owner="user", owner_id="test-cells", reason="cells"
        ):
            for index in range(3):
                runner._record_cell_with_cursor_checkpoint(
                    frame_id=root,
                    root_frame_id=root,
                    project_id=pid,
                    code=f"value = {index}",
                    result={"id": f"in-turn-{index}", "stdout": "", "stderr": ""},
                )
                hub.broadcast(root, {"type": "artifact_created", "frame_id": root})
            assert not autosave._pending
        issued = autosave._issued
        assert issued and autosave._wait(issued, 5)
        snapshot = runner.project_history.read_session(pid, root)
        assert len(snapshot["cells"]) == 3
        assert len(snapshot["revisions"]) == 2
        hub.broadcast(
            root, {"type": "frame_update", "frame_id": root, "status": "done"}
        )
        assert autosave.flush_session(root)["state"] == "unchanged"
        assert len(runner.project_history.read_session(pid, root)["revisions"]) == 2
    finally:
        runner.close()


def test_http_artifact_upload_is_archived_without_a_turn(tmp_path):
    runner, hub, _folder, pid, root = runner_with_project(tmp_path)
    autosave = runner.project_history_autosave
    try:
        issued = autosave._issued
        runner.upload_artifact(
            {"frame_id": root, "filename": "notes.txt", "content_text": "uploaded"},
            broadcast=hub.broadcast,
        )
        assert autosave._issued > issued and autosave._wait(autosave._issued, 5)
        files = runner.project_history.read_session(pid, root)["files"]
        assert [row["name"] for row in files if row["kind"] == "artifact"] == [
            "notes.txt"
        ]
    finally:
        runner.close()


@pytest.mark.stubbed_backend
def test_transient_session_change_is_reported_but_not_remembered():
    autosave, service, _store = fake_autosave()
    service.sync_session = lambda root, **_kwargs: {
        "state": "error",
        "error": "session branch or project folder changed; save again",
        "code": "project_history_session_changed",
    }
    try:
        assert autosave.flush_session("one")["state"] == "error"
        assert autosave.status("project")["state"] == "saved"
    finally:
        autosave.close()


def test_new_session_and_deletion_do_not_resnapshot_the_whole_project(tmp_path):
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    saved = []
    original = runner.project_history.sync_session

    def record(session, **kwargs):
        saved.append(session)
        return original(session, **kwargs)

    runner.project_history.sync_session = record
    try:
        other = runner.create_session(pid)
        flushed = runner.project_history_autosave.flush_session(other)
        assert flushed["state"] in {"saved", "unchanged"}, flushed
        assert saved == [other]
        saved.clear()
        runner.delete_session(other)
        assert set(saved) == {other}
        assert runner.store.get_frame(root) is not None
    finally:
        runner.close()


def test_frameless_project_upload_resnapshots_no_session(tmp_path):
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    runner.create_session(pid)
    autosave = runner.project_history_autosave
    assert autosave._wait(autosave._issued, 5)
    saved = []
    original = runner.project_history.sync_session

    def record(session, **kwargs):
        saved.append(session)
        return original(session, **kwargs)

    runner.project_history.sync_session = record
    try:
        issued = autosave._issued
        uploaded = runner.upload_artifact(
            {"project_id": pid, "filename": "shared.txt", "content_text": "shared"}
        )
        artifact = runner.store.get_artifact(
            uploaded.get("artifact_id") or uploaded["id"]
        )
        assert artifact["root_frame_id"] is None
        # No session archives a frameless Artifact, so nothing is queued.
        assert autosave._issued == issued
        assert saved == []
    finally:
        runner.close()


def test_deleted_sessions_and_projects_leave_no_autosave_state(tmp_path):
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    autosave = runner.project_history_autosave
    key = autosave._STATUS_PREFIX + pid
    try:
        other = runner.create_session(pid)
        assert autosave.flush_session(other)["state"] in {"saved", "unchanged"}
        assert other in autosave._results
        runner.delete_session(other)
        assert other not in autosave._results
        assert runner.store.get_setting(key) is not None
        runner.delete_project(pid)
        assert runner.store.get_setting(key) is None
        assert root not in autosave._results
        assert pid not in autosave._project_results
        assert pid not in autosave._errors
        assert pid not in runner.project_history._states
    finally:
        runner.close()


# --- a project folder that does not answer --------------------------------


@pytest.fixture
def saving_ends():
    """Call it to wait until every thread this test started to save has ended."""

    before = set(threading.enumerate())

    def wait():
        for thread in threading.enumerate():
            if thread.name.startswith("openai4s-project-history"):
                if thread not in before:
                    thread.join(10)
                    assert not thread.is_alive()

    return wait


class LinkedProjects(MemoryStore):
    """Projects such as ``a``, linked to ``/a``, with the sessions ``a-1``, ``a-2``."""

    def __init__(self, *names):
        super().__init__()
        self.projects = {
            name: {"project_id": name, "folder_path": "/" + name} for name in names
        }
        self.frames = {
            f"{name}-{number}": {"project_id": name}
            for name in names
            for number in (1, 2)
        }

    def list_projects(self):
        return list(self.projects.values())

    def get_project(self, pid):
        return self.projects.get(pid)

    def project_session_ids(self, pid):
        return [root for root, row in self.frames.items() if row["project_id"] == pid]

    def link(self, pid, folder):
        self.projects[pid] = {"project_id": pid, "folder_path": folder}

    def delete(self, pid):
        for root in self.project_session_ids(pid):
            del self.frames[root]
        del self.projects[pid]


class FolderService(RecordingService):
    """Saves to the folder a project is linked to. ``/a`` answers when it is told.

    ``part`` is what it is asked for when it stops answering: the settings of the
    project, ``a``, or one of its sessions.
    """

    def __init__(self, store, part="a"):
        super().__init__()
        self.store, self.part = store, part
        self.reached, self.answer = threading.Event(), threading.Event()
        self.saves, self.changed = [], threading.Condition()
        self.running, self.beside, self.linger = [], set(), 0.0
        self.placements = {}

    def _save(self, pid, part):
        folder = self.store.get_project(pid)["folder_path"]
        with self.changed:
            self.beside.update((other, folder) for other in self.running)
            self.running.append(folder)
            self.changed.notify_all()
            self.changed.wait_for(lambda: self.beside, self.linger)
        try:
            if folder == "/a" and part == self.part and not self.answer.is_set():
                self.reached.set()
                assert self.answer.wait(60)
            if self.fail:
                raise OSError("private path must not leak")
            return {"state": "saved"}
        finally:
            with self.changed:
                self.running.remove(folder)
                self.saves.append((folder, part))
                self.changed.notify_all()

    def sync_project(self, pid):
        return self._save(pid, pid)

    def sync_session(self, root, *, workspace=None, branch_id=None):
        self.placements[root] = workspace, branch_id
        return self._save(self.store.get_frame(root)["project_id"], root)

    def saved(self, *saves):
        """Wait until all of these were saved."""
        with self.changed:
            return self.changed.wait_for(lambda: set(saves) <= set(self.saves), 10)


def linked_autosave(*names, part="a"):
    store = LinkedProjects(*names)
    service = FolderService(store, part)
    autosave = ProjectHistoryAutosave(
        service,
        store,
        workspace_for=lambda root: Path("/workspace") / root,
        debounce_seconds=0.0,
    )
    return autosave, service, store


def handed_over(autosave):
    """Wait until all that was asked for is with the threads that save it."""
    with autosave._condition:
        assert autosave._condition.wait_for(
            lambda: autosave._sorted == autosave._issued, 10
        )


class Clock:
    """The time as the autosave sees it. It passes when a test says so."""

    def __init__(self, monkeypatch, autosave):
        self.now, self.condition = 0.0, autosave._condition
        self.use = partial(monkeypatch.setattr, project_history_autosave, "time")
        self.use(SimpleNamespace(monotonic=lambda: self.now, time=time.time))

    def advance(self, seconds):
        with self.condition:
            self.now += seconds
            self.condition.notify_all()

    def run(self):
        self.use(time)
        self.advance(0)


@pytest.mark.stubbed_backend
def test_a_save_that_does_not_end_loses_its_turn(monkeypatch):
    autosave, service, _store = linked_autosave("a", "b", "c")
    clock = Clock(monkeypatch, autosave)
    try:
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        # What the daemon does as it starts.
        autosave.schedule_all()
        clock.advance(60)
        assert service.saved(("/b", "b-1"), ("/b", "b-2"), ("/c", "c-1"), ("/c", "c-2"))
        assert not any(folder == "/a" for folder, _part in service.saves)
    finally:
        clock.run()
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_what_a_request_waits_for_does_not_queue():
    autosave, service, _store = linked_autosave("a", "b")
    autosave._patience = 1000.0  # The save of `a` keeps its turn in this test.
    take_turn, queued = autosave._take_turn, threading.Event()

    def queue(lane):
        with autosave._condition:
            if lane.project_id == "b":
                queued.set()
            take_turn(lane)

    autosave._take_turn = queue
    try:
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        autosave.schedule_session("b-2")
        assert queued.wait(10)
        assert autosave.flush_session("b-1", timeout=5)["state"] == "saved"
        assert autosave.flush_project_settings("b", timeout=5)["state"] == "saved"
        assert autosave.flush_project("b", timeout=5)["state"] == "saved"
        assert autosave.flush_session("a-1", timeout=0)["state"] == "error"
        assert autosave.status("a")["state"] == "error"
        assert autosave.status("b")["state"] == "saved"
        # Nobody waits any more, so the next one queues again.
        assert autosave._awaited == []
    finally:
        service.answer.set()
        autosave.close()


class Held(threading.Event):
    """The save of one session, which begins when this is set."""

    def __init__(self, service, root):
        super().__init__()
        self.reached, save = threading.Event(), service.sync_session

        def save_when_told(name, **kwargs):
            if name == root:
                self.reached.set()
                assert self.wait(60)
            return save(name, **kwargs)

        service.sync_session = save_when_told


def waits_again(autosave):
    """Wake the one who waits, and return when it has looked and waits again."""
    looked, unsaved = threading.Event(), autosave._unsaved
    autosave._unsaved = lambda *args: looked.set() or unsaved(*args)
    with autosave._condition:
        autosave._condition.notify_all()
    assert looked.wait(10)
    with autosave._condition:
        autosave._unsaved = unsaved


@pytest.mark.stubbed_backend
def test_a_deletion_waits_for_its_own_session_only():
    autosave, service, store = linked_autosave("a", "b")
    store.frames["a-0"] = {"project_id": "a"}
    sibling, own = Held(service, "a-0"), Held(service, "a-1")
    deleting = deletion(autosave, 1000)
    try:
        # What the daemon does as it starts, in a project with many sessions.
        autosave.schedule_all()
        assert service.reached.wait(10)
        deleting.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        handed_over(autosave)
        # Another project does not save it, or both would wait for the folder.
        assert autosave.flush_session("b-1")["state"] == "saved"
        assert not own.reached.is_set()
        service.answer.set()
        assert own.reached.wait(10)
        waits_again(autosave)
        own.set()
        deleting.join(10)
        assert not deleting.is_alive()
        assert ("/a", "a-0") not in service.saves
        # The others are saved all the same, and this one not once more: nobody
        # says any longer where its files are.
        sibling.set()
        assert autosave._wait(autosave._issued, 10)
        assert {("/a", "a-0"), ("/a", "a-2")} <= set(service.saves)
        assert service.saves.count(("/a", "a-1")) == 1
        assert service.placements["a-1"] == (Path("/then"), "a-1")
    finally:
        for event in (service.answer, own, sibling):
            event.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_a_deletion_that_is_sorted_late_still_says_where_the_files_are():
    autosave, service, _store = linked_autosave("a")
    hand_over, sort = autosave._hand_over, threading.Event()
    sibling, deleting = Held(service, "a-2"), deletion(autosave, 1000)
    try:
        autosave.schedule_all()
        assert service.reached.wait(10)
        autosave._hand_over = lambda *args: sort.wait(60) and hand_over(*args)
        deleting.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        service.answer.set()
        assert service.saved(("/a", "a-1"))
        # That save does not do for the deletion. If it went on all the same, the
        # next one would come when nobody says any longer where the files are.
        sort.set()
        handed_over(autosave)
        deleting.join(0.1)
        assert deleting.is_alive()
        sibling.set()
        deleting.join(10)
        assert not deleting.is_alive()
        assert autosave._wait(autosave._issued, 10)
        assert service.saves.count(("/a", "a-1")) == 2
        assert service.placements["a-1"] == (Path("/then"), "a-1")
    finally:
        for event in (service.answer, sort, sibling):
            event.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_shutdown_saves_the_rest_and_reports_only_what_did_not_answer(monkeypatch):
    autosave, service, store = linked_autosave("a", "b")
    clock = Clock(monkeypatch, autosave)
    closing = threading.Thread(target=autosave.close)
    try:
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        closing.start()
        # They do not take turns any more: no time passes for them.
        assert service.saved(("/b", "b-1"), ("/b", "b-2"))
        # What a window deletes meanwhile is still saved.
        assert autosave.flush_session("b-1")["state"] == "saved"
        # Nothing but the folder of `a` is waited for now, and not for ever.
        with autosave._condition:
            assert autosave._condition.wait_for(
                lambda: [lane.project_id for lane in autosave._unsaved(2)] == ["a"], 10
            )
        clock.advance(60)
        closing.join(10)
        assert not closing.is_alive()
        assert set(store.settings) == {
            autosave._STATUS_PREFIX + "a",
            autosave._STATUS_PREFIX + "b",
        }
        assert "did not finish" in autosave.status("a")["error"]
        assert autosave.status("b")["state"] == "saved"
    finally:
        clock.run()
        service.answer.set()
        closing.join(20)


@pytest.mark.stubbed_backend
def test_a_shutdown_without_any_time_reports_every_project():
    autosave, service, _store = linked_autosave("a")
    try:
        autosave.close(timeout=0)
        assert "did not finish" in autosave.status("a")["error"]
    finally:
        service.answer.set()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("part", ["a", "a-1"])
def test_a_save_that_ends_after_its_project_was_deleted_leaves_no_trace(
    part, fails, saving_ends
):
    autosave, service, store = linked_autosave("a", "b", part=part)
    asked = []
    autosave._workspace_for = lambda root: asked.append(root) or Path("/workspace")
    try:
        autosave.project_changed("a", "/a")
        assert service.reached.wait(10)
        asked_before = list(asked)
        store.delete("a")
        autosave.forget_project("a", ("a-1", "a-2"))
        # What a request does after it saved everything can come now, too.
        autosave.clear_error("a")
        service.fail = fails
    finally:
        service.answer.set()
        autosave.close(timeout=0)
        saving_ends()
    assert store.get_setting(autosave._STATUS_PREFIX + "a") is None
    for table in (
        autosave._errors,
        autosave._results,
        autosave._project_results,
        autosave._settings_results,
    ):
        assert not {"a", "a-1", "a-2"} & set(table)
    # It ends there: a session's workspace is made by asking where it is.
    assert [save for folder, save in service.saves if folder == "/a"][-1] == part
    assert [root for root in asked if root.startswith("a")] == asked_before


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("folder", [None, "/new"])
def test_leaving_a_folder_ends_the_wait_for_it(folder):
    autosave, service, store = linked_autosave("a", "b", part="a-1")
    results = []
    waiting = threading.Thread(
        target=lambda: results.append(autosave.flush_session("a-1", timeout=1000))
    )
    try:
        service.answer.set()
        assert autosave.flush_session("a-1")["state"] == "saved"
        service.answer.clear()
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        with autosave._condition:
            asked = autosave._issued
            waiting.start()
            assert autosave._condition.wait_for(lambda: autosave._issued > asked, 10)
        handed_over(autosave)
        store.link("a", folder)
        autosave.project_changed("a", folder, schedule=False)
        waiting.join(10)
        [result] = results
        if folder:
            # That it was saved to the old one before is no answer.
            assert result["code"] == "project_history_session_changed"
            assert autosave.flush_session("a-1")["state"] == "saved"
            assert service.saves[-1] == ("/new", "a-1")
        else:
            assert result == {"state": "skipped"}
        assert autosave.status("a")["state"] == "saved"
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_what_has_no_folder_is_neither_saved_nor_waited_for():
    autosave, service, store = linked_autosave("b", "plain")
    store.link("plain", None)
    try:
        # There is no time at all, not even to sort what is asked for.
        assert autosave.flush_session("plain-1", timeout=0) == {"state": "skipped"}
        for flush in (autosave.flush_project_settings, autosave.flush_project):
            assert flush("plain", timeout=0) == {"state": "skipped"}
        autosave.schedule_session("plain-1")
        assert autosave._wait(autosave._issued, 10)
        assert not service.saves
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_what_timed_out_is_saved_when_the_folder_answers():
    autosave, service, _store = linked_autosave("a")
    try:
        autosave.schedule_session("a-2")
        assert service.reached.wait(10)
        assert autosave.flush_project("a", timeout=0)["state"] == "error"
        assert "timed out" in autosave.status("a")["error"]
        handed_over(autosave)
        # An event that comes late does not take back that all of it was asked for.
        autosave.schedule_session("a-2")
        handed_over(autosave)
        service.answer.set()
        assert autosave._wait(autosave._issued, 10)
        assert ("/a", "a-1") in service.saves
        assert autosave.status("a")["state"] == "saved"
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_what_timed_out_is_forgotten_when_the_last_session_is_saved():
    autosave, service, _store = linked_autosave("a")
    save, runs = service.sync_session, ["a-1"]

    def save_or_move_on(root, **kwargs):
        result = save(root, **kwargs)
        if root not in runs:
            return result
        return {"state": "error", "code": project_history.CHANGED_CODE}

    service.sync_session = save_or_move_on
    try:
        assert autosave.flush_project("a", timeout=0)["state"] == "error"
        service.answer.set()
        assert autosave._wait(autosave._issued, 10)
        # Its Cell still runs, and what it changes is saved when that ends.
        assert "timed out" in autosave.status("a")["error"]
        runs.clear()
        autosave.schedule_session("a-1")
        assert autosave._wait(autosave._issued, 10)
        assert autosave.status("a")["state"] == "saved"
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_a_session_that_is_gone_is_no_failure_of_its_project():
    """It can be deleted unsaved while the folder is unlinked for a moment."""
    autosave, service, store = linked_autosave("a", part="a-2")
    save = service.sync_session

    def fail(root, **kwargs):
        if root == "a-1":
            return {"state": "error", "error": "disk full"}
        return save(root, **kwargs)

    service.sync_session = fail
    try:
        autosave.schedule_all()
        assert service.reached.wait(10)
        assert autosave.status("a")["error"] == "disk full"
        del store.frames["a-1"]
        autosave.forget_session("a-1")
        service.answer.set()
        assert autosave._wait(autosave._issued, 10)
        assert autosave.status("a")["state"] == "saved"
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("ask", ["flush_session", "flush_project_settings"])
def test_a_save_that_ends_as_the_wait_for_it_does_is_not_reported(ask):
    autosave, service, _store = linked_autosave("a")
    remember = autosave._remember

    def remember_late(pid, result, **kwargs):
        timed_out = "timed out" in result.get("error", "")
        if timed_out and not autosave._condition._is_owned():
            # The save can end between the wait and the note of it.
            service.answer.set()
            assert autosave._wait(autosave._issued, 10)
        remember(pid, result, **kwargs)

    autosave._remember = remember_late
    try:
        name = "a-1" if ask == "flush_session" else "a"
        assert getattr(autosave, ask)(name, timeout=0)["state"] == "error"
        service.answer.set()
        assert autosave._wait(autosave._issued, 10)
        assert autosave.status("a")["state"] == "saved"
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("slow", ["_save", "_hand_over"])
def test_time_that_runs_out_once_all_is_saved_is_no_failure(monkeypatch, slow):
    """The thread that saves it, or the one that sorts, may not have said so yet."""
    autosave, service, _store = linked_autosave("a")
    clock = Clock(monkeypatch, autosave)
    results, work = [], getattr(autosave, slow)
    asking = threading.Thread(
        target=lambda: results.append(autosave.flush_project("a"))
    )

    def work_until_the_time_is_over(*args):
        work(*args)
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._project_results, 10)
        clock.advance(60)
        asking.join(10)

    setattr(autosave, slow, work_until_the_time_is_over)
    try:
        service.answer.set()
        asking.start()
        asking.join(10)
        assert results == [{"state": "saved"}]
        assert autosave.status("a")["state"] == "saved"
    finally:
        clock.run()
        autosave.close()


def deletion(autosave, timeout):
    """What a deletion asks for. It says where the files are."""
    return threading.Thread(
        target=lambda: autosave.flush_session(
            "a-1", workspace=Path("/then"), branch_id="a-1", timeout=timeout
        )
    )


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("switched", [False, True])
def test_a_deletion_says_where_the_files_are(switched):
    """As long as no other branch is opened: the session runs until it is stopped."""
    autosave, service, store = linked_autosave("a")
    deleting = deletion(autosave, 1000)
    try:
        autosave.schedule_session("a-2")
        assert service.reached.wait(10)
        deleting.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        handed_over(autosave)
        if switched:
            store.active_session_branch = lambda root: "other"
        # What the session reports as it is stopped changes nothing.
        autosave.schedule_session("a-1")
        handed_over(autosave)
        service.answer.set()
        deleting.join(10)
        place = ("/workspace/a-1", "other") if switched else ("/then", "a-1")
        assert service.placements["a-1"] == (Path(place[0]), place[1])
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("gives_up", ["at once", "behind a save", "during its save"])
def test_a_session_that_was_not_deleted_is_saved_where_it_is(monkeypatch, gives_up):
    """It goes on after the deletion was refused, and may be on another branch."""
    autosave, service, _store = linked_autosave("a")
    clock = Clock(monkeypatch, autosave)
    deleting = deletion(autosave, 0 if gives_up == "at once" else 10)
    try:
        if gives_up != "during its save":
            autosave.schedule_session("a-2")
            assert service.reached.wait(10)
        deleting.start()
        assert service.reached.wait(10)
        if gives_up != "at once":
            with autosave._condition:
                assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
            handed_over(autosave)
            clock.advance(10)
        deleting.join(10)
        assert "timed out" in autosave.status("a")["error"]
        assert "a-1" not in service.placements
        clock.run()
        service.answer.set()
        assert autosave._wait(autosave._issued, 10)
        assert service.placements["a-1"] == (Path("/workspace/a-1"), "a-1")
        assert autosave.status("a")["state"] == "saved"
    finally:
        clock.run()
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_a_folder_linked_again_is_not_saved_to_twice_at_once():
    autosave, service, store = linked_autosave("a", "b")
    try:
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        for folder in (None, "/a", None, "/a"):
            store.link("a", folder)
            autosave.project_changed("a", folder)
        assert autosave.flush_project("b", timeout=5)["state"] == "saved"
        twice = ("/a", "/a")
        with service.changed:
            assert not service.changed.wait_for(lambda: twice in service.beside, 0.1)
        service.answer.set()
        assert autosave.flush_session("a-1")["state"] == "saved"
        assert {("/a", "a-1"), ("/a", "a-2")} <= set(service.saves)
        assert twice not in service.beside
    finally:
        service.answer.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_projects_that_answer_are_saved_one_at_a_time():
    autosave, service, _store = linked_autosave("a", "b", "c", "d")
    service.answer.set()
    service.linger = 0.01  # Long enough for another one to come beside it.
    try:
        autosave.schedule_all()
        assert autosave._wait(autosave._issued, 10)
        assert len(service.saves) == 12 and not service.beside
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
def test_a_notice_that_comes_late_does_not_end_the_saves_of_a_project():
    autosave, _service, _store = linked_autosave("b")
    try:
        # Two edits of a project can report here in the other order.
        autosave.project_changed("b", None)
        assert autosave.flush_session("b-1", timeout=5)["state"] == "saved"
    finally:
        autosave.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("fails", ["every thread", "its thread", "the database"])
def test_a_save_that_cannot_start_says_so_and_is_made_later(monkeypatch, fails):
    autosave, _service, store = linked_autosave("b")
    start = threading.Thread.start

    def refuse(thread):
        if fails == "its thread" and thread is autosave._thread:
            return start(thread)
        raise RuntimeError("private detail")

    def fail(_pid):
        raise RuntimeError("private detail")

    try:
        with monkeypatch.context() as patch:
            if fails == "the database":
                patch.setattr(store, "project_session_ids", fail)
            else:
                patch.setattr(threading.Thread, "start", refuse)
            result = autosave.flush_project("b", timeout=5)
        assert result["error"] == "Project history autosave failed (RuntimeError)"
        assert autosave.status("b")["error"] == result["error"]
        assert autosave.flush_project("b")["state"] == "saved"
        assert autosave.status("b")["state"] == "saved"
    finally:
        autosave.close()


class SilentFolder:
    """A folder on a drive that stopped answering: opening it ends when it is told."""

    def __init__(self, monkeypatch, folder, *, opened=0):
        self.reached, self.answer = threading.Event(), threading.Event()
        open_tree = project_history._Tree.__init__
        left = [opened]  # How often it can be opened before it stops answering.

        def open_when_told(tree, root):
            if str(root) == str(folder) and not self.answer.is_set():
                left[0] -= 1
                if left[0] < 0:
                    self.reached.set()
                    assert self.answer.wait(60)
            open_tree(tree, root)

        monkeypatch.setattr(project_history._Tree, "__init__", open_when_told)


def second_project(runner, folder):
    if folder is not None:
        folder.mkdir()
    pid = runner.store.create_project(
        name="Other", folder_path=str(folder) if folder else None
    )["project_id"]
    return pid, runner.create_session(pid), runner.create_session(pid)


def test_what_has_no_folder_is_deleted_at_once(tmp_path, monkeypatch):
    runner, _hub, folder, _pid, root = runner_with_project(tmp_path)
    plain, session, _other = second_project(runner, None)
    silent = SilentFolder(monkeypatch, folder)
    try:
        runner.project_history_autosave.schedule_session(root)
        assert silent.reached.wait(10)
        runner.delete_session(session)
        assert runner.store.get_frame(session) is None
        runner.delete_project(plain)
        assert runner.store.get_project(plain) is None
    finally:
        silent.answer.set()
        runner.close()


def test_nothing_that_has_a_folder_is_deleted_once_the_daemon_stops(tmp_path):
    """A window can still ask for it after the last save."""
    runner, _hub, _folder, pid, root = runner_with_project(tmp_path)
    plain, session, _other = second_project(runner, None)
    runner.close()
    runner.store.add_message(root_frame_id=root, role="user", content="last")
    for delete, name in ((runner.delete_session, root), (runner.delete_project, pid)):
        with pytest.raises(GatewayError, match="retained.*is stopping") as refused:
            delete(name)
        assert refused.value.error_code == "project_history_save_failed"
    assert runner.store.get_frame(root) is not None
    runner.delete_session(session)
    runner.delete_project(plain)
    assert runner.store.get_project(plain) is None


def test_a_folder_that_does_not_answer_holds_up_no_other_project(tmp_path, monkeypatch):
    runner, _hub, folder, _pid, root = runner_with_project(tmp_path)
    linked, session, other = second_project(runner, tmp_path / "second")
    silent = SilentFolder(monkeypatch, folder)
    try:
        runner.project_history_autosave.schedule_session(root)
        assert silent.reached.wait(10)
        for name in (session, other):
            runner.store.add_message(root_frame_id=name, role="user", content="last")
        runner.project_history_autosave.schedule_session(session)
        wait_for_message(runner, linked, session, "last")
        runner.delete_session(session)
        assert runner.store.get_frame(session) is None
        runner.delete_project(linked)
        assert runner.store.get_project(linked) is None
        # Saved before it was deleted, as always.
        sessions = tmp_path / "second" / ".openai4s" / "sessions"
        assert "last" in (sessions / other / "messages.jsonl").read_text()
    finally:
        silent.answer.set()
        runner.close()


@pytest.mark.parametrize("opened", [0, 1], ids=["settings", "session"])
@pytest.mark.parametrize("gone", [False, True], ids=["answers", "fails"])
def test_an_unlinked_project_is_deleted_without_waiting_for_its_old_folder(
    tmp_path, monkeypatch, opened, gone, saving_ends
):
    runner, _hub, folder, pid, root = runner_with_project(tmp_path)
    # While no project has a folder, nothing is saved and nothing is waited for.
    second_project(runner, tmp_path / "second")
    autosave = runner.project_history_autosave
    assert autosave._wait(autosave._issued, 10)
    shutil.rmtree(folder / ".openai4s")
    silent = SilentFolder(monkeypatch, folder, opened=opened)
    try:
        autosave.schedule_session(root)
        assert silent.reached.wait(10)
        runner.store.update_project(pid, folder_path=None)
        autosave.project_changed(pid, None)
        runner.delete_project(pid)
        assert runner.store.get_project(pid) is runner.store.get_frame(root) is None
        # The save that was under way ends only now.
        left = sorted(folder.rglob("*"))
        if gone:
            shutil.rmtree(folder)
            left = []
    finally:
        silent.answer.set()
        runner.close()
        saving_ends()
    assert runner.store.get_setting(autosave._STATUS_PREFIX + pid) is None
    assert sorted(folder.rglob("*")) == left
    assert not (runner.cfg.data_dir / "agent-workspaces" / root).exists()
    for table in (
        autosave._errors,
        autosave._results,
        autosave._project_results,
        autosave._settings_results,
        runner.project_history._states,
    ):
        assert pid not in table and root not in table


def test_a_project_whose_own_folder_does_not_answer_is_kept(tmp_path, monkeypatch):
    runner, _hub, folder, pid, root = runner_with_project(tmp_path)
    workspace = runner.active_workspace_for(root)
    (workspace / "result.txt").write_text("keep")
    autosave = runner.project_history_autosave
    silent = SilentFolder(monkeypatch, folder)
    try:
        autosave.schedule_session(root)
        assert silent.reached.wait(10)
        with monkeypatch.context() as patch:
            for flush in ("flush_session", "flush_project_settings"):
                patch.setattr(
                    autosave, flush, partial(getattr(autosave, flush), timeout=0)
                )
            for delete, name in (
                (runner.delete_session, root),
                (runner.delete_project, pid),
            ):
                with pytest.raises(GatewayError, match="retained.*timed out"):
                    delete(name)
        assert runner.store.get_frame(root) is not None
        assert (workspace / "result.txt").read_text() == "keep"
        assert "timed out" in autosave.status(pid, sessions=[])["error"]
        # And it can be deleted once the folder answers again.
        silent.answer.set()
        runner.delete_project(pid)
        assert runner.store.get_project(pid) is None
    finally:
        silent.answer.set()
        runner.close()


@pytest.mark.stubbed_backend
def test_a_save_that_had_begun_does_not_do_for_a_deletion():
    autosave, service, _store = linked_autosave("a", part="a-1")
    deleting, second, saves = deletion(autosave, 1000), threading.Event(), []
    save = service.sync_session

    def count(root, **kwargs):
        saves.append(root)
        assert len(saves) < 2 or second.wait(60)
        return save(root, **kwargs)

    service.sync_session = count
    try:
        autosave.schedule_session("a-1")
        assert service.reached.wait(10)
        # What changes from here on is not in the save that runs.
        deleting.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        handed_over(autosave)
        service.answer.set()
        assert service.saved(("/a", "a-1"))
        deleting.join(0.2)
        assert deleting.is_alive()
        second.set()
        deleting.join(10)
        assert not deleting.is_alive()
        assert saves == ["a-1", "a-1"]
    finally:
        service.answer.set()
        second.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_the_settings_that_a_deletion_waits_for_come_next():
    autosave, service, _store = linked_autosave("a", part="a-1")
    sibling = Held(service, "a-2")
    deleting = threading.Thread(
        target=lambda: autosave.flush_project_settings("a", timeout=1000)
    )
    try:
        autosave.schedule_all()
        assert service.reached.wait(10)
        deleting.start()
        with autosave._condition:
            assert autosave._condition.wait_for(lambda: autosave._awaited, 10)
        handed_over(autosave)
        service.answer.set()
        deleting.join(10)
        assert not deleting.is_alive()
        assert ("/a", "a-2") not in service.saves
    finally:
        service.answer.set()
        sibling.set()
        autosave.close()


@pytest.mark.stubbed_backend
def test_the_others_are_saved_while_one_is_asked_for_again_and_again():
    autosave, service, _store = linked_autosave("a", part="")
    save, asked = service.sync_session, []

    def ask_again(root, **kwargs):
        if root == "a-1" and len(asked) < 5:
            asked.append(deletion(autosave, 1000))
            with autosave._condition:
                issued = autosave._issued
                asked[-1].start()
                assert autosave._condition.wait_for(
                    lambda: autosave._issued > issued, 10
                )
            handed_over(autosave)
        return save(root, **kwargs)

    service.sync_session = ask_again
    try:
        autosave.schedule_all()
        assert service.saved(("/a", "a-2"))
        assert service.saves.index(("/a", "a-2")) < 4, service.saves
        for one in asked:
            one.join(10)
            assert not one.is_alive()
    finally:
        autosave.close()
