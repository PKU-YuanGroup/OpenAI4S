"""Opening another branch and coming back finds the session as it was left.

A branch is opened from its last checkpoint, and only a Cell, a message and the
person's own checkpoints used to leave one. Whatever happened after the last of
them was lost or in the way: a file that a refresh, a cancel or an upload had
registered was no longer listed, a file changed on the page made the branch
answer 500 from then on, and so did a file deleted on the page.

These tests drive the real routes over HTTP. The ones about variables run real
Cells in a real Python kernel.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import signal
import sqlite3
import threading
import time
import unicodedata
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, recovery_runtime
from openai4s.server.recovery_runtime import (
    _left_out,
    _opened_otherwise,
    _RecordedFiles,
    _spelling,
)
from openai4s.server.session_branching import project_branch_steps
from openai4s.server.session_domain import SessionDomainService
from openai4s.storage.snapshots import WorkspaceCAS, revert_recovery_setting_key
from tests._ports import bound_gateway_server

PROJECT = "project-branch-switch"


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id, event):
        self.emitter(root_frame_id)(event)

    def has_subscriber(self, root_frame_id):
        del root_frame_id
        return False

    def drop_frame(self, root_frame_id):
        del root_frame_id


class _Daemon:
    """A real gateway on a loopback port, and one session in it."""

    def __init__(self, tmp_path, frame_id=None) -> None:
        self.httpd, port = bound_gateway_server()
        self.port = port
        self.cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            host="127.0.0.1",
            port=port,
            notebook_repl=True,
        )
        self.hub = _Hub()
        self.runner = gateway_mod.SessionRunner(
            self.cfg, self.hub, start_idle_sweeper=False
        )
        self.store = self.runner.store
        self.frame_id = frame_id or self.store.new_frame(
            kind="turn", project_id=PROJECT, status="ready"
        )
        self.store.update_frame(self.frame_id, name="branch switch")
        self.httpd.RequestHandlerClass = gateway_mod.make_handler(
            self.cfg, self.hub, self.runner
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.token = local_auth.load_or_mint(self.cfg.data_dir)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.runner.close()
        self.store.close()  # or the next daemon of this process has the same one

    def request(self, method, path, body=None, *, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            payload = None if body is None else json.dumps(body).encode("utf-8")
            headers = {local_auth.TOKEN_HEADER: self.token}
            if payload is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, "/api/v1" + path, body=payload, headers=headers)
            response = conn.getresponse()
            data = response.read()
            if raw:
                return response.status, data
            return response.status, (json.loads(data) if data else None)
        finally:
            conn.close()

    def ok(self, method, path, body=None):
        code, answer = self.request(method, path, body)
        assert code in (200, 201, 202), (method, path, code, answer)
        return answer

    # what a person does -------------------------------------------------------
    def upload(self, name, text, **more):
        content = base64.b64encode(text.encode("utf-8")).decode("ascii")
        self.ok(
            "POST",
            "/uploads",
            {
                "frame_id": self.frame_id,
                "filename": name,
                "content_base64": content,
                **more,
            },
        )

    def checkpoint(self):
        return self.ok(
            "POST",
            f"/frames/{self.frame_id}/branches/checkpoints",
            {"reason": "manual"},
        )["checkpoint_id"]

    def fork(self, checkpoint_id=None):
        return self.ok(
            "POST",
            f"/frames/{self.frame_id}/branches/fork",
            {"from_checkpoint_id": checkpoint_id or self.checkpoint()},
        )["branch_id"]

    def open(self, branch_id):
        return self.request(
            "POST",
            f"/frames/{self.frame_id}/branches/{quote(branch_id, safe='')}/activate",
            {},
        )

    def cell(self, code):
        accepted = self.ok(
            "POST",
            f"/frames/{self.frame_id}/kernel/execute",
            {"language": "python", "code": code},
        )
        return self.runner._jobs[accepted["job_id"]].wait_result()["cell"]

    # what the person sees -----------------------------------------------------
    def listed(self):
        """Every listed file with the content that the page shows for it."""
        files = {}
        for row in self.ok("GET", f"/frames/{self.frame_id}/artifacts"):
            code, data = self.request("GET", f"/artifacts/{row['id']}", raw=True)
            assert code == 200, (row, data)
            files[row["filename"]] = data.decode("utf-8")
        return files

    def artifact_id(self, name):
        rows = self.ok("GET", f"/frames/{self.frame_id}/artifacts")
        return next(row["id"] for row in rows if row["filename"] == name)

    def rules(self):
        rows = self.ok("GET", f"/frames/{self.frame_id}/permissions")["rules"]
        return sorted(
            (row["tool"], row["pattern"], row["decision"])
            for row in rows.get("conversation", [])
        )

    def workspace(self, branch_id=None):
        return self.runner.workspace_for_branch(
            self.frame_id, branch_id or self.frame_id
        )

    def on_disk(self, branch_id=None):
        folder = self.workspace(branch_id)
        return {
            path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        }


@pytest.fixture
def daemon(tmp_path):
    instance = _Daemon(tmp_path)
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def two_branches(daemon):
    """The main line and a branch of it, with the same two files in both."""

    daemon.upload("mine.txt", "one\n")
    daemon.upload("other.txt", "other\n")
    return daemon, daemon.fork()


def _there_and_back(daemon, branch):
    code, body = daemon.open(branch)
    assert code == 200, body
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    return body


def _collect(daemon, session, name, text):
    """A refresh or a cancel brings a job's file in and registers it."""

    path = session.workspace / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    events: list[dict] = []
    daemon.runner.artifacts.capture_collected(session, [str(path)], events.append)
    return events


# 1. what was registered after the last Cell -----------------------------------
def test_files_registered_after_the_last_checkpoint_are_listed_again(two_branches):
    daemon, branch = two_branches
    state = daemon.runner._state(daemon.frame_id, PROJECT)
    daemon.upload("late.txt", "uploaded\n")
    _collect(daemon, state, "hpc/job-1/out.txt", "from the host\n")
    left = daemon.listed()
    assert {"late.txt", "hpc/job-1/out.txt"} <= set(left)

    code, body = daemon.open(branch)
    assert code == 200, body
    assert set(daemon.listed()) == {"mine.txt", "other.txt"}

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == left


# a name that belongs to another branch, or was taken back ----------------------
def _uploaded_on_the_other_branch(daemon):
    branch = daemon.fork()
    daemon.upload("late.txt", "of the first\n")
    assert daemon.open(branch)[0] == 200
    return branch


def _taken_back_by_a_revert(daemon):
    target = daemon.checkpoint()
    branch = daemon.fork(target)
    daemon.upload("late.txt", "of the first\n")
    daemon.checkpoint()  # so that the revert takes the file away
    _revert(daemon, target)
    return branch


def _collected_after_the_switch(daemon):
    branch = daemon.fork()
    left = daemon.runner._state(daemon.frame_id, PROJECT)
    assert daemon.open(branch)[0] == 200
    _collect(daemon, left, "late.txt", "of the first\n")
    return branch


@pytest.mark.parametrize(
    "way",
    [
        _uploaded_on_the_other_branch,
        _taken_back_by_a_revert,
        _collected_after_the_switch,
    ],
    ids=lambda f: f.__name__.strip("_"),
)
def test_a_name_that_is_not_listed_here_can_be_uploaded(tmp_path, way):
    """The upload answered 500, and OpenAI4S did not start again after it."""

    daemon = _Daemon(tmp_path)
    try:
        daemon.upload("mine.txt", "one\n")
        here, there = way(daemon), daemon.frame_id
        elsewhere = {"mine.txt": "one\n", "late.txt": "of the first\n"}
        if way is _taken_back_by_a_revert:
            here, there, elsewhere = there, here, {"mine.txt": "one\n"}
        assert daemon.listed() == {"mine.txt": "one\n"}

        # Nothing of that name is to be seen here, so the page need not ask.
        daemon.upload("late.txt", "of the second\n", if_exists="error")
        listed = {"mine.txt": "one\n", "late.txt": "of the second\n"}
        assert daemon.listed() == listed

        assert daemon.open(there)[0] == 200
        assert daemon.listed() == elsewhere
        assert daemon.open(here)[0] == 200
        assert daemon.listed() == listed
    finally:
        daemon.close()
    _Daemon(tmp_path).close()


# 2. what was changed on the page ----------------------------------------------
def _edit(daemon):
    daemon.ok(
        "POST",
        f"/artifacts/{daemon.artifact_id('mine.txt')}/edit",
        {"content": "two\n"},
    )
    return {"mine.txt": "two\n", "other.txt": "other\n"}


def _upload_the_same_name(daemon):
    daemon.upload("mine.txt", "three\n")
    return {"mine.txt": "three\n", "other.txt": "other\n"}


def _rename(daemon, name="mine.txt", new_name="renamed.txt"):
    daemon.ok(
        "POST",
        f"/artifacts/{daemon.artifact_id(name)}/rename",
        {"filename": new_name},
    )
    return {"renamed.txt": "one\n", "other.txt": "other\n"}


def _delete(daemon):
    daemon.ok("DELETE", f"/artifacts/{daemon.artifact_id('mine.txt')}")
    return {"other.txt": "other\n"}


