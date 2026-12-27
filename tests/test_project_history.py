"""Portable project history is bounded, inert, immutable and retained on delete."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import threading
import time
from pathlib import Path

import pytest

from openai4s import project_history as history
from openai4s.config import Config
from openai4s.project_history import ProjectHistoryService
from openai4s.server.session_domain import SessionDomainService
from openai4s.store import get_store


def _setup(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    cfg = Config(data_dir=tmp_path / "daemon")
    store = get_store(cfg.db_path)
    project = store.create_project(
        name="Research",
        description="Data",
        context="Keep units",
        folder_path=str(source.resolve()),
    )
    pid = project["project_id"]
    sid = store.new_frame(
        project_id=pid, kind="turn", name="An experiment", model="model-example"
    )
    workspace = cfg.data_dir / "agent-workspaces" / sid
    workspace.mkdir(parents=True)
    store.add_message(root_frame_id=sid, role="user", content="Analyze the data")
    store.add_message(root_frame_id=sid, role="assistant", content="The mean is 4.")
    store.log_cell(
        frame_id=sid,
        root_frame_id=sid,
        project_id=pid,
        code="print(4)",
        result={"id": "cell-example", "stdout": "4\n", "stderr": ""},
    )
    (workspace / "result.csv").write_text("value\n3\n5\n")
    return source, cfg, store, pid, sid, workspace, ProjectHistoryService(store, cfg)


def test_archive_records_real_text_code_files_settings_and_secure_modes(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    store.set_setting("llm_api_key", "not-an-exportable-value")
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    snapshot = service.read_session(pid, sid)
    assert snapshot["state"] == "ready", snapshot
    assert [row["content"] for row in snapshot["messages"]] == [
        "Analyze the data",
        "The mean is 4.",
    ]
    assert snapshot["cells"][0]["code"] == "print(4)"
    assert snapshot["cells"][0]["stdout"] == "4\n"
    assert snapshot["settings"]["project"]["context"] == "Keep units"
    assert snapshot["settings"]["session"]["model"] == "model-example"
    assert snapshot["read_only"] is snapshot["untrusted"] is True
    assert "llm_api_key" not in json.dumps(snapshot)
    archived = service.read_file(
        pid, sid, result["revision_id"], "workspace/result.csv"
    )
    assert archived["data"] == (workspace / "result.csv").read_bytes()
    assert (
        snapshot["files"][0]["sha256"] == hashlib.sha256(archived["data"]).hexdigest()
    )
    assert (source / ".openai4s" / ".gitignore").read_text() == "*\n"
    assert stat.S_IMODE((source / ".openai4s").stat().st_mode) == 0o700
    assert stat.S_IMODE((source / ".openai4s/settings.json").stat().st_mode) == 0o600
    assert service.status(pid)["last_saved_at"] == result["last_saved_at"]
    assert service.list_sessions(pid)["sessions"][0]["message_count"] == 2


def test_changed_files_and_messages_create_revisions_with_shared_objects(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    first = service.sync_session(sid)
    unchanged = service.sync_session(sid)
    assert unchanged["state"] == "unchanged", unchanged
    assert unchanged["revision_id"] == first["revision_id"]
    store.add_message(root_frame_id=sid, role="user", content="Repeat")
    second = service.sync_session(sid)
    assert second["revision_id"] != first["revision_id"]

    def file_objects(saved):
        files = service.read_session(pid, sid, saved["revision_id"])["files"]
        return {row["sha256"] for row in files}

    assert file_objects(second) == file_objects(first)
    (workspace / "result.csv").write_text("value\n9\n")
    third = service.sync_session(sid)
    assert third["revision_id"] != second["revision_id"]
    assert len(file_objects(first) | file_objects(third)) == 2
    old = service.read_file(pid, sid, first["revision_id"], "workspace/result.csv")
    new = service.read_file(pid, sid, third["revision_id"], "workspace/result.csv")
    assert old["data"] == b"value\n3\n5\n" and new["data"] == b"value\n9\n"
    assert len(service.read_session(pid, sid)["revisions"]) == 3


def _archive_files(source):
    return {
        str(path.relative_to(source)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in (source / ".openai4s").rglob("*")
        if path.is_file()
    }


def test_unchanged_session_writes_nothing_even_when_its_frame_moves(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    first = service.sync_session(sid)
    assert first["state"] == "saved", first
    before = _archive_files(source)
    stamp = store.get_frame(sid)["updated_at"]
    time.sleep(0.005)
    # A status change bumps the frame's updated_at; nothing archived moved.
    store.update_frame(sid, status="done")
    assert store.get_frame(sid)["updated_at"] != stamp
    again = service.sync_session(sid)
    assert again["state"] == "unchanged", again
    assert again["revision_id"] == first["revision_id"]
    assert _archive_files(source) == before
    assert len(service.read_session(pid, sid)["revisions"]) == 1


def test_long_session_archive_grows_linearly(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    session = source / ".openai4s/sessions" / sid

    def archived():
        return sum(
            path.stat().st_size
            for path in (source / ".openai4s").rglob("*")
            if path.is_file()
        )

    sizes = []
    for turn in range(80):
        store.add_message(
            root_frame_id=sid, role="user", content=f"Question {turn}: " + "q" * 300
        )
        store.add_message(
            root_frame_id=sid, role="assistant", content=f"Answer {turn}: " + "a" * 900
        )
        store.log_cell(
            frame_id=sid,
            root_frame_id=sid,
            project_id=pid,
            code=f"value = {turn}",
            result={"id": f"turn-{turn}", "stdout": "o" * 300 + "\n", "stderr": ""},
        )
        assert service.sync_session(sid)["state"] == "saved"
        sizes.append(archived())
    first, last = sizes[19] - sizes[0], sizes[79] - sizes[60]
    conversation = sum(
        (session / name).stat().st_size for name in ("messages.jsonl", "cells.jsonl")
    )
    # A full copy per revision made the last quarter of this session grow
    # about six times faster than the first, to ~70x the conversation; shared
    # chunks keep each quarter's growth about even.
    assert last < 2.5 * first, (first, last)
    assert sizes[-1] < 12 * conversation, (sizes[-1], conversation)
    snapshot = service.read_session(pid, sid)
    assert len(snapshot["messages"]) == 162 and len(snapshot["cells"]) == 81
    assert len(snapshot["revisions"]) == 80


def test_reads_do_not_wait_behind_a_running_save(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    saved = service.sync_session(sid)
    started, release = threading.Event(), threading.Event()
    original = service._snapshot

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_snapshot", slow)
    store.add_message(root_frame_id=sid, role="user", content="slow")
    saver = threading.Thread(target=service.sync_session, args=(sid,))
    saver.start()
    try:
        assert started.wait(5)
        began = time.monotonic()
        assert service.read_session(pid, sid)["revision_id"] == saved["revision_id"]
        assert service.list_sessions(pid)["sessions"][0]["session_id"] == sid
        assert service.status(pid)["enabled"] is True
        assert time.monotonic() - began < 2
    finally:
        release.set()
        saver.join(10)
    assert service.read_session(pid, sid)["messages"][-1]["content"] == "slow"


def test_clean_database_rebind_reads_archive_after_live_project_is_deleted(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    store.delete_project(pid)
    assert (source / ".openai4s/sessions" / sid).is_dir()
    store.close()
    other_cfg = Config(data_dir=tmp_path / "clean-daemon")
    clean = get_store(other_cfg.db_path)
    other_pid = clean.create_project(name="Rebound", folder_path=str(source.resolve()))[
        "project_id"
    ]
    reopened = ProjectHistoryService(clean, other_cfg)
    assert reopened.list_sessions(other_pid)["sessions"][0]["session_id"] == sid
    snapshot = reopened.read_session(other_pid, sid)
    assert snapshot["state"] == "ready" and snapshot["untrusted"] is True
    assert clean.get_frame(sid) is None
    assert (
        reopened.read_file(other_pid, sid, None, "workspace/result.csv")["data"]
        == b"value\n3\n5\n"
    )


@pytest.mark.parametrize(
    "target", [".openai4s", ".openai4s/objects", ".openai4s/sessions"]
)
def test_metadata_directory_symlinks_never_write_outside_project(tmp_path, target):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = source / target
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    result = service.sync_session(sid)
    assert result["state"] == "error", result
    assert list(outside.iterdir()) == []


def test_tampering_and_hardlinks_are_refused_without_replacing_old_revision(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    saved = service.sync_session(sid)
    revision = saved["revision_id"]
    digest = service.read_session(pid, sid)["files"][0]["sha256"]
    object_file = source / ".openai4s/objects" / digest
    object_file.write_text("tampered")
    assert (
        service.read_file(pid, sid, revision, "workspace/result.csv")["state"]
        == "error"
    )
    assert service.sync_session(sid)["state"] == "error"
    object_file.unlink()
    outside = tmp_path / "hardlinked"
    outside.write_text("preserve")
    os.link(outside, object_file)
    assert service.sync_session(sid)["state"] == "error"
    assert outside.read_text() == "preserve"
    manifest = (
        source / ".openai4s/sessions" / sid / "revisions" / revision / "manifest.json"
    )
    manifest.write_text("{}")
    assert service.read_session(pid, sid)["status"] == 409


def test_secret_links_special_files_and_large_files_have_explicit_omissions(
    tmp_path, monkeypatch
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    (workspace / ".env").write_text("do-not-archive")
    (workspace / "outside-link").symlink_to(tmp_path / "private")
    outside = tmp_path / "private"
    outside.write_text("private")
    os.link(outside, workspace / "hardlink")
    os.mkfifo(workspace / "pipe")
    (workspace / "big.bin").write_bytes(b"a" * 128)
    monkeypatch.setattr(history, "MAX_FILE_BYTES", 64)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    snapshot = service.read_session(pid, sid)
    assert [row["path"] for row in snapshot["files"]] == ["workspace/result.csv"]
    assert len(snapshot["omissions"]) == 5
    assert "secret_path" in {item["reason"] for item in snapshot["omissions"]}


def test_artifact_versions_are_preserved_beside_unregistered_workspace_files(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    for index, content in enumerate((b"first", b"second")):
        snapshot = cfg.data_dir / "artifact-versions" / f"saved-{index}.txt"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(content)
        store.record_cell_artifact(
            path=str(workspace / "report.txt"),
            filename="report.txt",
            content_type="text/plain",
            size_bytes=len(content),
            checksum=hashlib.sha256(content).hexdigest(),
            producing_cell_id=f"cell-{index}",
            frame_id=sid,
            root_frame_id=sid,
            project_id=pid,
            snapshot_path=str(snapshot),
        )
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    files = service.read_session(pid, sid)["files"]
    artifacts = [row for row in files if row["kind"] == "artifact"]
    assert len(artifacts) == 2
    assert {
        service.read_file(pid, sid, None, row["path"])["data"] for row in artifacts
    } == {b"first", b"second"}


def test_read_errors_do_not_change_successful_save_status_and_io_failure_does(
    tmp_path, monkeypatch
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    saved = service.sync_session(sid)
    assert service.read_session(pid, "../escape")["status"] == 400
    assert service.read_session(pid, sid, "0" * 64)["status"] == 404
    assert service.status(pid)["state"] == "saved"
    original = history._Tree.write

    def fail_index(self, path, data, **kwargs):
        if path.endswith("/index.json"):
            raise OSError("simulated disk failure")
        return original(self, path, data, **kwargs)

    monkeypatch.setattr(history._Tree, "write", fail_index)
    store.add_message(root_frame_id=sid, role="user", content="New")
    assert service.sync_session(sid)["state"] == "error"
    assert service.status(pid)["state"] == "error"
    assert service.read_session(pid, sid)["revision_id"] == saved["revision_id"]
    monkeypatch.setattr(history._Tree, "write", original)
    assert service.sync_session(sid)["state"] == "saved"


def test_a_settings_save_reports_a_failure_until_one_succeeds(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)

    def fail(*_args, **_kwargs):
        raise OSError("simulated disk failure")

    with monkeypatch.context() as patch:
        patch.setattr(history._Tree, "write", fail)
        assert service.sync_project(pid)["state"] == "error"
    assert service.status(pid)["state"] == "error"
    assert service.sync_project(pid)["state"] == "saved"
    assert service.status(pid)["state"] == "saved"
    # The database can fail as well, also while the failure is being recorded.
    project = store.get_project(pid)
    answers = [project]
    monkeypatch.setattr(store, "get_project", lambda _pid: answers.pop())
    assert service.sync_project(pid)["state"] == "error"
    assert not answers


def test_unbound_remote_projects_write_nothing_and_manual_project_save_includes_sessions(
    tmp_path,
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    cfg.team_mode = True
    assert service.sync_session(sid)["state"] == "skipped"
    assert not (source / ".openai4s").exists()
    cfg.team_mode = False
    store.update_project(pid, folder_path=None)
    assert service.sync_project(pid)["state"] == "skipped"
    assert not (source / ".openai4s").exists()
    store.update_project(pid, folder_path=str(source.resolve()))
    assert service.sync_project(pid, include_sessions=True)["state"] == "saved"
    assert service.read_session(pid, sid)["state"] == "ready"


def _fork(store, cfg, sid, workspace):
    def selected_workspace(_root, selected):
        path = workspace if selected == sid else cfg.data_dir / "branches" / selected
        path.mkdir(parents=True, exist_ok=True)
        return path

    domain = SessionDomainService(
        store, data_dir=cfg.data_dir, workspace=selected_workspace
    )
    checkpoint = domain.create_checkpoint(sid, reason="branch base")
    branch = domain.fork_branch(sid, from_checkpoint_id=checkpoint["checkpoint_id"])
    return domain, checkpoint, branch


def test_branch_history_preserves_shared_prefix_without_mixing_sibling_tails(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    domain, checkpoint, branch = _fork(store, cfg, sid, workspace)
    child = branch["branch_id"]
    store.add_message(
        root_frame_id=sid, branch_id=sid, role="user", content="root only"
    )
    store.log_cell(
        frame_id=sid,
        root_frame_id=sid,
        project_id=pid,
        code="root_only = 2",
        result={"id": "root-tail", "stdout": "", "stderr": ""},
    )
    store.add_message(
        root_frame_id=sid, branch_id=child, role="user", content="child only"
    )
    original = service.sync_session(sid, workspace=workspace, branch_id=sid)
    assert original["state"] == "saved", original
    domain.publish_activation(
        sid,
        branch_id=child,
        checkpoint_id=checkpoint["checkpoint_id"],
        expected_current_branch_id=sid,
    )
    child_workspace = cfg.data_dir / "child-workspace"
    child_workspace.mkdir()
    (child_workspace / "child.txt").write_text("child workspace")
    child_saved = service.sync_session(sid, workspace=child_workspace, branch_id=child)
    assert child_saved["state"] == "saved", child_saved
    snapshot = service.read_session(pid, sid)
    assert snapshot["branch_id"] == child
    assert [row["content"] for row in snapshot["messages"]] == [
        "Analyze the data",
        "The mean is 4.",
        "child only",
    ]
    assert all(row["message_id"] and row["branch_id"] for row in snapshot["messages"])
    assert [row["code"] for row in snapshot["cells"]] == ["print(4)"]
    assert [row["path"] for row in snapshot["files"]] == ["workspace/child.txt"]
    old = service.read_session(pid, sid, original["revision_id"])
    assert old["branch_id"] == sid
    assert old["messages"][-1]["content"] == "root only"
    assert old["cells"][-1]["code"] == "root_only = 2"
    assert {row["branch_id"] for row in snapshot["revisions"]} == {sid, child}


def test_branch_switch_during_snapshot_and_stale_workspace_do_not_publish(
    tmp_path, monkeypatch
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    domain, checkpoint, branch = _fork(store, cfg, sid, workspace)
    saved = service.sync_session(sid)
    original = service._snapshot

    def switch_branch(*args, **kwargs):
        result = original(*args, **kwargs)
        domain.publish_activation(
            sid,
            branch_id=branch["branch_id"],
            checkpoint_id=checkpoint["checkpoint_id"],
            expected_current_branch_id=sid,
        )
        return result

    monkeypatch.setattr(service, "_snapshot", switch_branch)
    failed = service.sync_session(sid, workspace=workspace, branch_id=sid)
    assert failed["code"] == "project_history_session_changed", failed
    assert service.read_session(pid, sid)["revision_id"] == saved["revision_id"]
    assert (
        service.sync_session(sid, workspace=workspace, branch_id=sid)["code"]
        == "project_history_session_changed"
    )
    assert service.sync_session(sid)["code"] == "project_history_workspace_required"


def test_archive_storage_cap_keeps_prior_revision_readable(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    saved = service.sync_session(sid)
    used = sum(
        path.stat().st_size
        for path in (source / ".openai4s").rglob("*")
        if path.is_file()
    )
    monkeypatch.setattr(history, "MAX_ARCHIVE_BYTES", used + 64)
    (workspace / "result.csv").write_bytes(b"x" * 128)
    result = service.sync_session(sid)
    assert result["state"] == "error" and "storage limit" in result["error"]
    assert service.read_session(pid, sid)["revision_id"] == saved["revision_id"]
    assert (
        service.read_file(pid, sid, None, "workspace/result.csv")["data"]
        == b"value\n3\n5\n"
    )


def test_workspace_scan_bounds_directories_and_records_omission(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    for index in range(50):
        (workspace / f"directory-{index}").mkdir()
    monkeypatch.setattr(history, "MAX_SCAN_ENTRIES", 25)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    assert {"path": "workspace", "reason": "file_count_limit"} in result["omissions"]


def test_omitted_file_does_not_spend_the_snapshot_budget(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    (workspace / "result.csv").unlink()
    (workspace / "a-large.bin").write_bytes(b"x" * 200)
    (workspace / "b-small.txt").write_text("small\n")
    monkeypatch.setattr(history, "MAX_SESSION_BYTES", 100)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    assert result["omissions"] == [
        {"path": "workspace/a-large.bin", "reason": "session_size_limit"}
    ]
    files = service.read_session(pid, sid)["files"]
    assert [row["path"] for row in files] == ["workspace/b-small.txt"]


def test_artifact_checksum_mismatch_is_a_named_omission(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    snapshot = cfg.data_dir / "artifact-versions" / "saved.txt"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_bytes(b"changed after capture")
    store.record_cell_artifact(
        path=str(workspace / "report.txt"),
        filename="report.txt",
        content_type="text/plain",
        size_bytes=8,
        checksum=hashlib.sha256(b"captured").hexdigest(),
        producing_cell_id="cell-mismatch",
        frame_id=sid,
        root_frame_id=sid,
        project_id=pid,
        snapshot_path=str(snapshot),
    )
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    reasons = {item["reason"] for item in result["omissions"]}
    assert "artifact_checksum_mismatch" in reasons
    assert "unsafe_missing_or_oversized_file" not in reasons


def test_transient_status_read_error_is_not_remembered(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    original = history._Tree.names
    calls = {"count": 0}

    def flaky(self, path, limit=history.MAX_REVISIONS):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("transient")
        return original(self, path, limit)

    monkeypatch.setattr(history._Tree, "names", flaky)
    assert service.status(pid)["state"] == "error"
    recovered = service.status(pid)
    assert recovered["enabled"] is True
    assert recovered["state"] == "saved" and recovered["error"] is None


def test_configured_secret_values_never_reach_the_portable_archive(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    configured = "custom-secret-without-provider-prefix-123456"
    agent_plan = "custom-agent-plan-secret-654321"
    store.set_setting("llm_api_key", configured)
    store.set_setting("agent_plan_key", agent_plan)
    store.update_project(pid, context=f"Use {agent_plan} for the agent plan")
    store.update_frame(sid, name=f"Run with {configured}")
    store.add_message(root_frame_id=sid, role="user", content=f"My key is {configured}")
    store.log_cell(
        frame_id=sid,
        root_frame_id=sid,
        project_id=pid,
        code="print(key)",
        result={"id": "cell-secret", "stdout": f"{agent_plan}\n", "stderr": ""},
    )
    (workspace / "configured.txt").write_text(f"key={configured}\n")
    (workspace / "binary.bin").write_bytes(
        b"\x00\xff" + agent_plan.encode("utf-8") + b"\x00"
    )
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    omitted = {item["path"]: item["reason"] for item in result["omissions"]}
    assert omitted["workspace/configured.txt"] == "credential_content"
    assert omitted["workspace/binary.bin"] == "credential_content"
    snapshot = service.read_session(pid, sid)
    assert "[REDACTED]" in snapshot["messages"][-1]["content"]
    assert "[REDACTED]" in snapshot["title"]
    archived = [
        path.read_bytes()
        for path in (source / ".openai4s").rglob("*")
        if path.is_file()
    ]
    assert archived
    for secret in (configured, agent_plan):
        assert not any(secret.encode("utf-8") in data for data in archived), secret


def test_snapshot_race_with_a_turn_is_not_remembered_as_the_save_state(
    tmp_path, monkeypatch
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"

    def moved_on(*_args):
        raise history.ProjectHistoryError(
            "session branch or project folder changed; save again",
            409,
            history.CHANGED_CODE,
        )

    monkeypatch.setattr(service, "_check_snapshot_guard", moved_on)
    store.add_message(root_frame_id=sid, role="user", content="mid-turn")
    assert service.sync_session(sid)["code"] == history.CHANGED_CODE
    assert service.status(pid)["state"] == "saved"


@pytest.mark.parametrize("change", ["deleted", "unlinked", "moved"])
@pytest.mark.parametrize("save", ["settings", "session"])
def test_a_folder_that_opens_after_its_project_left_it_is_not_written_to(
    tmp_path, monkeypatch, save, change
):
    """A drive that stopped answering can open a folder hours later."""

    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    open_tree = history._Tree.__init__

    def open_late(tree, root):
        if root == source.resolve():
            if change == "deleted":
                store.delete_project(pid)
                service.forget_project(pid)
            else:
                moved = str(other.resolve()) if change == "moved" else None
                store.update_project(pid, folder_path=moved)
        open_tree(tree, root)

    monkeypatch.setattr(history._Tree, "__init__", open_late)
    result = (
        service.sync_project(pid) if save == "settings" else service.sync_session(sid)
    )
    # Reported as a change to retry after, never raised or kept as the state
    # of a project that is not saved there any more.
    assert result["state"] == "error" and result["code"] == history.CHANGED_CODE
    assert list(source.iterdir()) == []
    assert pid not in service._states


def test_nothing_is_written_once_a_project_has_left_the_folder(tmp_path, monkeypatch):
    """A save can wait for its folder at any call, and the person goes on meanwhile."""
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    directory = history._Tree.directory

    def files(folder):
        return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    for calls in range(1000):
        folder = tmp_path.resolve() / f"left-{calls}"
        folder.mkdir()
        store.update_project(pid, folder_path=str(folder))
        until, written = [calls], []

        def answer_late(tree, parts, **kwargs):
            if tree.root == folder and not written:
                until[0] -= 1
                if until[0] < 0:
                    written.append(files(folder))
                    store.update_project(pid, folder_path=None, name=f"New {calls}")
                    (workspace / "result.csv").write_text(f"New {calls}")
            return directory(tree, parts, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(history._Tree, "directory", answer_late)
            saves = [service.sync_project(pid), service.sync_session(sid)]
        if not written:
            break  # They made fewer calls than that.
        assert saves[-1]["state"] in {"skipped", "error"}, (calls, saves)
        assert files(folder) == written[0], calls
    assert calls > 20


class Watched:
    """A lock that says when somebody has to wait for it."""

    def __init__(self, waited):
        self.lock, self.waited = threading.RLock(), waited

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.waited.set()
            self.lock.acquire()

    def __exit__(self, *_error):
        self.lock.release()


@pytest.mark.parametrize("replaced", [False, True])
def test_projects_that_share_a_folder_save_one_after_the_other(
    tmp_path, monkeypatch, replaced
):
    """Two ways to write one path are two folders to everything but the disk."""
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    folder = source.resolve()
    other = folder.with_name("PROJECT")
    if not other.exists():  # As on a Mac. Two slashes are the same everywhere.
        other = Path("/" + str(folder))
    second = store.create_project(name="Second", folder_path=str(other))["project_id"]
    session = store.new_frame(project_id=second, kind="turn", name="Another one")
    monkeypatch.setattr(service, "_root", {pid: folder, second: other}.get)

    met, writers, saves = threading.Event(), [], []
    beside = threading.Thread(
        target=lambda: saves.append(service.sync_session(session))
    )
    locks, write = history._Locks.__init__, history._Tree.write

    def watch(self):
        locks(self)
        self.saving = Watched(met)

    def record(tree, path, data, **kwargs):
        me = threading.current_thread()
        if me is beside:
            met.set()
        elif not writers:
            # The other save has to wait now, or it writes beside this one.
            beside.start()
            assert met.wait(60)
            if replaced:
                folder.rename(tmp_path / "before")
                folder.mkdir()
        writers.append(me)
        return write(tree, path, data, **kwargs)

    monkeypatch.setattr(history._Locks, "__init__", watch)
    monkeypatch.setattr(history._Tree, "write", record)
    first = service.sync_session(sid)
    beside.join(60)
    assert [save["state"] for save in (first, *saves)] == ["saved", "saved"], saves
    turn = writers.index(beside)
    assert turn and set(writers[turn:]) == {beside}
    # Into the directory that has the name now.
    assert (folder / ".openai4s/sessions" / session / "index.json").is_file()
    info = folder.stat()
    assert (info.st_dev, info.st_ino) not in history._LOCKS


def test_a_save_that_outlives_its_project_keeps_the_settings_it_had(
    tmp_path, monkeypatch
):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    settings = (source / ".openai4s/settings.json").read_bytes()
    assert store.get_project(pid)["name"].encode() in settings
    store.add_message(root_frame_id=sid, role="user", content="New")
    write = history._Tree.write

    def answer_late(tree, path, data, **kwargs):
        if path.endswith("/manifest.json"):
            store.delete_project(pid)
        return write(tree, path, data, **kwargs)

    monkeypatch.setattr(history._Tree, "write", answer_late)
    assert service.sync_session(sid)["code"] == history.CHANGED_CODE
    # This is the only copy now.
    assert (source / ".openai4s/settings.json").read_bytes() == settings


def test_unchanged_files_and_archived_objects_are_not_read_again(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    original = history._Tree.read
    reads = []

    def counting(self, path, limit=history.MAX_METADATA_BYTES):
        reads.append(path)
        return original(self, path, limit)

    monkeypatch.setattr(history._Tree, "read", counting)
    assert service.sync_session(sid)["state"] in {"saved", "unchanged"}
    assert "result.csv" not in reads
    assert not any(path.startswith(".openai4s/objects/") for path in reads)
    (workspace / "result.csv").write_text("value\n7\n")
    assert service.sync_session(sid)["state"] == "saved"
    assert "result.csv" in reads


def test_revision_picker_does_not_reread_every_manifest(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    for content in ("first", "second", "third"):
        store.add_message(root_frame_id=sid, role="user", content=content)
        assert service.sync_session(sid)["state"] == "saved"
    calls = []
    original = service._read_revision
    monkeypatch.setattr(
        service,
        "_read_revision",
        lambda tree, session, revision: calls.append(revision)
        or original(tree, session, revision),
    )
    snapshot = service.read_session(pid, sid)
    assert len(snapshot["revisions"]) == 3
    assert len(calls) == 1


def test_uncommitted_session_and_stray_entries_do_not_hide_the_archive(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    sessions = source / ".openai4s/sessions"
    # A first save that published payloads but never reached index.json, and
    # a Finder file, are not archived sessions.
    (sessions / "interrupted-session" / "revisions" / ("a" * 64)).mkdir(parents=True)
    (sessions / ".DS_Store").write_bytes(b"\0")
    listed = service.list_sessions(pid)
    assert listed["error"] is None, listed
    assert [row["session_id"] for row in listed["sessions"]] == [sid]
    status = service.status(pid)
    assert status["enabled"] is True and status["sessions_count"] == 1


def test_interrupted_revision_without_manifest_is_completed_and_skipped(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    first = service.sync_session(sid)
    assert first["state"] == "saved", first
    store.add_message(root_frame_id=sid, role="user", content="Next")
    second = service.sync_session(sid)
    revision = source / ".openai4s/sessions" / sid / "revisions" / second["revision_id"]
    # Interrupted after the payloads were linked, before the manifest.
    (revision / "manifest.json").unlink()
    assert service.read_session(pid, sid, first["revision_id"])["state"] == "ready"
    retried = service.sync_session(sid)
    assert retried["state"] in {"saved", "unchanged"}, retried
    assert retried["revision_id"] == second["revision_id"]
    snapshot = service.read_session(pid, sid)
    assert snapshot["state"] == "ready", snapshot
    assert len(snapshot["revisions"]) == 2


def test_partial_unlisted_revision_does_not_hide_readable_ones(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    saved = service.sync_session(sid)
    partial = source / ".openai4s/sessions" / sid / "revisions" / ("b" * 64)
    partial.mkdir()
    (partial / "messages.jsonl").write_bytes(b"")
    snapshot = service.read_session(pid, sid)
    assert snapshot["state"] == "ready", snapshot
    assert [row["revision_id"] for row in snapshot["revisions"]] == [
        saved["revision_id"]
    ]


class Ended(BaseException):
    """The process is gone: nothing catches this, and nothing is cleaned up."""


class EndingProcess:
    """``os`` for a process that ends when it has made ``left`` changes in a folder."""

    def __init__(self, left):
        self.left = left

    def __getattr__(self, name):
        call = getattr(os, name)

        def change(*args, **kwargs):
            if name == "open" and not args[1] & os.O_CREAT:
                return call(*args, **kwargs)
            if not self.left:
                raise Ended
            result = call(*args, **kwargs)
            self.left -= 1
            return result

        if name in {"open", "mkdir", "link", "replace", "unlink"}:
            return change
        # The next process sees what this one wrote, on disk or not.
        return (lambda _descriptor: None) if name == "fsync" else call


@pytest.mark.parametrize("again", [False, True], ids=["first save", "later save"])
def test_the_next_save_finishes_one_that_ended_anywhere(tmp_path, monkeypatch, again):
    """A crash, or a stop while a drive is slow, can come between any two changes."""
    source, cfg, store, pid, sid, workspace, _service = _setup(tmp_path)

    def save(left):
        # The daemon has been started again.
        service = ProjectHistoryService(store, cfg)
        with monkeypatch.context() as patch:
            patch.setattr(history, "os", EndingProcess(left))
            for result in (service.sync_project(pid), service.sync_session(sid)):
                assert result["state"] in {"saved", "unchanged"}, (left, result)
        return service

    if again:
        save(-1)
        store.update_project(pid, context="Keep the units")
        store.add_message(root_frame_id=sid, role="user", content="Once more")
        (workspace / "second.csv").write_text("value\n7\n")
    for left in range(1000):
        folder = tmp_path / f"ended-{left}"
        shutil.copytree(source, folder)
        store.update_project(pid, folder_path=str(folder.resolve()))
        try:
            save(left)
            break  # It made fewer changes than that.
        except Ended:
            pass
        snapshot = save(-1).read_session(pid, sid)
        assert snapshot["state"] == "ready", (left, snapshot)
        assert len(snapshot["messages"]) == (3 if again else 2)
        for path in (folder / ".openai4s").rglob("*"):
            assert not path.name.startswith(".pending-"), (left, path)
            assert path.is_dir() or path.stat().st_nlink == 1, (left, path)
        shutil.rmtree(folder)
    assert left > 20


@pytest.mark.parametrize("changed", [False, True])
def test_the_next_save_repairs_what_an_older_version_left(tmp_path, changed):
    """Up to 1.0.4 a file that never changes was linked to its name, and kept the
    first one too if the process ended just then: nothing was saved after that."""
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_project(pid)["state"] == "saved"
    assert service.sync_session(sid)["state"] == "saved"
    archive = source / ".openai4s"
    linked = [archive / ".gitignore", *archive.rglob("manifest.json")]
    for name in ("objects", "settings-revisions"):
        linked.extend((archive / name).iterdir())
    if changed:
        store.add_message(root_frame_id=sid, role="user", content="Next")
    for number, path in enumerate(linked):
        folder = tmp_path.resolve() / f"damaged-{number}"
        shutil.copytree(source, folder)
        damaged = folder / path.relative_to(source)
        os.link(damaged, damaged.with_name(f".pending-{number:032x}"))
        # The clock of a network drive can be ahead of this one.
        os.utime(damaged, (time.time() + 600, time.time() + 600))
        store.update_project(pid, folder_path=str(folder))
        service = ProjectHistoryService(store, cfg)
        # Nothing keeps a save away while it is only read.
        service.read_session(pid, sid)
        assert damaged.stat().st_nlink == 2, path
        assert service.sync_project(pid)["state"] == "saved", path
        saved = service.sync_session(sid)
        assert saved["state"] == ("saved" if changed else "unchanged"), (path, saved)
        assert service.read_session(pid, sid)["state"] == "ready", path
        if changed:
            assert damaged.stat().st_nlink == 1, path
    assert len(linked) > 5


def test_a_drive_without_hard_links_is_saved_to(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)

    def link(*_args, **_kwargs):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", link)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result


@pytest.mark.parametrize(
    "name", [".pending-" + digits for digits in ("0" * 31, "0" * 33, "A" * 32)] + ["b"]
)
def test_a_second_name_that_no_save_gave_is_refused_and_kept(tmp_path, name):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    objects = source / ".openai4s/objects"
    archived = min(objects.iterdir())
    os.link(archived, objects / name)
    store.add_message(root_frame_id=sid, role="user", content="Next")
    refused = ProjectHistoryService(store, cfg).sync_session(sid)
    assert refused["state"] == "error", refused
    assert archived.samefile(objects / name)


@pytest.mark.parametrize("kind", ["link", "directory", "of a running save"])
def test_only_what_an_ended_save_left_behind_is_removed(tmp_path, kind):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    pending = source / ".openai4s/objects" / (".pending-" + "0" * 32)
    if kind == "link":
        pending.symlink_to(workspace / "result.csv")
    elif kind == "directory":
        pending.mkdir()
        (pending / "mine.txt").write_text("keep")
    else:
        # Of another daemon that saves here, since this one was started.
        pending.write_text("half")
        os.utime(pending, (time.time() + 60, time.time() + 60))
    store.add_message(root_frame_id=sid, role="user", content="Next")
    result = ProjectHistoryService(store, cfg).sync_session(sid)
    assert result["state"] == ("error" if kind == "link" else "saved"), result
    assert os.path.lexists(pending)
    assert (workspace / "result.csv").read_text() == "value\n3\n5\n"


def test_user_edited_gitignore_and_corrupt_index_do_not_block_saving(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    (source / ".openai4s/.gitignore").write_text("!sessions/\n")
    (source / ".openai4s/sessions" / sid / "index.json").write_text("{not json")
    store.add_message(root_frame_id=sid, role="user", content="Again")
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    assert (source / ".openai4s/.gitignore").read_text() == "!sessions/\n"
    assert service.list_sessions(pid)["sessions"][0]["message_count"] == 3


def test_artifact_snapshots_under_a_symlinked_data_dir_are_archived(tmp_path):
    real = tmp_path / "real-daemon"
    real.mkdir()
    (tmp_path / "daemon").symlink_to(real, target_is_directory=True)
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    snapshot = cfg.data_dir / "artifact-versions" / "saved.txt"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_bytes(b"captured")
    store.record_cell_artifact(
        path=str(workspace / "report.txt"),
        filename="report.txt",
        content_type="text/plain",
        size_bytes=8,
        checksum=hashlib.sha256(b"captured").hexdigest(),
        producing_cell_id="cell-linked",
        frame_id=sid,
        root_frame_id=sid,
        project_id=pid,
        snapshot_path=str(snapshot),
    )
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    assert not result["omissions"], result["omissions"]
    files = service.read_session(pid, sid)["files"]
    assert [row["kind"] for row in files].count("artifact") == 1


def test_record_cap_keeps_the_newest_conversation(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    store.add_message(root_frame_id=sid, role="user", content="newest question")
    for index in (5, 6):
        store.log_cell(
            frame_id=sid,
            root_frame_id=sid,
            project_id=pid,
            code=f"print({index})",
            result={"id": f"cell-{index}", "stdout": f"{index}\n", "stderr": ""},
        )
    monkeypatch.setattr(history, "MAX_RECORDS", 2)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    reasons = {(item["path"], item["reason"]) for item in result["omissions"]}
    assert {("messages", "record_count_limit"), ("cells", "record_count_limit")} <= (
        reasons
    )
    snapshot = service.read_session(pid, sid)
    assert [row["content"] for row in snapshot["messages"]] == [
        "The mean is 4.",
        "newest question",
    ]
    assert [row["code"] for row in snapshot["cells"]] == ["print(5)", "print(6)"]


def test_artifact_versions_are_read_without_a_query_per_version(tmp_path, monkeypatch):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    for index, content in enumerate((b"first", b"second")):
        snapshot = cfg.data_dir / "artifact-versions" / f"bulk-{index}.txt"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(content)
        store.record_cell_artifact(
            path=str(workspace / "report.txt"),
            filename="report.txt",
            content_type="text/plain",
            size_bytes=len(content),
            checksum=hashlib.sha256(content).hexdigest(),
            producing_cell_id=f"cell-bulk-{index}",
            frame_id=sid,
            root_frame_id=sid,
            project_id=pid,
            snapshot_path=str(snapshot),
        )

    def per_version(*_args, **_kwargs):
        raise AssertionError("history must not query each Artifact version")

    monkeypatch.setattr(store, "version_meta", per_version)
    monkeypatch.setattr(store, "list_versions", per_version)
    result = service.sync_session(sid)
    assert result["state"] == "saved", result
    files = service.read_session(pid, sid)["files"]
    assert [row["kind"] for row in files].count("artifact") == 2


def test_a_file_begun_since_the_daemon_started_is_kept(tmp_path):
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    assert service.sync_session(sid)["state"] == "saved"
    pending = source / ".openai4s/objects" / (".pending-" + "0" * 32)
    # Another daemon that saves here has begun it since this one was started,
    # and before the save that finds it.
    pending.write_text("half")
    begun = time.time() - 30
    os.utime(pending, (begun, begun))
    service = ProjectHistoryService(store, cfg)
    service._started = begun - 30
    store.add_message(root_frame_id=sid, role="user", content="Next")
    assert service.sync_session(sid)["state"] == "saved"
    assert pending.read_text() == "half"
    # Older than this daemon: nobody goes on with it.
    service._started = begun + 1
    store.add_message(root_frame_id=sid, role="user", content="One more")
    assert service.sync_session(sid)["state"] == "saved"
    assert not pending.exists()


def test_a_name_is_given_between_the_two_syncs(tmp_path, monkeypatch):
    """A power cut must not leave a name for bytes that are not on the disk."""
    source, cfg, store, pid, sid, workspace, service = _setup(tmp_path)
    calls, fsync, replace = [], os.fsync, os.replace

    def synced(fd):
        kind = stat.S_ISDIR(os.fstat(fd).st_mode)
        calls.append("directory" if kind else "bytes")
        fsync(fd)

    def named(*args, **kwargs):
        calls.append("name")
        replace(*args, **kwargs)

    monkeypatch.setattr(os, "fsync", synced)
    monkeypatch.setattr(os, "replace", named)
    assert service.sync_session(sid)["state"] == "saved"
    names = [number for number, call in enumerate(calls) if call == "name"]
    assert len(names) > 5
    for number in names:
        assert calls[number - 1 : number + 2] == ["bytes", "name", "directory"]


def test_a_save_that_fails_leaves_no_directory_open(tmp_path, monkeypatch):
    """On a drive that lost its rights, each save that failed left one more."""

    _source, _cfg, store, _pid, sid, _workspace, service = _setup(tmp_path)

    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only now")

    def fails():
        store.add_message(root_frame_id=sid, role="user", content="Next")
        assert service.sync_session(sid)["state"] == "error"
        return len(os.listdir("/dev/fd"))

    assert service.sync_session(sid)["state"] == "saved"
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", refuse)
        patch.setattr(os, "unlink", refuse)
        before = fails()
        assert max(fails() for _ in range(5)) <= before
    store.add_message(root_frame_id=sid, role="user", content="Writable again")
    assert service.sync_session(sid)["state"] == "saved"