@pytest.mark.parametrize(
    "change", [_edit, _upload_the_same_name, _rename, _delete], ids=lambda f: f.__name__
)
def test_a_file_changed_on_the_page_does_not_lock_the_branch(two_branches, change):
    daemon, branch = two_branches
    expected = change(daemon)
    assert daemon.listed() == expected
    assert daemon.on_disk() == expected

    # Twice: the second visit is opened from what the first one left.
    for _ in range(2):
        code, body = daemon.open(branch)
        assert code == 200, body
        code, body = daemon.open(daemon.frame_id)
        assert code == 200, body
        assert daemon.listed() == expected
        assert daemon.on_disk() == expected


# 3. the rules of the session --------------------------------------------------
def test_a_switch_leaves_the_rules_of_the_session_alone(daemon):
    def rule(pattern, decision):
        return daemon.ok(
            "POST",
            "/permissions",
            {
                "scope": "conversation",
                "frame_id": daemon.frame_id,
                "tool": "bash",
                "pattern": pattern,
                "decision": decision,
            },
        )["rule_id"]

    first = rule("make *", "allow")
    daemon.upload("mine.txt", "one\n")
    branch = daemon.fork()
    daemon.ok("DELETE", f"/permissions/{first}")
    rule("curl *", "deny")
    current = [("bash", "curl *", "deny")]
    assert daemon.rules() == current

    code, body = daemon.open(branch)
    assert code == 200, body
    assert daemon.rules() == current
    assert body["dimensions"]["permissions"] == {
        "applied": False,
        "conversation_rule_count": 1,
    }

    # What is decided while another branch is open holds after coming back.
    rule("scp *", "deny")
    current.append(("bash", "scp *", "deny"))
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.rules() == current


# 4. what was deleted ----------------------------------------------------------
def test_a_branch_opens_without_a_deleted_file_and_names_it(two_branches):
    daemon, branch = two_branches
    daemon.upload("twin.txt", "one\n")  # the same bytes, and it stays
    # A comment on the file is in the branch's checkpoint too.
    daemon.ok(
        "POST",
        f"/frames/{daemon.frame_id}/annotations",
        {
            "artifact_id": daemon.artifact_id("mine.txt"),
            "artifact_name": "mine.txt",
            "body": "look here",
            "rel_x": 0.5,
            "rel_y": 0.5,
        },
    )
    second = daemon.fork()
    daemon.ok("DELETE", f"/artifacts/{daemon.artifact_id('mine.txt')}")
    # No name in the checkpoints is this one's any more.
    daemon.ok(
        "POST",
        f"/artifacts/{daemon.artifact_id('other.txt')}/rename",
        {"filename": "renamed.txt"},
    )

    for opened, files in ((branch, 1), (second, 2)):
        code, body = daemon.open(opened)
        assert code == 200, body
        artifacts = body["dimensions"]["artifacts"]
        assert (artifacts["missing"], artifacts["missing_count"]) == (["mine.txt"], 1)
        listed = daemon.listed()
        assert "mine.txt" not in listed and len(listed) == files

    # Named once: the branch is as the person saw it, so nothing is missing.
    for opened in (daemon.frame_id, second):
        code, body = daemon.open(opened)
        assert code == 200, body
        assert body["dimensions"]["artifacts"]["missing"] == []


def test_a_page_that_shows_another_branch_changes_neither(two_branches):
    """A window sends the branch that it shows, and another one may have opened a
    different branch since. A checkpoint under the old name put the list and the
    comments of the open branch where those of the named one were."""

    daemon, second = two_branches
    base = f"/frames/{daemon.frame_id}"

    def comment(text):
        pinned = {"artifact_id": daemon.artifact_id("mine.txt"), "x": 0.1, "y": 0.1}
        daemon.ok("POST", f"{base}/annotations", {**pinned, "body": text})

    def seen():
        pins = daemon.ok("GET", f"{base}/annotations")["annotations"]
        return daemon.listed(), [pin["body"] for pin in pins]

    kept = daemon.checkpoint()
    comment("on the first")
    first = seen()
    assert daemon.open(second)[0] == 200
    daemon.upload("late.txt", "late\n")
    comment("on the second")
    left = seen()
    assert left != first and daemon.open(daemon.frame_id)[0] == 200

    for path, body in (
        ("branches/checkpoints", {"reason": "manual"}),
        ("branches/revert", {"target_checkpoint_id": kept}),
        ("revert/undo", {"revert_checkpoint_id": kept}),
    ):
        code, answer = daemon.request(
            "POST", f"{base}/{path}", {**body, "branch_id": second}
        )
        assert (code, answer["code"]) == (409, "branch_changed"), (path, answer)

    assert seen() == first
    assert daemon.open(second)[0] == 200
    assert seen() == left
    daemon.ok("POST", f"{base}/branches/checkpoints", {"branch_id": second})


def _revert(daemon, checkpoint_id):
    """What the route calls."""

    return daemon.runner.mutate_session_domain(
        daemon.frame_id,
        PROJECT,
        operation="revert_session",
        mutate=lambda: daemon.runner.session_domain.revert_apply(
            daemon.frame_id,
            target_checkpoint_id=checkpoint_id,
            branch_id=daemon.frame_id,
        ),
        invalidate_kernel=True,
    )


def _undo(daemon, revert_checkpoint_id):
    return daemon.runner.mutate_session_domain(
        daemon.frame_id,
        PROJECT,
        operation="undo_revert",
        mutate=lambda: daemon.runner.session_domain.revert_undo(
            daemon.frame_id,
            revert_checkpoint_id=revert_checkpoint_id,
            branch_id=daemon.frame_id,
        ),
        invalidate_kernel=True,
    )


def test_a_revert_past_a_deleted_file_does_not_lock_the_session(daemon):
    daemon.upload("mine.txt", "one\n")
    daemon.upload("other.txt", "other\n")
    target = daemon.checkpoint()
    daemon.ok("DELETE", f"/artifacts/{daemon.artifact_id('mine.txt')}")
    daemon.checkpoint()

    result = _revert(daemon, target)
    assert result["ok"] is True
    assert result["projection"]["artifacts"]["missing"] == ["mine.txt"]
    assert daemon.store.get_setting(revert_recovery_setting_key(daemon.frame_id)) is (
        None
    )
    assert daemon.listed() == {"other.txt": "other\n"}
    daemon.upload("still.txt", "writable\n")


def test_what_a_revert_took_back_stays_away_after_a_switch(two_branches):
    daemon, branch = two_branches

    def seen():
        log = daemon.ok("GET", f"/frames/{daemon.frame_id}/execution-log")
        files = daemon.listed()
        assert files == daemon.on_disk()
        return files, [entry["source"] for entry in log["entries"]]

    daemon.cell("x = 1\n")
    target, before = daemon.checkpoint(), seen()
    _edit(daemon)
    daemon.upload("late.txt", "uploaded\n")
    daemon.cell("x = 2\n")
    after = seen()
    result = _revert(daemon, target)
    assert result["projection"]["permissions"]["applied"] is True
    assert seen() == before

    for opened in (branch, daemon.frame_id):
        code, body = daemon.open(opened)
        assert code == 200, body
    assert seen() == before

    # It can still be undone: the page looks past what the switch recorded.
    reverted = result["checkpoint"]["checkpoint_id"]
    head = daemon.store.get_session_branch(daemon.frame_id)["head_checkpoint_id"]
    head = daemon.store.get_session_checkpoint(head)
    assert (head["reason"], head["parent_checkpoint_id"]) == ("branch_left", reverted)
    assert _undo(daemon, reverted)["ok"] is True
    assert seen() == after != before


def _upload_another(daemon):
    daemon.upload("late.txt", "uploaded\n")


@pytest.mark.parametrize("change", [_edit, _upload_another], ids=lambda f: f.__name__)
def test_an_undo_spares_what_it_spares_without_a_switch(tmp_path, change):
    """It is one click, and shows nobody beforehand what it writes over."""

    def undone(home, *, switch):
        home.mkdir()
        daemon = _Daemon(home)
        try:
            daemon.upload("mine.txt", "one\n")
            branch, target = daemon.fork(), daemon.checkpoint()
            daemon.upload("mine.txt", "taken back\n")
            daemon.checkpoint()
            reverted = _revert(daemon, target)["checkpoint"]["checkpoint_id"]
            change(daemon)
            for opened in (branch, daemon.frame_id) if switch else ():
                code, body = daemon.open(opened)
                assert code == 200, body
            result = _undo(daemon, reverted)
            return result["ok"], daemon.listed(), daemon.on_disk()
        finally:
            daemon.close()

    stayed = undone(tmp_path / "stayed", switch=False)
    assert stayed[0] is (change is _upload_another)
    assert undone(tmp_path / "switched", switch=True) == stayed


def _ask_while_busy(daemon, *asked):
    """Each of ``asked`` waits in the queue, in this order, and then runs."""

    state = daemon.runner._state(daemon.frame_id, PROJECT)
    queue = daemon.runner.executions
    threads = [threading.Thread(target=request) for request in asked]
    with daemon.runner._session_execution(
        state, owner="lifecycle", owner_id="busy", reason="something else"
    ):
        for number, thread in enumerate(threads, start=1):
            thread.start()
            deadline = time.monotonic() + 20
            while queue.snapshot(daemon.frame_id)["queued_count"] < number:
                assert time.monotonic() < deadline, "the request never queued"
                time.sleep(0.01)
    for thread in threads:
        thread.join(timeout=30)


def test_a_switch_does_not_go_on_after_a_revert_that_failed_half_way(
    two_branches, monkeypatch
):
    """Both were asked for while something else was running."""

    daemon, branch = two_branches
    target = daemon.checkpoint()
    expected = _edit(daemon)
    daemon.checkpoint()
    answers = {}

    def revert():
        try:
            answers["revert"] = _revert(daemon, target)
        except RuntimeError as error:
            answers["revert"] = error

    def switch():
        answers["switch"] = daemon.open(branch)

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(daemon.runner.session_domain.cas, "restore", full_disk)
        _ask_while_busy(daemon, revert, switch)
    assert isinstance(answers["revert"], RuntimeError), answers
    assert answers["switch"][0] == 423, answers

    # The next request first settles the revert, and then the branch is whole.
    for opened in (branch, daemon.frame_id):
        code, body = daemon.open(opened)
        assert code == 200, body
    assert daemon.listed() == daemon.on_disk() == expected


@pytest.mark.parametrize("other", ["the same branch", "another branch"])
def test_two_switches_at_once_leave_the_branch_as_it_was(two_branches, other):
    """Two windows, or two clicks: the second one finds the branch left."""

    daemon, branch = two_branches
    second = branch if other == "the same branch" else daemon.fork()
    daemon.upload("late.txt", "uploaded\n")
    left = daemon.listed()
    answers = {}

    def switch(name, branch_id):
        answers[name] = daemon.open(branch_id)

    _ask_while_busy(
        daemon, lambda: switch("first", branch), lambda: switch("second", second)
    )
    assert answers["first"][0] == 200, answers
    assert answers["second"][0] != 200, answers
    assert daemon.store.active_session_branch(daemon.frame_id) == branch

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == daemon.on_disk() == left


# what a switch cannot be stopped by -------------------------------------------
def _leave_no_checkpoint(daemon, monkeypatch):
    """The state that a switch left behind before branches kept one."""

    monkeypatch.setattr(
        SessionDomainService, "leave_branch", lambda *_args, **_kwargs: None
    )


def test_a_branch_left_without_a_checkpoint_opens_as_its_folder_is(
    two_branches, monkeypatch
):
    daemon, branch = two_branches
    expected = _edit(daemon)
    daemon.upload("late.txt", "uploaded\n")
    expected["late.txt"] = "uploaded\n"
    with monkeypatch.context() as patch:
        _leave_no_checkpoint(daemon, patch)
        code, body = daemon.open(branch)
        assert code == 200, body

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == expected
    assert daemon.on_disk() == expected
    # From here on the branch has a checkpoint of what it is.
    head = daemon.store.get_session_branch(daemon.frame_id)["head_checkpoint_id"]
    assert body["checkpoint_id"] == head
    code, body = daemon.open(branch)
    assert code == 200, body
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == expected


def test_a_data_folder_behind_a_link_is_the_same_folder(tmp_path):
    """The path of a file is on record as it was spelled."""

    (tmp_path / "disk").mkdir()
    (tmp_path / "home").symlink_to(tmp_path / "disk")
    daemon = _Daemon(tmp_path / "home")
    try:
        daemon.upload("mine.txt", "one\n")
        branch = daemon.fork()
        # Through the link, and past it.
        linked = daemon.runner._state(daemon.frame_id, PROJECT)
        assert daemon.open(branch)[0] == 200
        for number, home in enumerate(("home", "disk")):
            path = tmp_path / home / "agent-workspaces" / daemon.frame_id
            path = path / f"out-{number}.txt"
            path.write_text("late\n", encoding="utf-8")
            daemon.runner.artifacts.capture_collected(linked, [str(path)], print)
        code, body = daemon.open(daemon.frame_id)
        assert code == 200, body
        assert set(daemon.listed()) == {"mine.txt", "out-0.txt", "out-1.txt"}
    finally:
        daemon.close()


def test_a_checkpoint_that_fails_does_not_keep_the_person_on_the_branch(
    two_branches, monkeypatch
):
    daemon, branch = two_branches
    expected = _edit(daemon)
    create = daemon.runner.session_domain.branching.create_checkpoint

    def full_disk(*args, **kwargs):
        if kwargs.get("reason") == "branch_left":
            raise OSError(28, "No space left on device")
        return create(*args, **kwargs)

    monkeypatch.setattr(
        daemon.runner.session_domain.branching, "create_checkpoint", full_disk
    )
    code, body = daemon.open(branch)
    assert code == 200, body
    failed = [
        event
        for event in daemon.hub.events
        if event.get("type") == "cursor_checkpoint_failed"
    ]
    assert [event["branch_id"] for event in failed] == [daemon.frame_id]
    assert "No space" not in json.dumps(failed)

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == expected


def test_a_folder_that_cannot_be_compared_opens_as_it_is(two_branches, monkeypatch):
    daemon, branch = two_branches
    expected = _edit(daemon)
    code, body = daemon.open(branch)
    assert code == 200, body

    def unreadable(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(daemon.runner.session_domain.cas, "preview_restore", unreadable)
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    workspace = body["dimensions"]["workspace"]
    assert (workspace["changed_count"], workspace["missing_count"]) == (None, None)
    assert daemon.listed() == daemon.on_disk() == expected


def test_an_empty_folder_is_filled_whole_or_not_at_all(two_branches, monkeypatch):
    """The files of a folder are taken as they are, so half of them would stay."""

    daemon, branch = two_branches
    folder = daemon.workspace(branch)
    shutil.rmtree(folder)  # as after an import, which writes only the open one
    beside = sorted(path.name for path in folder.parent.iterdir())
    cas = daemon.runner.session_domain.cas
    materialize = cas.materialize

    def full_disk(tree_id, destination):
        materialize(tree_id, destination, paths=["mine.txt"])
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(cas, "materialize", full_disk)
        code, body = daemon.open(branch)
    assert code == 500, body
    assert daemon.store.active_session_branch(daemon.frame_id) == daemon.frame_id
    assert daemon.on_disk(branch) == {}

    code, body = daemon.open(branch)
    assert code == 200, body
    assert body["dimensions"]["workspace"]["writes_count"] == 2
    assert daemon.on_disk(branch) == {"mine.txt": "one\n", "other.txt": "other\n"}
    assert sorted(path.name for path in folder.parent.iterdir()) == sorted(
        [*beside, folder.name]
    )


def test_a_file_that_arrives_after_leaving_waits_for_its_branch(two_branches):
    daemon, branch = two_branches
    # A refresh and a cancel hold the session as it was when they began.
    old = daemon.runner._state(daemon.frame_id, PROJECT)
    code, body = daemon.open(branch)
    assert code == 200, body

    events = _collect(daemon, old, "hpc/job-1/out.txt", "from the host\n")
    events += _collect(daemon, old, "mine.txt", "the job's\n")
    here = {"mine.txt": "one\n", "other.txt": "other\n"}
    assert daemon.listed() == here
    assert events == [], "the open branch has no new file"

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == {
        "mine.txt": "the job's\n",
        "other.txt": "other\n",
        "hpc/job-1/out.txt": "from the host\n",
    }
    code, body = daemon.open(branch)
    assert code == 200, body
    assert daemon.listed() == here


def test_a_file_that_arrives_while_its_branch_is_left_is_listed_again(
    two_branches, monkeypatch
):
    """The checkpoint has read what is listed, and is not written yet."""

    daemon, branch = two_branches
    old = daemon.runner._state(daemon.frame_id, PROJECT)
    cas = daemon.runner.session_domain.cas
    capture = cas.capture
    arrived: list[dict] = []

    def meanwhile(folder, **kwargs):
        if not arrived and folder == daemon.workspace():
            arrived.extend(_collect(daemon, old, "hpc/out.txt", "from the host\n"))
            time.sleep(0.01)  # the checkpoint is not of the same millisecond
        return capture(folder, **kwargs)

    monkeypatch.setattr(cas, "capture", meanwhile)
    code, body = daemon.open(branch)
    assert code == 200, body
    assert arrived

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed()["hpc/out.txt"] == "from the host\n"


def test_a_file_that_no_snapshot_holds_is_in_the_checkpoint_of_its_branch(
    two_branches, monkeypatch
):
    """A result may be too large for one, and then the folder looks unchanged."""

    daemon, branch = two_branches
    old = daemon.runner._state(daemon.frame_id, PROJECT)
    code, body = daemon.open(branch)
    assert code == 200, body
    monkeypatch.setattr(daemon.runner.session_domain.cas, "max_file_bytes", 10)
    _collect(daemon, old, "hpc/job-1/out.txt", "more than ten bytes\n")

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert "hpc/job-1/out.txt" in daemon.listed()
    rows = daemon.ok("GET", f"/frames/{daemon.frame_id}/artifacts")
    head = daemon.store.get_session_checkpoint(body["checkpoint_id"])
    assert set(head["artifact_versions"]) == {row["version_id"] for row in rows}


def test_the_other_branch_of_an_imported_session_opens(two_branches):
    daemon, branch = two_branches
    daemon.upload("late.txt", "uploaded\n")
    domain = daemon.runner.session_domain
    package = domain.session_export(daemon.frame_id)["data"]
    imported = domain.session_import(package)
    source, daemon.frame_id = daemon.frame_id, imported["root_frame_id"]
    assert daemon.frame_id != source
    # The person lets it run: it can be read, but not used, until then.
    daemon.runner.execute_recovery_action(
        daemon.frame_id,
        daemon.store.get_frame(daemon.frame_id)["project_id"],
        "restart_fresh",
        confirmed=True,
    )
    other = next(
        row["branch_id"]
        for row in daemon.store.list_session_branches(daemon.frame_id)
        if row["branch_id"] != imported["active_branch_id"]
    )

    both = {"mine.txt": "one\n", "other.txt": "other\n"}
    main_line = imported["active_branch_id"]
    # The second time from what the first visit left behind.
    for branch, files in [
        (other, both),
        (main_line, {**both, "late.txt": "uploaded\n"}),
    ] * 2:
        code, body = daemon.open(branch)
        assert code == 200, body
        assert daemon.on_disk(branch) == files
        assert daemon.listed() == files


# what is not a file -----------------------------------------------------------
def _comment(daemon):
    """On a passage of a page; one on a picture has a point instead."""

    daemon.store.add_annotation(
        root_frame_id=daemon.frame_id,
        artifact_id=daemon.artifact_id("mine.txt"),
        artifact_name="mine.txt",
        rel_x=0,
        rel_y=0,
        body="of which plate?",
        kind="html",
        locator='{"quote": "3.2 uM", "selector": "#ic50"}',
    )
    return lambda: daemon.store.list_annotations(daemon.frame_id)


def _plan(daemon):
    daemon.store.create_plan(
        frame_id=daemon.frame_id,
        project_id=PROJECT,
        title="Fit the curves",
        rationale=None,
        confidence=None,
        steps=[{"id": "s1", "title": "Read the plate"}],
    )
    return lambda: [
        (plan["title"], plan["status"], plan["steps"])
        for plan in daemon.store.list_plans(daemon.frame_id)
    ]


def _cards(daemon):
    return [
        (step["status"], (step.get("output") or {}).get("verdict"))
        for step in daemon.store.list_steps(daemon.frame_id)
        if step["kind"] == "review"
    ]


def _review(daemon):
    daemon.store.add_step(step_id="r-1", frame_id=daemon.frame_id, kind="review")
    daemon.store.update_step("r-1", status="done", output={"verdict": "pass"})
    return lambda: _cards(daemon)


@pytest.mark.parametrize(
    "add", [_comment, _plan, _review], ids=lambda f: f.__name__.strip("_")
)
def test_what_was_added_beside_the_files_is_there_again(two_branches, add):
    daemon, branch = two_branches
    _there_and_back(daemon, branch)
    seen = add(daemon)
    left = seen()
    assert left

    for _ in range(2):
        _there_and_back(daemon, branch)
        assert seen() == left


def _project_memory(daemon, scope=PROJECT):
    daemon.store.add_memory(content="Plates are read at 450 nm", project_id=scope)
    return lambda: [
        memory["content"] for memory in daemon.store.list_memories(project_id=PROJECT)
    ]


def _global_memory(daemon):
    return _project_memory(daemon, "global")


def _checkpoint(daemon):
    """What the route calls: the record of its answer has no plan or memory in it."""

    return daemon.runner.mutate_session_domain(
        daemon.frame_id,
        PROJECT,
        operation="create_checkpoint",
        mutate=lambda: daemon.runner.session_domain.create_checkpoint(
            daemon.frame_id, reason="manual"
        ),
    )["checkpoint_id"]


def _opened(daemon, branch):
    """The answer of a switch, which is also what every window is told."""

    daemon.hub.events.clear()
    code, body = daemon.open(branch)
    assert code == 200, body
    told = [
        event["status"]
        for event in daemon.hub.events
        if event["type"] == "branch_activation_state"
    ]
    assert told == [body["status"]]
    assert body["ok"] is (body["status"] == "active")
    assert body["activation_state"] == body["status"].title()
    return body


@pytest.mark.parametrize(
    "add", [_project_memory, _global_memory, _plan], ids=lambda f: f.__name__.strip("_")
)
def test_a_switch_that_brought_everything_back_says_so(daemon, add):
    """With a plan or a memory in the session the answer was `partial`: it went by
    the list of them in the checkpoint, and not by what was restored."""

    daemon.cell("x = 41 + 1\n")
    seen = add(daemon)
    left = seen()
    assert left
    branch = daemon.fork(_checkpoint(daemon))
    for opened in (branch, daemon.frame_id):
        body = _opened(daemon, opened)
        assert body["status"] == "active", body["dimensions"]
        for item in ("plans", "memories"):
            assert body["dimensions"][item] == {"applied": True, "reason": None}
        assert seen() == left
        assert daemon.cell("print(x)")["stdout"].strip() == "42"


NO_COPY = "legacy_checkpoint_without_domain_state_snapshot"


def _without_their_text(daemon, checkpoint_id):
    """A checkpoint as it was before it had the text of plans, reviews and memories."""

    with daemon.store._lock:
        daemon.store._conn.execute(
            "DELETE FROM checkpoint_state_snapshots WHERE checkpoint_id=?",
            (checkpoint_id,),
        )
        daemon.store._conn.commit()


@pytest.mark.parametrize("added", ["before it", "after it"])
def test_a_switch_says_what_an_older_checkpoint_has_no_copy_of(daemon, added):
    """Also when it names no plan and no memory: those that the person has now are
    not the ones that the branch had."""

    daemon.cell("x = 41 + 1\n")
    checkpoint = _checkpoint(daemon) if added == "after it" else None
    looks = [add(daemon) for add in (_plan, _project_memory)]
    left = [seen() for seen in looks]
    checkpoint = checkpoint or _checkpoint(daemon)
    branch = daemon.fork(checkpoint)
    _without_their_text(daemon, checkpoint)

    body = _opened(daemon, branch)
    assert body["status"] == "partial"
    for item in ("plans", "memories"):
        assert body["dimensions"][item] == {"applied": False, "reason": NO_COPY}
    # They stay as they were, and nothing else is missing.
    assert [seen() for seen in looks] == left
    assert body["dimensions"]["namespace"]["status"] == "active"
    assert daemon.cell("print(x)")["stdout"].strip() == "42"

    # The next checkpoint of a branch has them, also the one that leaving it makes.
    for opened in (daemon.frame_id, branch):
        assert _opened(daemon, opened)["status"] == "active"
        assert [seen() for seen in looks] == left


def test_a_revert_says_what_an_older_checkpoint_has_no_copy_of(daemon):
    """The page reads it from this answer, and from the one of the undo."""

    seen = _plan(daemon)
    left = seen()
    target = _checkpoint(daemon)
    _without_their_text(daemon, target)
    daemon.upload("late.txt", "uploaded\n")

    reverted = _revert(daemon, target)
    undone = _undo(daemon, reverted["checkpoint"]["checkpoint_id"])
    for answer, reason in ((reverted, NO_COPY), (undone, None)):
        state = answer["projection"]["session_state"]
        assert state.get("reason") == reason
        assert state["plans"]["applied"] is state["memory"]["applied"] is (not reason)
    assert seen() == left


def test_a_failed_kernel_is_said_to_have_failed(daemon, monkeypatch):
    """A checkpoint without a copy of the plans does not make that `partial`. Asked
    of what the route calls: the record of its answers has no such failure in it."""

    def fails(*args, **kwargs):
        raise RuntimeError("no kernel")

    daemon.cell("x = 41 + 1\n")
    checkpoint = _checkpoint(daemon)
    branch = daemon.fork(checkpoint)
    _without_their_text(daemon, checkpoint)
    monkeypatch.setattr(daemon.runner.session_domain.recovery, "prepare_action", fails)
    body = daemon.runner.activate_session_branch(daemon.frame_id, PROJECT, branch)
    assert body["status"] == body["dimensions"]["namespace"]["status"] == "failed"
    assert body["dimensions"]["plans"] == {"applied": False, "reason": NO_COPY}


def test_a_step_is_on_the_branch_that_was_open(two_branches):
    """A review and a Notebook Cell need no question on their branch."""

    daemon, branch = two_branches
    store, main_line = daemon.store, daemon.frame_id

    def step(name):
        time.sleep(0.002)  # They go by the millisecond.
        store.add_step(
            step_id=name,
            frame_id=main_line,
            kind="review",
            title="Reviewer",
            status="done",
        )

    def question(text):
        time.sleep(0.002)
        store.add_message(
            root_frame_id=main_line,
            branch_id=store.active_session_branch(main_line),
            role="user",
            content=text,
        )

    def seen():
        rows = daemon.ok("GET", f"/frames/{main_line}/steps")["steps"]
        return [row["step_id"] for row in rows]

    question("on the main line")
    step("main-1")
    for turn in (1, 2):
        assert daemon.open(branch)[0] == 200
        step(f"branch-{turn}")
        question("on the branch")
        assert daemon.open(main_line)[0] == 200
        step(f"main-{turn + 1}")

    for _ in range(2):
        assert seen() == ["main-1", "main-2", "main-3"]
        assert daemon.open(branch)[0] == 200
        assert seen() == ["branch-1", "branch-2"]
        assert daemon.open(main_line)[0] == 200


def test_a_switch_of_an_older_release_moves_no_step(two_branches):
    """1.0.4 wrote no line when the same place was opened again, so its last line
    need not be its last switch."""

    daemon, branch = two_branches
    store, main_line = daemon.store, daemon.frame_id
    for opened in (branch, main_line):
        time.sleep(0.002)
        daemon.runner.session_domain._persist_domain_event(
            {
                "type": "branch_activated",
                "root_frame_id": main_line,
                "branch_id": opened,
                "checkpoint_id": f"checkpoint of {opened}",
            }
        )
    time.sleep(0.002)
    store.add_message(
        root_frame_id=main_line, branch_id=main_line, role="user", content="a question"
    )
    store.add_message(
        root_frame_id=main_line, branch_id=branch, role="user", content="another"
    )
    time.sleep(0.002)
    daemon.runner.session_domain._persist_domain_event(
        {
            "type": "branch_activated",
            "root_frame_id": main_line,
            "branch_id": main_line,
            "checkpoint_id": "the place where it was before",
        }
    )
    time.sleep(0.002)
    store.add_step(step_id="made", frame_id=main_line, kind="review", status="done")

    def seen(on):
        rows = project_branch_steps(
            store, main_line, store.list_steps(main_line), branch_id=on
        )
        return [row["step_id"] for row in rows]

    assert (seen(branch), seen(main_line)) == (["made"], [])


def test_a_look_at_another_branch_leaves_no_checkpoint(two_branches):
    """The list has an end, and these would push out the person's own ones."""

    daemon, branch = two_branches
    daemon.cell("x = 41 + 1\n")
    for add in (_comment, _plan, _review):
        add(daemon)
    daemon.store.add_memory(content="Plates are read at 450 nm", project_id=PROJECT)
    daemon.store.set_capability_enabled(
        "skill", "notes", True, scope="session", scope_id=daemon.frame_id
    )

    def checkpoints():
        rows = daemon.store.list_session_checkpoints(daemon.frame_id, limit=1000)
        return {row["checkpoint_id"]: row["reason"] for row in rows}

    before = checkpoints()
    _there_and_back(daemon, branch)
    left = checkpoints()
    # What was added since the Cell, and the first one of the other branch.
    assert sorted(left[key] for key in left.keys() - before.keys()) == [
        "branch_left",
        "branch_left",
    ]
    for _ in range(2):
        body = _there_and_back(daemon, branch)
        assert checkpoints() == left
    assert body["dimensions"]["namespace"]["status"] == "active", body


def test_every_switch_is_in_the_timeline(two_branches):
    """Also one back to a branch that is as its last checkpoint has it."""

    daemon, branch = two_branches

    def entries(opened):
        url = f"/frames/{daemon.frame_id}/action-timeline?branch_id={opened}"
        groups = daemon.ok("GET", url)["groups"]
        return [group["kind"] for group in groups].count("branch")

    before = [entries(branch), entries(daemon.frame_id)]
    for _ in range(3):
        _there_and_back(daemon, branch)
    after = [entries(branch), entries(daemon.frame_id)]
    assert after == [count + 3 for count in before]


def test_a_review_that_ran_on_while_its_branch_was_left_does_not_run_for_good(
    two_branches,
):
    daemon, branch = two_branches
    store = daemon.store
    store.add_step(step_id="r-1", frame_id=daemon.frame_id, kind="review")
    assert _cards(daemon) == [("running", None)]

    code, body = daemon.open(branch)
    assert code == 200, body
    store.update_step("r-1", status="done", output={"verdict": "pass"})
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert _cards(daemon) == [("error", "unavailable")]
    card = next(row for row in store.list_steps(daemon.frame_id))
    assert card["output"]["reason"] == "saved_before_end"

    # One that ends only now has its result on the card.
    store.update_step("r-1", status="done", output={"verdict": "pass"})
    _there_and_back(daemon, branch)
    assert _cards(daemon) == [("done", "pass")]


def test_a_clock_that_was_set_back_does_not_bring_an_older_version_back(
    daemon, monkeypatch
):
    versions = daemon.store._artifacts
    now = versions._clock_ms

    def an_hour_ahead(do, *args):
        with monkeypatch.context() as patch:
            patch.setattr(versions, "_clock_ms", lambda: now() + 3_600_000)
            do(*args)

    an_hour_ahead(daemon.upload, "mine.txt", "first\n")
    daemon.upload("mine.txt", "second\n")
    branch = daemon.fork()
    for opened in (branch, daemon.frame_id):
        code, body = daemon.open(opened)
        assert code == 200, body
        assert daemon.listed() == daemon.on_disk(opened) == {"mine.txt": "second\n"}

    # Nor do two that arrive while the person is on the other branch.
    old = daemon.runner._state(daemon.frame_id, PROJECT)
    code, body = daemon.open(branch)
    assert code == 200, body
    an_hour_ahead(_collect, daemon, old, "out.txt", "third\n")
    _collect(daemon, old, "out.txt", "fourth\n")
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert daemon.listed() == {"mine.txt": "second\n", "out.txt": "fourth\n"}


# variables --------------------------------------------------------------------
def _namespace(body):
    namespace = body["dimensions"]["namespace"]
    return body["status"], namespace["applied"]


def test_variables_come_back_when_nothing_they_were_read_from_changed(daemon):
    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    for _ in range(2):
        for opened in (branch, daemon.frame_id):
            code, body = daemon.open(opened)
            assert code == 200, body
            assert _namespace(body) == ("active", True), body
            assert daemon.cell("print(x)")["stdout"].strip() == "42"


def _run_for_long(daemon):
    """A Cell that has begun, and that does not end by itself."""

    begun = daemon.workspace() / "begun"
    code = f"import time\nopen({begun.name!r}, 'w').close()\nx = time.sleep(600)\n"
    accepted = daemon.ok(
        "POST",
        f"/frames/{daemon.frame_id}/kernel/execute",
        {"language": "python", "code": code},
    )
    deadline = time.monotonic() + 30
    while not begun.exists():
        assert time.monotonic() < deadline, "the Cell never ran"
        time.sleep(0.02)
    begun.unlink()
    return daemon.runner._jobs[accepted["job_id"]]


def _kernel(daemon):
    state = daemon.runner._state(daemon.frame_id, PROJECT)
    return state.kernels.lease("python").kernel


@pytest.mark.parametrize("way", ["is killed", "is stopped"])
def test_a_cell_that_ended_with_the_app_does_not_cost_the_variables(
    tmp_path, monkeypatch, way
):
    """Its kernel ended with it, so nothing that it did is in a variable."""

    home, as_it_was = tmp_path / "home", tmp_path / "as-it-was"
    home.mkdir()
    daemon = _Daemon(home)
    try:
        daemon.upload("mine.txt", "one\n")
        daemon.cell("x = 41 + 1\n")
        branch = daemon.fork()
        _run_for_long(daemon)
        if way == "is killed":
            shutil.copytree(home, as_it_was, symlinks=True)
    finally:
        daemon.close()
    if way == "is killed":
        # What the app leaves behind when it has no time to stop.
        shutil.rmtree(home)
        as_it_was.rename(home)

    monkeypatch.setattr(gateway_mod, "PROCESS_INSTANCE_ID", "the next one")
    daemon = _Daemon(home, daemon.frame_id)
    try:
        cells = daemon.store.list_cells(daemon.frame_id)
        assert [bool(cell["interrupted"]) for cell in cells] == [False, True]
        body = _there_and_back(daemon, branch)
        assert _namespace(body) == ("active", True), body
        assert daemon.cell("print(x)")["stdout"].strip() == "42"
    finally:
        daemon.close()


@pytest.mark.parametrize("way", ["is stopped", "dies"])
def test_a_cell_that_ended_with_its_kernel_does_not_cost_the_variables(daemon, way):
    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    job = _run_for_long(daemon)
    if way == "is stopped":
        daemon.ok("POST", f"/frames/{daemon.frame_id}/kernel/stop", {})
    else:
        os.kill(_kernel(daemon).pid, signal.SIGKILL)
    job.wait_result()

    for _ in range(2):
        body = _there_and_back(daemon, branch)
        assert _namespace(body) == ("active", True), body
        assert daemon.cell("print(x)")["stdout"].strip() == "42"


@pytest.mark.parametrize("way", ["stopped", "deleted"])
def test_a_kernel_ends_that_was_stopped_though_its_node_is_not_given_back(
    daemon, monkeypatch, way
):
    """The Cell is on record as one that ended with its kernel. That one went on
    with what the Cell had done, and an older value came back as the last one."""

    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    job = _run_for_long(daemon)
    kernel = _kernel(daemon)

    def refuse(*_args, **_more):
        raise sqlite3.OperationalError("database or disk is full")

    leases = type(daemon.store.leases)
    with monkeypatch.context() as patch:
        nodes = SimpleNamespace(release=refuse)
        patch.setattr(daemon.runner, "compute_sessions", nodes)
        patch.setattr(leases, "workload_for_session", lambda *_args: "w-1")
        if way == "stopped":
            stop = f"/frames/{daemon.frame_id}/kernel/stop"
            assert daemon.request("POST", stop, {})[0] == 500
        else:
            assert daemon.request("DELETE", f"/frames/{daemon.frame_id}")[0] == 500
    job.wait_result()

    assert not kernel.is_alive()
    body = _there_and_back(daemon, branch)
    assert _namespace(body) == ("active", True), body
    assert daemon.cell("print(x)")["stdout"].strip() == "42"


def test_a_cell_that_ends_with_the_error_of_a_script_changed_the_variables(daemon):
    """It was taken for one that never compiled, and `x` came back as 1."""

    daemon.cell("x = 1\n")
    branch = daemon.fork()
    cell = daemon.cell(
        "import sys\nx = 2\nsys.exit('job.py failed\\nSyntaxError: invalid syntax')"
    )
    assert "\nSyntaxError" in cell["error"]
    assert _namespace(_there_and_back(daemon, branch)) == ("partial", False)


def test_ordinary_cells_do_not_cost_the_variables(daemon):
    """Each of them alone kept every variable from coming back."""

    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    for code in (
        "y = (1",
        "tmp = 1\na = tmp\ndel tmp",
        "b = 0\nfor v in [1, 2]:\n    b += v\ndel v",
        "n: int\nc = 3",
        "try:\n    d = int('a')\nexcept ValueError as e:\n    d = str(e)",
        "def f(p):\n    match p:\n        case [u, w]:\n            return u + w\ng = f([1, 2])",
        "h = [i2 for i in range(3) if (i2 := i * 2)]",
        # The names here may be there afterwards, or not, or be those from before.
        "k = any((big := i) > 3 for i in [])",
        "match ['go', 1]:\n    case ['turn', angle]:\n        k = angle",
        "a2 = 1\nif a2 > 5:\n    del a2",
        "a2 = 2\nif a2 < 5:\n    del a2",
        "for e in [1, 2]:\n    k = e",
        "try:\n    k = int('a')\nexcept ValueError as e:\n    k = str(e)",
    ):
        daemon.cell(code)
    names = "print(sorted(name for name in dir() if not name.startswith('_')), x)"
    left = daemon.cell(names)["stdout"]
    body = _there_and_back(daemon, branch)
    assert _namespace(body) == ("active", True), body
    assert daemon.cell(names)["stdout"] == left
    assert left.endswith("] 42\n")


def test_a_cell_that_was_interrupted_may_have_changed_the_variables(daemon):
    """That kernel went on, so nobody knows what they were."""

    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    job = _run_for_long(daemon)
    _kernel(daemon).interrupt()
    assert job.wait_result()["cell"]["error"] == "Interrupted"
    assert _namespace(_there_and_back(daemon, branch)) == ("partial", False)


def test_variables_come_back_when_another_program_changed_the_folder(two_branches):
    """An editor or a sync tool, while the person was on the other branch."""

    daemon, _ = two_branches
    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()
    code, body = daemon.open(branch)
    assert code == 200, body
    (daemon.workspace() / "mine.txt").write_text("edited\n", encoding="utf-8")
    (daemon.workspace() / "other.txt").unlink()

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    workspace = body["dimensions"]["workspace"]
    assert (workspace["changed_count"], workspace["missing_count"]) == (1, 1)
    assert _namespace(body) == ("active", True), body
    assert daemon.cell("print(x)")["stdout"].strip() == "42"
    assert daemon.on_disk() == {"mine.txt": "edited\n"}


def test_a_rename_costs_neither_branch_its_variables(two_branches):
    """A file has one name in all branches, and moves in the folder of one."""

    daemon, _ = two_branches
    daemon.cell("x = 41 + 1\n")
    branch = daemon.fork()

    def opened(branch_id):
        code, body = daemon.open(branch_id)
        assert code == 200, body
        assert _namespace(body) == ("active", True), body
        assert daemon.cell("print(x)")["stdout"].strip() == "42"

    _rename(daemon)
    opened(branch)
    assert daemon.on_disk(branch) == {"mine.txt": "one\n", "other.txt": "other\n"}
    _rename(daemon, "other.txt", "another.txt")
    opened(daemon.frame_id)
    opened(branch)
    assert set(daemon.listed()) == {"renamed.txt", "another.txt"}


def test_a_variable_read_from_a_file_that_changed_is_not_made_up(daemon):
    """A replay would read the new file: the variable had another value."""

    pytest.importorskip("pandas")
    for name in ("edited.csv", "renamed.csv", "deleted.csv", "lost.csv"):
        daemon.upload(name, "v\n1\n2\n3\n")
    daemon.cell("apart = 1\n")
    cell = daemon.cell(
        "import pandas as pd\n"
        "total = int(pd.read_csv('edited.csv')['v'].sum())\n"
        "total += int(pd.read_csv('renamed.csv')['v'].sum())\n"
        "total += int(pd.read_csv('deleted.csv')['v'].sum())\n"
        "total += int(pd.read_csv('lost.csv')['v'].sum())\n"
    )
    assert cell["error"] in (None, ""), cell
    branch = daemon.fork()
    daemon.ok(
        "POST",
        f"/artifacts/{daemon.artifact_id('edited.csv')}/edit",
        {"content": "v\n10\n20\n30\n"},
    )
    _rename(daemon, "renamed.csv", "new.csv")
    daemon.ok("DELETE", f"/artifacts/{daemon.artifact_id('deleted.csv')}")

    code, body = daemon.open(branch)
    assert code == 200, body
    assert _namespace(body) == ("active", True), body
    assert daemon.cell("print(total)")["stdout"].strip() == "24"
    # Listed, and taken away by another program.
    (daemon.workspace() / "lost.csv").unlink()

    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert _namespace(body) == ("partial", False), body
    skipped = [
        issue
        for issue in body["dimensions"]["namespace"]["issues"]
        if issue["type"] == "non_replayable"
    ]
    names = ["deleted.csv", "edited.csv", "lost.csv", "renamed.csv"]
    assert [sorted(issue["files"]) for issue in skipped] == [names], body
    # The new kernel has no variable at all, and each is named.
    lost = [
        issue["names"]
        for issue in body["dimensions"]["namespace"]["issues"]
        if issue["type"] == "missing_symbols"
    ]
    assert lost == [["apart", "pd", "total"]], body
    after = daemon.cell("print([n for n in ('apart', 'total') if n in globals()])")
    assert after["stdout"].strip() == "[]"


def test_nor_is_one_that_a_cell_made_because_a_file_was_not_there(daemon):
    (daemon.workspace() / "helper.py").write_text(
        "def load(name):\n"
        "    try:\n        return open(name).read()\n"
        "    except FileNotFoundError:\n        return 'no such file'\n",
        encoding="utf-8",
    )
    cell = daemon.cell("import helper\nfound = helper.load('later.txt')\n")
    assert cell["error"] in (None, ""), cell
    branch = daemon.fork()
    assert _namespace(_there_and_back(daemon, branch)) == ("active", True)

    daemon.upload("later.txt", "made since")
    body = _there_and_back(daemon, branch)
    assert _namespace(body) == ("partial", False), body
    issues = body["dimensions"]["namespace"]["issues"]
    assert [issue.get("files") or issue.get("names") for issue in issues] == [
        ["later.txt"],
        ["found", "helper"],
    ]


def _restored(daemon):
    """The person stops the kernel, and asks for the last checkpoint."""

    daemon.ok("POST", f"/frames/{daemon.frame_id}/kernel/stop", {})
    path = f"/frames/{daemon.frame_id}/recovery/actions/restore"
    body = daemon.request("POST", path, {})[1]
    issues = [issue for row in body["results"] for issue in row["issues"]]
    return {"status": body["status"], "issues": issues}


def _aged(folder, *names):
    """Each of these files is older than the next one."""

    for age, name in enumerate(reversed(names), start=1):
        then = time.time() - 1000 * age
        os.utime(folder / name, (then, then))


@pytest.fixture
def runs(daemon):
    """A module of the session's own, and two files that it can choose from."""

    (daemon.workspace() / "tools.py").write_text(
        "import functools, glob, os\n"
        "def newest(names):\n    return max(glob.glob(names), key=os.path.getmtime)\n"
        "def read(name):\n    return open(name).read()\n"
        "keep = functools.cache(read)\n",
        encoding="utf-8",
    )
    for name in ("run_a.csv", "run_b.csv"):
        daemon.upload(name, f"{name} as it was")
    _aged(daemon.workspace(), "run_a.csv", "run_b.csv")
    return daemon


def _value(daemon):
    """The variable that a test looks at, and None when it is not there."""

    return daemon.cell("print(globals().get('value'))")["stdout"].strip()


@pytest.mark.parametrize("way", ["a switch", "a restore"])
@pytest.mark.parametrize(
    "code",
    [
        "value = tools.read(tools.newest('run_*.csv'))",
        "import glob\nvalue = [tools.read(name) for name in glob.glob('run_*.csv')]",
    ],
    ids=["the newest file", "every file"],
)
def test_nor_is_one_from_a_file_that_the_cell_would_open_only_now(runs, code, way):
    """Nothing that the Cell opened then has changed."""

    cell = runs.cell(f"import tools\n{code}\n")
    assert cell["error"] in (None, ""), cell
    left = _value(runs)
    branch = runs.fork()

    def back():
        if way == "a restore":
            return _restored(runs)
        return _there_and_back(runs, branch)["dimensions"]["namespace"]

    assert back()["status"] == "active"
    assert _value(runs) == left

    runs.upload("run_c.csv", "made since")
    body = back()
    assert body["status"] == "partial", _value(runs)
    skipped, missing = body["issues"]
    assert (skipped["type"], skipped["files"]) == ("non_replayable", ["run_c.csv"])
    assert "value" in missing["names"]
    assert _value(runs) == "None"


@pytest.mark.parametrize("first", ["", "first = tools.read('run_a.csv')\n"])
def test_nor_when_a_new_branch_has_other_times(runs, first):
    """No file was changed. A new branch has copies, and another one is the newest."""

    code = f"import tools\n{first}value = tools.read(tools.newest('run_*.csv'))\n"
    assert runs.cell(code)["error"] in (None, "")
    branch = runs.fork()
    _aged(runs.workspace(branch), "run_b.csv", "run_a.csv")

    body = runs.open(branch)[1]
    assert _namespace(body) == ("partial", False), _value(runs)
    skipped = body["dimensions"]["namespace"]["issues"][0]
    assert "run_b.csv" in skipped["reason"], skipped
    # That file is as it was, so the page must not say that it was changed.
    assert "files" not in skipped
    assert _value(runs) == "None"

    assert _namespace(runs.open(runs.frame_id)[1]) == ("active", True)
    assert _value(runs) == "run_b.csv as it was"


def test_nor_is_one_from_the_folder_of_another_branch(runs):
    """A full path leads there also when the Cell runs on the new branch."""

    path = str(runs.workspace() / "run_a.csv")
    runs.cell(f"import tools\nvalue = tools.read({path!r})\n")
    branch = runs.fork()
    runs.upload("run_a.csv", "made since")

    assert _namespace(runs.open(branch)[1]) == ("partial", False), _value(runs)
    assert _value(runs) == "None"


def test_nor_when_a_link_leads_to_another_file(runs):
    latest = runs.workspace() / "latest.csv"
    latest.symlink_to("run_a.csv")
    code = "value = tools.read('latest.csv') + tools.read('run_b.csv')"
    runs.cell(f"import tools\n{code}\n")
    branch = runs.fork()
    # A new branch has no links. The Cell itself says so there.
    failed = runs.open(branch)[1]["dimensions"]["namespace"]["issues"][0]
    assert failed["type"] == "replay_failed", failed
    assert "latest.csv" in failed["error"]
    assert _namespace(runs.open(runs.frame_id)[1]) == ("active", True)

    latest.unlink()
    latest.symlink_to("run_b.csv")
    body = _there_and_back(runs, branch)
    assert _namespace(body) == ("partial", False), _value(runs)


def test_nor_is_one_from_a_file_that_is_in_no_checkpoint(runs, monkeypatch):
    """The one before a restore can fail, and a file can come after it."""

    def disk_full(*_args, **_kwargs):
        raise OSError("no space left on device")

    runs.cell("import glob, tools\n")
    code = "value = [tools.read(name) for name in glob.glob('late_*')]\n"
    assert (runs.cell(code)["files_read"], _value(runs)) == ([], "[]")
    (runs.workspace() / "late_1.csv").write_text("made since", encoding="utf-8")
    with monkeypatch.context() as patched:
        branching = runs.runner.session_domain.branching
        patched.setattr(branching, "create_checkpoint", disk_full)
        restored = _restored(runs)
    assert restored["status"] == "partial", _value(runs)
    assert restored["issues"][0]["files"] == ["late_1.csv"], restored


@pytest.mark.parametrize("before", ["only prints", "is in the kernel before"])
def test_a_file_that_a_module_keeps_costs_no_variable(runs, before):
    """Another Cell opened it then than the one that opens it when they run again."""

    module = runs.workspace() / "tools.py"
    code = module.read_text(encoding="utf-8")
    module.write_text(f"import more\n{code}", encoding="utf-8")
    (runs.workspace() / "more.py").write_text("K = 1\n", encoding="utf-8")
    opened = []
    if before == "only prints":  # Such a Cell is not run again.
        for code in (
            "import tools",
            "print(tools.keep('run_a.csv'))",
            "value = tools.keep('run_a.csv')",
        ):
            opened.append(runs.cell(code)["files_read"])
        assert opened[1:] == [["run_a.csv"], []]
    else:  # Both are run again, in one kernel.
        code = "import tools\nvalue = tools.keep('run_a.csv')"
        opened.append(runs.cell(f"{code}\n")["files_read"])
        runs.ok("POST", f"/frames/{runs.frame_id}/kernel/stop", {})
        opened.append(runs.cell(f"{code} + ''\n")["files_read"])
        assert opened[0][-1:] == opened[1][-1:] == ["run_a.csv"]
    branch = runs.fork()
    # The new branch has no compiled modules, and the other one does.
    for body in (runs.open(branch)[1], runs.open(runs.frame_id)[1]):
        assert _namespace(body) == ("active", True), body
        assert _value(runs) == "run_a.csv as it was"


def test_nor_does_one_that_a_helper_keeps_a_copy_of(runs):
    with (runs.workspace() / "tools.py").open("a", encoding="utf-8") as module:
        module.write(
            "def load(name):\n"
            "    kept = '.kept/' + name\n"
            "    if os.path.exists(kept):\n        return read(kept)\n"
            "    os.makedirs('.kept', exist_ok=True)\n"
            "    open(kept, 'w').write(read(name))\n"
            "    return read(name)\n"
        )
    cell = runs.cell("import tools\nvalue = tools.load('run_a.csv')\n")
    assert (cell["files_read"][-1:], cell["files_written"]) == (["run_a.csv"], [])
    branch = runs.fork()
    for body in (runs.open(branch)[1], runs.open(runs.frame_id)[1]):
        assert _namespace(body) == ("active", True), body
        assert _value(runs) == "run_a.csv as it was"


def test_nor_is_one_read_from_a_file_that_no_snapshot_holds(daemon, monkeypatch):
    pytest.importorskip("pandas")
    monkeypatch.setattr(daemon.runner.session_domain.cas, "max_file_bytes", 10)
    daemon.upload("big.csv", "v\n100\n200\n300\n")
    daemon.cell("import pandas as pd\ntotal = int(pd.read_csv('big.csv')['v'].sum())\n")
    branch = daemon.fork()

    def there_and_back():
        assert daemon.open(branch)[0] == 200
        code, body = daemon.open(daemon.frame_id)
        assert code == 200, body
        after = daemon.cell("print(globals().get('total', 'not there'))")
        return body["dimensions"]["namespace"], after["stdout"].strip()

    assert there_and_back()[1] == "600"
    # Another program changed it, and nothing on record says so.
    path = daemon.workspace() / "big.csv"
    before = path.read_bytes()
    path.write_text("v\n1000\n2000\n3000\n", encoding="utf-8")
    assert there_and_back()[1] == "not there"
    path.write_bytes(before)
    assert there_and_back()[1] == "600"
    # The person replaced it on the page.
    daemon.upload("big.csv", "v\n10\n20\n30\n40\n")
    namespace, total = there_and_back()
    assert total == "not there"
    assert [issue.get("files") for issue in namespace["issues"]][0] == ["big.csv"]


COMPOSED = unicodedata.normalize("NFC", "r\u00e9sum\u00e9.csv")
DECOMPOSED = unicodedata.normalize("NFD", COMPOSED)


def test_nor_is_one_read_under_another_spelling_of_the_name(daemon):
    """A Mac opens a file also in another case or Unicode form of its name."""

    pytest.importorskip("pandas")
    names = {"Data.csv": "data.csv", COMPOSED: DECOMPOSED}
    for name in names:
        daemon.upload(name, "v\n1\n2\n3\n")
    if not all((daemon.workspace() / used).exists() for used in names.values()):
        pytest.skip("this file system tells the two spellings apart")
    daemon.cell(
        "import pandas as pd\n"
        f"total = sum(int(pd.read_csv(name)['v'].sum()) for name in {[*names.values()]!r})\n"
    )
    branch = daemon.fork()
    for name in names:
        (daemon.workspace() / name).write_text("v\n10\n20\n30\n", encoding="utf-8")

    assert daemon.open(branch)[0] == 200
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert _namespace(body) == ("partial", False), body
    files = [issue.get("files") for issue in body["dimensions"]["namespace"]["issues"]]
    assert sorted(names.values()) in [sorted(listed or ()) for listed in files], body
    after = daemon.cell("print(globals().get('total', 'not there'))")
    assert after["stdout"].strip() == "not there"


@pytest.mark.parametrize("exact", [False, True], ids=["here", "as on Linux"])
def test_a_file_renamed_in_another_case_only(daemon, monkeypatch, exact):
    """On Linux the Cell does not find its file any more. It was run again without
    it, and what it made of that was taken for the variable."""

    pytest.importorskip("pandas")
    daemon.upload("data.csv", "v\n1\n2\n3\n")
    daemon.cell(
        "import pandas as pd\n"
        "try:\n    df = pd.read_csv('data.csv')\n"
        "except FileNotFoundError:\n    df = pd.DataFrame({'v': []})\n"
        "total = int(df['v'].sum())\n"
    )
    branch = daemon.fork()
    (daemon.workspace() / "data.csv").rename(daemon.workspace() / "Data.csv")
    found = (daemon.workspace() / "data.csv").exists() and not exact
    if exact:
        monkeypatch.setattr(recovery_runtime, "_spelling", lambda folder: str)

    assert daemon.open(branch)[0] == 200
    code, body = daemon.open(daemon.frame_id)
    assert code == 200, body
    assert _namespace(body) == (("active", True) if found else ("partial", False))
    after = daemon.cell("print(globals().get('total', 'not there'))")
    assert after["stdout"].strip() == ("6" if found else "not there")


def test_a_folder_tells_which_names_open_one_file(tmp_path):
    spelling = _spelling(tmp_path)
    for written, used in (("Data.csv", "data.csv"), (COMPOSED, DECOMPOSED)):
        (tmp_path / written).write_text("v\n1\n", encoding="utf-8")
        assert (spelling(written) == spelling(used)) is (tmp_path / used).exists()
        assert spelling(written) != spelling("other.csv")


def test_a_file_is_found_under_the_spelling_that_a_cell_used():
    def on_a_mac(name):
        return unicodedata.normalize("NFC", name).casefold()

    files = _RecordedFiles(
        {
            "Data.csv": "one",
            f"in/{COMPOSED}": "two",
            "Big.csv": None,
            "a": "3",
            "A": "4",
        },
        on_a_mac,
        lambda _name: False,
    )

    assert files.get("Data.csv") == files.get("DATA.csv") == "one"
    assert files.get(f"in/{DECOMPOSED}") == "two"
    assert files.get("big.csv", "gone") is None
    assert files.get("other.csv", "gone") == "gone"
    # Two files that differ in nothing else: each has its own name.
    assert (files.get("a"), files.get("A")) == ("3", "4")
    twins = {"Twin.csv": "one", "twin.csv": "two"}
    twins = _RecordedFiles(twins, on_a_mac, lambda _name: False)
    assert twins.get("TWIN.csv", "gone") == "gone"


def test_a_file_that_came_or_went_is_another_one():
    def recorded(**files):
        named = {f"{name}.csv": digest for name, digest in files.items()}
        return _RecordedFiles(named, str, lambda name: name == "left_out.csv")

    then = recorded(same="1", edited="1", gone="1", grown="1", large=None)
    now = recorded(same="1", edited="2", new="3", grown=None, large=None, left_out="4")

    names = ["same", "edited", "gone", "new", "never", "grown", "large", "left_out"]
    another = [name for name in names if then.is_another_in(now, f"{name}.csv")]
    assert another == ["edited", "gone", "new"]
    assert recorded().is_another_in(recorded(new=None), "new.csv")


def test_which_files_a_cell_opened_otherwise():
    def otherwise(then, now, loaded=()):
        return _opened_otherwise(then, now, set(loaded), str.casefold)

    assert otherwise(["a", "b"], ["b", "a"]) == []
    assert otherwise(["a"], ["A"]) == []
    assert otherwise(["a", "b"], ["a", "c"]) == ["c", "b"]
    # The file that a module kept is not opened again.
    assert otherwise(["a", "B"], ["a"], loaded=["b"]) == []
    # What it would have to be told from is not on record, or not all of it.
    assert otherwise([], ["a"]) == []
    many = [f"{number}.csv" for number in range(256)]
    assert otherwise(many, ["a"]) == []
    assert otherwise(many[1:], many) == ["0.csv"]
    # Which Cell loads a module, and whether it is compiled, does not count.
    code = ["tools.py", "__pycache__/tools.cpython-314.pyc", "in/.venv/lib/a.json"]
    assert otherwise(["a", *code], ["a"]) == otherwise(["a"], [*code, "a"]) == []
    assert otherwise(["a"], code) == ["a"]
    # A helper opens the copy that it keeps, or makes it anew.
    assert otherwise(["a"], [".kept/a"]) == otherwise([".kept/a"], ["a"]) == []
    assert otherwise(["a", ".kept/a"], ["a"]) == otherwise(["a"], ["a", ".list"]) == []
    # That does not explain why it opened another file as well.
    assert otherwise(["a"], [".list", "b"]) == otherwise([".list", "b"], ["a"]) == ["b"]


def test_what_a_snapshot_left_out_is_not_taken_to_be_gone(tmp_path):
    """Such a file is asked for in the folder itself."""

    folder = tmp_path / "files"
    for name, lines in (("small.csv", 1), ("big.csv", 9), ("node_modules/in.csv", 1)):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("v\n" * lines, encoding="utf-8")
    left_out = _left_out(
        WorkspaceCAS(tmp_path / "cas", max_file_bytes=10).capture(folder)
    )

    assert left_out("big.csv")
    assert left_out("node_modules/in.csv")
    assert not left_out("small.csv")
    assert not left_out("never/was/there.csv")
    # A snapshot that cannot be read says nothing of any file.
    assert _left_out({})("small.csv")


def test_variables_that_did_not_come_back_are_said_to_be_missing_every_time(daemon):
    daemon.cell("x = 1\n")
    daemon.cell("y = open('mine.txt', 'w').write('one')\n")
    branch = daemon.fork()
    for visit in range(1, 3):
        for opened in (branch, daemon.frame_id):
            code, body = daemon.open(opened)
            assert code == 200, body
            assert _namespace(body) == ("partial", False), (visit, opened, body)
    # "Restart kernel and restore", on a branch that never had a kernel.
    assert daemon.open(branch)[0] == 200
    restored = daemon.runner.execute_recovery_action(
        daemon.frame_id, PROJECT, "restore", branch_id=branch
    )
    assert restored["status"] == "partial", restored


def _restarted(daemon):
    daemon.close()
    return _Daemon(daemon.cfg.data_dir, daemon.frame_id)


def _restore(daemon):
    return daemon.request(
        "POST", f"/frames/{daemon.frame_id}/recovery/actions/restore", {}
    )


@pytest.mark.parametrize("change", ["came", "was edited", "was renamed", "was deleted"])
def test_a_restore_goes_on_when_a_file_changed_after_the_last_cell(tmp_path, change):
    """No checkpoint had what a person did after the last Cell: the restore after a
    restart took it for a conflict, answered 409 and named no variable."""

    daemon = _Daemon(tmp_path)
    try:
        daemon.upload("mine.txt", "one\n")
        daemon.cell("x = 41 + 1\n")
        if change == "came":
            daemon.upload("late.txt", "two\n")
        elif change == "was edited":
            _edit(daemon)
        elif change == "was renamed":
            _rename(daemon)
        else:
            daemon.ok("DELETE", f"/artifacts/{daemon.artifact_id('mine.txt')}")
        left = daemon.on_disk()
        daemon = _restarted(daemon)
        code, restored = _restore(daemon)
        assert (code, restored.get("status")) == (200, "active"), restored
        assert daemon.on_disk() == left
        assert daemon.cell("print(x)")["stdout"].strip() == "42"
    finally:
        daemon.close()


def test_a_restore_names_what_was_read_from_a_file_that_changed(tmp_path):
    pytest.importorskip("pandas")
    daemon = _Daemon(tmp_path)
    try:
        daemon.upload("mine.txt", "v\n1\n")
        daemon.cell("import pandas as pd\nt = pd.read_csv('mine.txt')['v'].sum()\n")
        _edit(daemon)
        daemon = _restarted(daemon)
        code, restored = _restore(daemon)
        assert (code, restored["status"]) == (409, "partial"), restored
        read, lost = restored["results"][0]["issues"]
        assert read["files"] == ["mine.txt"], restored
        assert lost["names"] == ["pd", "t"], restored
    finally:
        daemon.close()


def test_a_restore_does_not_take_half_a_revert_for_the_branch(daemon):
    daemon.upload("mine.txt", "one\n")
    daemon.cell("x = 1\n")
    head = daemon.store.get_session_branch(daemon.frame_id)["head_checkpoint_id"]
    # What a revert leaves that could neither go on nor be taken back.
    daemon.store.set_setting(
        revert_recovery_setting_key(daemon.frame_id), json.dumps({"operation_id": "o"})
    )
    (daemon.workspace() / "mine.txt").write_text("half\n", encoding="utf-8")
    assert _restore(daemon)[0] == 409
    branch = daemon.store.get_session_branch(daemon.frame_id)
    assert branch["head_checkpoint_id"] == head
    assert daemon.store.get_setting(revert_recovery_setting_key(daemon.frame_id))


def test_an_environment_chosen_where_no_kernel_runs_stays_chosen(daemon):
    daemon.cell("y = open('mine.txt', 'w').write('one')\n")
    branch = daemon.fork()
    code, body = daemon.open(branch)
    assert code == 200, body
    assert _namespace(body) == ("partial", False), "the branch has no kernel"
    # What choosing another one on the page stores.
    daemon.store.update_frame(daemon.frame_id, runtime_env="another")

    for opened, environment in ((daemon.frame_id, "base"), (branch, "another")):
        code, body = daemon.open(opened)
        assert code == 200, body
        frame = daemon.store.get_frame(daemon.frame_id)
        assert frame["runtime_env"] == environment
