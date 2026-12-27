"""Store facade and route-friendly session-domain composition contracts."""

from __future__ import annotations

import hashlib
import itertools
import json
import uuid

import pytest

from openai4s.kernel.recovery import BootstrapManifest, RecoveryRecipe
from openai4s.server.session_domain import (
    CursorCheckpointUnavailable,
    SessionDomainService,
)
from openai4s.server.session_package import session_import_quarantine_key
from openai4s.storage.snapshots import revert_recovery_setting_key
from openai4s.store import Store


def test_store_wires_immutable_snapshot_and_recovery_repositories(tmp_path):
    path = tmp_path / "openai4s.db"
    store = Store(path)
    with pytest.raises(ValueError, match="SHA-256"):
        store.create_session_checkpoint(
            root_frame_id="root",
            reason="invalid",
            workspace_tree_id="not-a-tree",
        )
    checkpoint = store.create_session_checkpoint(
        root_frame_id="root",
        reason="manual",
        workspace_tree_id="a" * 64,
        recovery_recipe={"version": 1, "steps": []},
    )
    operation = store.record_snapshot_operation(
        root_frame_id="root",
        branch_id="root",
        kind="revert",
        status="completed",
        preview={"writes": ["analysis.csv"]},
        target_checkpoint_id=checkpoint["checkpoint_id"],
        finished=True,
    )
    other = store.create_session_checkpoint(
        root_frame_id="other-root",
        reason="manual",
        workspace_tree_id="b" * 64,
    )
    with pytest.raises(ValueError, match="checkpoint mismatch"):
        store.record_snapshot_operation(
            root_frame_id="root",
            branch_id="root",
            kind="revert",
            status="failed",
            preview={},
            target_checkpoint_id=other["checkpoint_id"],
            finished=True,
        )
    store.append_recovery_event(
        recovery_id="recovery-1",
        root_frame_id="root",
        branch_id="root",
        phase="validate",
        status="partial",
        detail={"missing": ["model"]},
    )
    for table in (
        "session_branches",
        "session_checkpoints",
        "snapshot_operations",
        "recovery_journal",
    ):
        with pytest.raises(PermissionError, match=table):
            store.query(f"select * from {table}")
    store.close()

    reopened = Store(path)
    assert reopened.get_session_checkpoint(checkpoint["checkpoint_id"]) is not None
    assert reopened.get_snapshot_operation(operation["operation_id"])["preview"] == {
        "writes": ["analysis.csv"]
    }
    assert (
        reopened.list_snapshot_operations("root")[0]["operation_id"]
        == operation["operation_id"]
    )
    journal = reopened.list_recovery_events(root_frame_id="root", newest=True)
    assert journal[0]["detail"] == {"missing": ["model"]}
    reopened.close()


def test_empty_branch_projection_keeps_checkpoint_enabled_without_mutating(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )

    projection = service.branches(root)

    assert projection["current_branch_id"] == root
    assert projection["branches"] == []
    assert projection["capabilities"]["checkpoint"]["enabled"] is True
    assert projection["capabilities"]["fork"]["enabled"] is False
    assert projection["capabilities"]["fork"]["fork_from_cell"] is True
    assert projection["capabilities"]["fork"]["fork_from_message"] is True
    # GET/projection must not manufacture a branch row.
    assert store.list_session_branches(root) == []
    store.close()


@pytest.mark.parametrize(
    "marker",
    [
        "",
        "not-json",
        "null",
        '{"state":"recovery_required"}',
    ],
)
def test_branch_mutation_capabilities_fail_closed_while_revert_recovery_exists(
    tmp_path, marker
):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    service.create_checkpoint(root)
    store.set_setting(revert_recovery_setting_key(root), marker)

    projection = service.branches(root)
    capabilities = projection["capabilities"]

    for name in ("checkpoint", "fork", "revert", "activate", "promote"):
        assert capabilities[name]["enabled"] is False
        assert "workspace revert recovery" in capabilities[name]["reason"]
    assert capabilities["fork"]["fork_from_cell"] is False
    assert capabilities["fork"]["fork_from_message"] is False
    assert "workspace revert recovery" in capabilities["fork"]["fork_from_cell_reason"]
    assert (
        "workspace revert recovery" in capabilities["fork"]["fork_from_message_reason"]
    )
    # Preview is read-only and remains useful for inspecting recovery state.
    assert capabilities["revert_preview"] == {"enabled": True, "reason": None}

    store.delete_setting(revert_recovery_setting_key(root))
    restored = service.branches(root)["capabilities"]
    for name in ("checkpoint", "fork", "revert", "activate", "promote"):
        assert restored[name]["enabled"] is True
        assert restored[name]["reason"] is None
    store.close()


def test_recovery_projection_fails_closed_for_empty_import_quarantine_marker(
    tmp_path,
):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    store.set_setting(session_import_quarantine_key(root), "")

    status = service.recovery_status(root)
    actions = service.recovery_actions(root)

    assert status["view_only"] is True
    assert status["trust_state"] == "quarantined"
    assert status["explicit_recovery_required"] is True
    assert actions["view_only"] is True
    assert actions["trust_state"] == "quarantined"
    assert actions["explicit_recovery_required"] is True
    for action in actions["actions"]:
        if action["id"] in {"restore", "retry"}:
            assert action["enabled"] is False
    store.close()


def test_fork_materializes_an_isolated_workspace_from_checkpoint(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    (canonical / "analysis.txt").write_text("checkpoint bytes", encoding="utf-8")
    branch_root = tmp_path / "branches"

    def workspace(_root, branch_id):
        return canonical if branch_id == root else branch_root / branch_id

    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=workspace,
    )
    checkpoint = service.create_checkpoint(root)
    fork = service.fork_branch(
        root,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        branch_id="branch-isolated",
    )

    assert fork["workspace_isolated"] is True
    assert fork["workspace_materialized"] is True
    assert (branch_root / "branch-isolated" / "analysis.txt").read_text(
        encoding="utf-8"
    ) == "checkpoint bytes"
    assert (canonical / "analysis.txt").read_text(encoding="utf-8") == (
        "checkpoint bytes"
    )
    store.close()


def test_cursor_fork_restores_exact_cell_workspace_and_old_cells_fail_closed(
    tmp_path,
):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    branch_root = tmp_path / "branches"
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, branch: (
            canonical if branch == root else branch_root / branch
        ),
    )
    old_cell = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code="old = True",
        result={"stdout": "", "stderr": "", "error": None},
        cell_index=1,
    )
    with pytest.raises(CursorCheckpointUnavailable, match="no exact"):
        service.fork_branch(root, from_cell_id=old_cell)

    (canonical / "state.txt").write_text("at-cell", encoding="utf-8")
    exact_cell = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code="state = 'at-cell'",
        result={"stdout": "", "stderr": "", "error": None},
        cell_index=2,
    )
    checkpoint = service.capture_cursor_checkpoint(
        root,
        source_kind="cell",
        source_id=exact_cell,
    )
    assert checkpoint and checkpoint["internal"] is True
    (canonical / "state.txt").write_text("after-cell", encoding="utf-8")

    fork = service.fork_branch(
        root,
        from_cell_id=exact_cell,
        branch_id="branch-cell",
    )

    assert fork["from_checkpoint_id"] == checkpoint["checkpoint_id"]
    assert fork["source_kind"] == "cell"
    assert fork["active"] is False and fork["view_only"] is True
    assert (branch_root / "branch-cell" / "state.txt").read_text(
        encoding="utf-8"
    ) == "at-cell"
    assert (canonical / "state.txt").read_text(encoding="utf-8") == "after-cell"
    store.close()


def _question_fork_session(tmp_path):
    """q1, a1, then q2 with its message checkpoint, then q2's turn."""

    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    branch_root = tmp_path / "branches"
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, branch: (
            canonical if branch == root else branch_root / branch
        ),
    )

    def say(role, content):
        return store.add_message(
            root_frame_id=root, frame_id=root, role=role, content=content
        )

    q1 = say("user", "first question")
    service.capture_cursor_checkpoint(
        root, source_kind="message", source_id=q1["message_id"]
    )
    (canonical / "a1.txt").write_text("first answer\n", encoding="utf-8")
    say("assistant", "first answer")
    q2 = say("user", "second question")
    checkpoint = service.capture_cursor_checkpoint(
        root, source_kind="message", source_id=q2["message_id"]
    )
    (canonical / "a2.txt").write_text("second answer\n", encoding="utf-8")
    say("assistant", "second answer")
    return store, service, root, branch_root, q2, checkpoint


def _contents(store, root, branch_id):
    return [
        message["content"]
        for message in store.list_branch_messages(root, branch_id=branch_id)
    ]


def test_question_branch_starts_before_the_question(tmp_path):
    """VIEW-2b: "branch from this question" then resends the question, edited.

    The message checkpoint is taken right after the question is stored, so a
    branch forked from it already held the unanswered question and the resend
    put a second one after it. `before_source` forks from the boundary just
    before the question: same workspace and Cells, one message fewer.
    """

    store, service, root, branch_root, q2, checkpoint = _question_fork_session(tmp_path)
    try:
        before = service.fork_branch(
            root,
            from_message_id=q2["message_id"],
            before_source=True,
            branch_id="br-before",
        )
        assert before["source_kind"] == "message"
        assert before["source_id"] == q2["message_id"]
        assert before["from_checkpoint_id"] != checkpoint["checkpoint_id"]
        assert _contents(store, root, "br-before") == [
            "first question",
            "first answer",
        ]
        boundary = store.get_session_checkpoint(before["from_checkpoint_id"])
        assert boundary["workspace_tree_id"] == checkpoint["workspace_tree_id"]
        assert boundary["cell_cursor"] == checkpoint["cell_cursor"]
        assert boundary["action_cursor"] == checkpoint["action_cursor"]
        workspace = branch_root / "br-before"
        assert (workspace / "a1.txt").read_text(encoding="utf-8") == "first answer\n"
        assert not (workspace / "a2.txt").exists()

        # Without the flag the fork still holds the question, as before.
        service.fork_branch(root, from_message_id=q2["message_id"], branch_id="br-with")
        assert _contents(store, root, "br-with") == [
            "first question",
            "first answer",
            "second question",
        ]
        # And the line the question was asked on is unchanged.
        assert _contents(store, root, root) == [
            "first question",
            "first answer",
            "second question",
            "second answer",
        ]
        # A question asked on the new branch follows only what it shows.
        store.add_message(
            root_frame_id=root,
            frame_id=root,
            branch_id="br-before",
            role="user",
            content="second question, edited",
        )
        assert _contents(store, root, "br-before") == [
            "first question",
            "first answer",
            "second question, edited",
        ]
    finally:
        store.close()


def test_before_source_is_only_for_a_question(tmp_path):
    store, service, root, _branch_root, _q2, checkpoint = _question_fork_session(
        tmp_path
    )
    try:
        cell = store.log_cell(
            frame_id=root,
            root_frame_id=root,
            code="x = 1",
            result={"stdout": "", "stderr": "", "error": None},
            cell_index=1,
        )
        service.capture_cursor_checkpoint(root, source_kind="cell", source_id=cell)
        with pytest.raises(ValueError, match="before_source"):
            service.fork_branch(root, from_cell_id=cell, before_source=True)
        with pytest.raises(ValueError, match="before_source"):
            service.fork_branch(
                root,
                from_checkpoint_id=checkpoint["checkpoint_id"],
                before_source=True,
            )
        branches = {branch["branch_id"] for branch in store.list_session_branches(root)}
        assert branches == {root}
    finally:
        store.close()


def test_question_without_a_boundary_before_it_fails_closed(tmp_path):
    """A question checkpointed without the boundary (an older session) is
    refused rather than forked with the question still in it."""

    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, branch: tmp_path / "workspaces" / branch,
    )
    (tmp_path / "workspaces" / root).mkdir(parents=True)
    try:
        question = store.add_message(
            root_frame_id=root, frame_id=root, role="user", content="older question"
        )
        service.branching.create_checkpoint(
            root,
            branch_id=root,
            reason="cursor_message",
            metadata={"cursor_checkpoint": True},
            source_kind="message",
            source_id=question["message_id"],
            internal=True,
        )
        with pytest.raises(CursorCheckpointUnavailable):
            service.fork_branch(
                root, from_message_id=question["message_id"], before_source=True
            )
        # The plain fork from the same question still works.
        assert service.fork_branch(root, from_message_id=question["message_id"])
    finally:
        store.close()


def test_question_boundary_survives_a_session_package(tmp_path):
    store, service, root, _branch_root, q2, _checkpoint = _question_fork_session(
        tmp_path
    )
    try:
        imported = service.session_import(service.session_export(root)["data"])
        new_root = imported["root_frame_id"]
        question = next(
            message
            for message in store.list_message_boundaries(new_root, limit=None)
            if message["content"] == "second question"
        )
        fork = service.fork_branch(
            new_root,
            from_message_id=question["message_id"],
            before_source=True,
            branch_id="br-imported",
        )
        assert _contents(store, new_root, fork["branch_id"]) == [
            "first question",
            "first answer",
        ]
    finally:
        store.close()


def test_cursor_checkpoint_failure_is_audited_without_fork_claim(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    original_capture = service.cas.capture

    def fail_capture(*_args, **_kwargs):
        raise OSError("/secret/path/api-key-should-not-enter-ledger")

    service.cas.capture = fail_capture
    try:
        result = service.capture_cursor_checkpoint(
            root,
            source_kind="message",
            source_id="message-1",
        )
    finally:
        service.cas.capture = original_capture

    assert result is None
    assert (
        store.get_session_checkpoint_for_source(
            root,
            source_kind="message",
            source_id="message-1",
        )
        is None
    )
    groups = store.list_action_groups(root, include_events=True)
    assert groups[-1]["kind"] == "checkpoint"
    event = groups[-1]["events"][-1]
    assert event["type"] == "failed"
    assert event["canonical_arguments"]["source_kind"] == "message"
    assert event["canonical_arguments"]["source_id"] == "message-1"
    assert "/secret/path" not in repr(event)
    store.close()


def test_session_domain_composes_checkpoint_branch_timeline_export_and_renderer(
    tmp_path,
):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="project-a", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    analysis = workspace / "analysis.txt"
    analysis.write_text("version one", encoding="utf-8")

    store.append_action_group(
        root_frame_id=root,
        turn_id="turn-1",
        kind="user",
        assistant_message={"role": "user", "content": "Analyze data"},
    )
    cell_id = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        project_id="project-a",
        code="print(42)",
        result={"stdout": "42\n", "stderr": "", "error": None},
        cell_index=1,
        language="python",
    )
    plot = workspace / "plot.png"
    plot.write_bytes(b"real-png-bytes")
    artifact = store.save_artifact(
        path=str(plot),
        filename="plot.png",
        content_type="image/png",
        size_bytes=plot.stat().st_size,
        checksum=hashlib.sha256(plot.read_bytes()).hexdigest(),
        producing_cell_id=cell_id,
        frame_id=root,
        root_frame_id=root,
        project_id="project-a",
    )
    manifest = BootstrapManifest(
        language="python",
        interpreter="/env/bin/python",
        runtime_version="3.12",
        working_directory=str(workspace),
    )
    generation_id = str(uuid.uuid4())
    store.create_kernel_generation(
        root_frame_id=root,
        branch_id=root,
        language="python",
        generation_id=generation_id,
        environment={"environment_name": "science"},
        bootstrap=manifest.record(),
        state="active",
    )

    events: list[dict] = []
    branch_root = tmp_path / "branch-workspaces"
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, branch: (
            workspace if branch == root else branch_root / branch
        ),
        event_sink=events.append,
    )
    first = service.create_checkpoint(root, reason="turn_complete")
    analysis.write_text("version two", encoding="utf-8")
    second = service.create_checkpoint(
        root,
        reason="turn_complete",
        expected_head=first["checkpoint_id"],
    )

    listed = service.checkpoints(root)
    assert [item["checkpoint_id"] for item in listed["checkpoints"]][:2] == [
        second["checkpoint_id"],
        first["checkpoint_id"],
    ]
    assert first["recovery_recipe"]["steps"][0] == {
        "kind": "hydrate_workspace",
        "payload": {"tree_id": first["workspace_tree_id"]},
        "replay_policy": "never",
    }
    assert any(
        step.get("payload", {}).get("version_id") == artifact["version_id"]
        for step in first["recovery_recipe"]["steps"]
    )
    assert first["generation_refs"]["python"]["bootstrap"]["version"] == 2
    # A print-only Cell leaves no user namespace state to reconstruct.  The
    # recipe stays empty rather than manufacturing a manual replay step.
    assert first["recovery_recipe"]["namespace_coverage"] == "empty"
    active_restore = next(
        item
        for item in service.recovery_actions(root)["actions"]
        if item["id"] == "restore"
    )
    assert active_restore["enabled"] is False
    assert active_restore["reason"] == "kernel is already active"
    store.finish_kernel_generation(
        generation_id,
        state="released",
        reason="idle_ttl",
    )
    restore_action = next(
        item
        for item in service.recovery_actions(root)["actions"]
        if item["id"] == "restore"
    )
    assert restore_action["enabled"] is True

    branch = service.fork_branch(
        root,
        from_checkpoint_id=first["checkpoint_id"],
        branch_id="branch-alternative",
        name="Alternative",
    )
    assert branch["head_checkpoint_id"] == first["checkpoint_id"]
    assert {item["branch_id"] for item in service.branches(root)["branches"]} == {
        root,
        "branch-alternative",
    }

    preview = service.revert_preview(
        root,
        target_checkpoint_id=first["checkpoint_id"],
    )
    assert preview["can_apply"] is True
    assert preview["workspace"]["writes"][0]["path"] == "analysis.txt"
    reverted = service.revert_apply(
        root,
        target_checkpoint_id=first["checkpoint_id"],
    )
    assert reverted["ok"] is True
    assert analysis.read_text(encoding="utf-8") == "version one"
    undone = service.revert_undo(
        root,
        revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"],
    )
    assert undone["ok"] is True
    assert analysis.read_text(encoding="utf-8") == "version two"
    assert service.revert_operations(root)

    timeline = service.action_timeline(root)
    assert timeline["count"] >= 1
    assert any(group["kind"] == "checkpoint" for group in timeline["groups"])
    assert any(group["kind"] == "revert" for group in timeline["groups"])
    exported = service.notebook_export(root, language="python")
    assert exported["filename"].endswith(".python.ipynb")
    assert exported["sha256"] == hashlib.sha256(exported["data"]).hexdigest()
    renderer = service.artifact_renderer(
        artifact["artifact_id"],
        version_id=artifact["version_id"],
        root_frame_id=root,
    )
    assert renderer["renderer"]["renderer_id"] == "image"
    assert renderer["version_id"] == artifact["version_id"]
    assert renderer["immutable"]["checksum"] == artifact["checksum"]
    assert events[0]["type"] == "checkpoint_created"
    reverted_events = [event for event in events if event["type"] == "branch_reverted"]
    assert len(reverted_events) == 2
    assert all(event["root_frame_id"] == root for event in reverted_events)
    assert all("operation" not in event for event in reverted_events)
    assert all("checkpoint" not in event for event in reverted_events)
    store.close()


def test_revert_persists_timeline_and_invalidates_runtime_before_unlock(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    analysis = workspace / "analysis.txt"
    live_events: list[dict] = []
    unlock_observations: list[dict] = []

    def before_unlock(root_frame_id, branch_id, checkpoint):
        marker = store.get_setting(revert_recovery_setting_key(root_frame_id))
        groups = store.list_action_groups(root_frame_id, branch_id=branch_id)
        revert_groups = [group for group in groups if group["kind"] == "revert"]
        unlock_observations.append(
            {
                "marker_present": marker is not None,
                "durable_terminal": any(
                    event.get("canonical_arguments", {}).get("type")
                    == "branch_reverted"
                    for group in revert_groups
                    for event in group["events"]
                ),
                "live_terminal": any(
                    event.get("type") == "branch_reverted" for event in live_events
                ),
                "checkpoint_id": checkpoint.get("checkpoint_id"),
            }
        )

    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
        event_sink=live_events.append,
        before_revert_unlock=before_unlock,
    )
    analysis.write_text("v1", encoding="utf-8")
    target = service.create_checkpoint(root)
    analysis.write_text("v2", encoding="utf-8")
    service.create_checkpoint(root)

    reverted = service.revert_apply(root, target_checkpoint_id=target["checkpoint_id"])

    assert unlock_observations == [
        {
            "marker_present": True,
            "durable_terminal": True,
            "live_terminal": False,
            "checkpoint_id": reverted["checkpoint"]["checkpoint_id"],
        }
    ]
    assert store.get_setting(revert_recovery_setting_key(root)) is None
    assert [event["type"] for event in live_events].count("branch_reverted") == 1
    store.close()


def test_session_domain_reconciles_committed_revert_after_restart(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    analysis = workspace / "analysis.txt"
    live_events: list[dict] = []
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
        event_sink=live_events.append,
    )
    analysis.write_text("v1", encoding="utf-8")
    target = service.create_checkpoint(root)
    analysis.write_text("v2", encoding="utf-8")
    service.create_checkpoint(root)
    # This is the durable state left when a process exits after the branching
    # commit but before SessionDomain publishes projection/runtime invalidation.
    committed = service.branching.revert_and_continue(
        root,
        branch_id=root,
        target_checkpoint_id=target["checkpoint_id"],
    )
    assert store.get_setting(revert_recovery_setting_key(root))
    analysis.write_text("v2", encoding="utf-8")

    reconciled = service.reconcile_revert(root)

    assert reconciled["state"] == "committed"
    assert (
        reconciled["checkpoint"]["checkpoint_id"]
        == committed["checkpoint"]["checkpoint_id"]
    )
    assert analysis.read_text(encoding="utf-8") == "v1"
    assert store.get_setting(revert_recovery_setting_key(root)) is None
    assert [event["type"] for event in live_events].count("branch_reverted") == 1
    timeline = service.action_timeline(root)
    assert sum(group["kind"] == "revert" for group in timeline["groups"]) == 1
    store.close()


def test_recovery_projection_is_redacted_and_actions_fail_closed_or_enable(
    tmp_path,
):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "data.txt").write_text("data", encoding="utf-8")
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    service.create_checkpoint(root)
    unavailable = service.recovery_actions(root)
    restore = next(item for item in unavailable["actions"] if item["id"] == "restore")
    assert restore["enabled"] is False
    assert "bootstrap manifest" in restore["reason"]

    service.recovery.record(
        {
            "recovery_id": "recovery-partial",
            "root_frame_id": root,
            "branch_id": root,
            "phase": "validate",
            "status": "partial",
            "detail": {"missing": ["model"], "api_key": "must-not-leak"},
        }
    )
    status = service.recovery_status(root)
    assert status["state"] == "partial"
    assert status["current"]["events"][0]["detail"]["api_key"] == "<redacted>"
    assert "must-not-leak" not in repr(status)
    assert (
        store.list_recovery_events(recovery_id="recovery-partial")[0]["detail"][
            "api_key"
        ]
        == "<redacted>"
    )
    retry = next(
        item
        for item in service.recovery_actions(root)["actions"]
        if item["id"] == "retry"
    )
    assert retry["enabled"] is False
    store.set_setting(revert_recovery_setting_key(root), "null")
    blocked = service.recovery_status(root)
    assert blocked["state"] == "failed"
    assert blocked["explicit_recovery_required"] is True
    assert blocked["revert_recovery"] == {"state": "recovery_required"}
    restart = next(
        item
        for item in service.recovery_actions(root)["actions"]
        if item["id"] == "restart_fresh"
    )
    assert restart["enabled"] is False
    assert "workspace revert" in restart["reason"]
    store.set_setting(revert_recovery_setting_key(root), "")
    corrupt = service.recovery_status(root)
    assert corrupt["state"] == "failed"
    assert corrupt["explicit_recovery_required"] is True
    assert corrupt["revert_recovery"] == {"state": "recovery_required"}
    restart = next(
        item
        for item in service.recovery_actions(root)["actions"]
        if item["id"] == "restart_fresh"
    )
    assert restart["enabled"] is False
    assert "workspace revert" in restart["reason"]
    store.close()


def test_recovery_pipeline_factory_persists_every_phase(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )

    class Candidate:
        generation_id = "candidate-generation"

        def shutdown(self):
            raise AssertionError("verified candidate must be published")

    published: list[str] = []
    pipeline = service.recovery.pipeline(
        build_candidate=lambda _manifest: Candidate(),
        bootstrap_candidate=lambda _candidate, _manifest: None,
        hydrate_workspace=lambda _candidate, _payload: None,
        hydrate_artifact=lambda _candidate, _payload: None,
        execute_cell=lambda _candidate, _code, _language: {"error": None},
        inspect_symbols=lambda _candidate, _language: (),
        artifact_digest=lambda _candidate, _name: None,
        inspect_environment=lambda _candidate: {
            "interpreter": "/env/bin/python",
            "runtime_version": "3.12",
        },
        publish=lambda candidate: published.append(candidate.generation_id),
    )
    manifest = BootstrapManifest(
        language="python",
        interpreter="/env/bin/python",
        runtime_version="3.12",
        working_directory=str(workspace),
    )
    result = pipeline.restore(
        root_frame_id=root,
        branch_id=root,
        manifest=manifest,
        recipe=RecoveryRecipe(),
        source_generation_id=None,
        recovery_id="recovery-verified",
    )

    assert result.status == "active"
    assert published == ["candidate-generation"]
    rows = store.list_recovery_events(recovery_id="recovery-verified")
    assert [(row["phase"], row["status"]) for row in rows] == [
        ("restore", "started"),
        ("build", "completed"),
        ("bootstrap", "completed"),
        ("validate", "completed"),
        ("publish", "completed"),
    ]
    assert service.recovery_status(root)["state"] == "active"
    store.close()


def test_a_long_checkpoint_chain_projects_without_recursing_per_checkpoint():
    """A checkpoint is taken for every user message and every Cell.

    The projector recursed once per checkpoint in the parent chain, so a branch
    with about a thousand of them raised `RecursionError` from every reader of
    the conversation, the Notebook and the provider history. It also read each
    checkpoint twice -- as itself, then again as its child's parent.
    """
    import sys

    from openai4s.storage.branch_projection import project_branch_records

    depth = sys.getrecursionlimit() * 3
    checkpoints: dict[str, dict] = {}
    previous = None
    for index in range(depth):
        checkpoint_id = f"cp-{index}"
        checkpoints[checkpoint_id] = {
            "checkpoint_id": checkpoint_id,
            "root_frame_id": "root",
            "branch_id": "root",
            "parent_checkpoint_id": previous,
            "metadata": {},
            "cell_revision": index,
        }
        previous = checkpoint_id
    reads: list[str] = []

    class _Store:
        @staticmethod
        def get_session_branch(branch_id):
            return {
                "branch_id": branch_id,
                "root_frame_id": "root",
                "head_checkpoint_id": previous,
            }

        @staticmethod
        def get_session_checkpoint(checkpoint_id):
            reads.append(checkpoint_id)
            return checkpoints.get(checkpoint_id)

    rows = [{"revision": index} for index in range(depth + 2)]

    projected = project_branch_records(
        _Store(),
        "root",
        "root",
        list_local=lambda _branch: rows,
        record_position=lambda row: row["revision"],
        cursor_key="cell_revision",
    )

    assert projected == rows
    assert len(reads) == depth


def test_first_message_checkpoint_does_not_repeat_the_action_history(tmp_path):
    # Found while integrating VIEW-2b (2026-11-23): a checkpoint taken before
    # its branch had any action group (every session's first message) has
    # action_cursor None, and the projection read None as "no upper bound" --
    # it took every later group, and the next same-branch checkpoint added
    # them again. The provider history rebuilt on resume held each group twice.
    from openai4s.agent.ledger import branch_action_groups

    store = Store(tmp_path / "openai4s.db")
    root = store.new_frame(project_id="default", kind="turn", status="ready")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    question = store.add_message(
        root_frame_id=root, frame_id=root, role="user", content="q1"
    )
    first = service.capture_cursor_checkpoint(
        root, source_kind="message", source_id=question["message_id"]
    )
    assert first["action_cursor"] is None
    store.append_action_group(
        root_frame_id=root,
        branch_id=root,
        turn_id="t1",
        kind="user",
        assistant_message={"role": "user", "content": "q1"},
    )
    store.append_action_group(
        root_frame_id=root,
        branch_id=root,
        turn_id="t1",
        kind="cell",
        assistant_content="cell",
    )
    cell = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code="x = 1",
        result={"stdout": "", "stderr": "", "error": None},
        cell_index=1,
        state_revision=1,
    )
    service.capture_cursor_checkpoint(root, source_kind="cell", source_id=cell)

    groups = branch_action_groups(store, root, branch_id=root, include_events=False)
    assert [group["ordinal"] for group in groups] == [0, 1]
    store.close()


# which kernel a checkpoint names ----------------------------------------------
class _Kernels:
    """A session whose kernels are only on record, and a clock that goes on."""

    def __init__(self, tmp_path, monkeypatch):
        self._ticks = itertools.count(1_000_000, 1000)
        monkeypatch.setattr("openai4s.store._now_ms", self.clock)
        self.store = Store(tmp_path / "openai4s.db")
        self.root = self.store.new_frame(
            project_id="default", kind="turn", status="ready"
        )
        self.workspace = tmp_path / "workspace"
        self.workspace.mkdir()
        self.service = SessionDomainService(
            self.store,
            data_dir=tmp_path,
            workspace=lambda _root, branch: (
                self.workspace if branch == self.root else tmp_path / branch
            ),
        )

    def clock(self):
        return next(self._ticks)

    def set_the_clock_back(self):
        self._ticks = itertools.count(1000, 1000)

    def start(self, name, *, branch=None, bootstrap=None, **changed):
        manifest = BootstrapManifest(
            language="python",
            interpreter=f"/envs/{name}/bin/python",
            runtime_version="3.12",
            working_directory=str(self.workspace),
            environment={"environment_name": name},
        ).record()
        return self.store.create_kernel_generation(
            root_frame_id=self.root,
            branch_id=branch or self.root,
            language="python",
            environment={"environment_name": name},
            bootstrap=bootstrap or {**manifest, "status": "active", **changed},
            state="active",
            started_at=self.clock(),
        )["generation_id"]

    def left_with(self, branch=None):
        """The environment that a branch would be opened with again."""
        checkpoint = self.service.branching.create_checkpoint(
            self.root, branch_id=branch or self.root
        )
        ref = checkpoint["generation_refs"]["python"]
        return ref["environment"]["environment_name"]

    def cell(self, generation_id=None):
        """One that ran in a kernel, or before kernels were on record."""
        index = len(self.store.list_cells(self.root)) + 1
        self.store.log_cell(
            frame_id=self.root,
            root_frame_id=self.root,
            code="x = 1",
            result={"stdout": "", "stderr": "", "error": None},
            cell_index=index,
            state_revision=index,
            generation_id=generation_id,
        )

    def register(self):
        path = self.workspace / "table.csv"
        path.write_text("a,b\n1,2\n", encoding="utf-8")
        self.store.save_artifact(
            path=str(path),
            filename=path.name,
            content_type="text/csv",
            size_bytes=path.stat().st_size,
            checksum=hashlib.sha256(path.read_bytes()).hexdigest(),
            frame_id=self.root,
            root_frame_id=self.root,
            project_id="default",
        )

    def forget_the_cursor(self):
        """What a checkpoint of an older release does not have."""
        rows = self.store._conn.execute(
            "SELECT checkpoint_id,metadata FROM session_checkpoints"
        ).fetchall()
        for row in rows:
            metadata = json.loads(row["metadata"])
            metadata.pop("generation_cursor", None)
            self.store._conn.execute(
                "UPDATE session_checkpoints SET metadata=? WHERE checkpoint_id=?",
                (json.dumps(metadata), row["checkpoint_id"]),
            )


@pytest.fixture
def kernels(tmp_path, monkeypatch):
    session = _Kernels(tmp_path, monkeypatch)
    yield session
    session.store.close()


@pytest.mark.parametrize(
    "older_release, clock_set_back", [(False, False), (False, True), (True, False)]
)
def test_a_checkpoint_names_the_kernel_that_a_revert_went_back_to(
    kernels, older_release, clock_set_back
):
    """Not the last one that was started: its environment was taken back too."""

    service, root = kernels.service, kernels.root
    kernels.start("base")
    target = service.create_checkpoint(root)
    kernels.start("science")
    service.create_checkpoint(root)
    if clock_set_back:
        kernels.set_the_clock_back()
    reverted = service.revert_apply(root, target_checkpoint_id=target["checkpoint_id"])
    if older_release:
        kernels.forget_the_cursor()
    assert service.leave_branch(root, root)["generation_refs"] == (
        target["generation_refs"]
    )

    undone = service.revert_undo(
        root, revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"]
    )
    assert undone["ok"] is True
    if older_release:
        kernels.forget_the_cursor()
    assert kernels.left_with() == "science"
    # One that is started from here on is the branch's again.
    kernels.start("base")
    assert kernels.left_with() == "base"


def test_a_checkpoint_does_not_name_a_kernel_that_never_got_ready(kernels):
    def named():
        checkpoint = kernels.service.create_checkpoint(kernels.root)
        return checkpoint["generation_refs"]["python"]["generation_id"]

    first = kernels.start("base")
    assert named() == first

    # The app was closed meanwhile, or the start ran into an error.
    kernels.start("base", bootstrap={"status": "pending", "loaded_sidecars": []})
    assert named() == first
    broken = kernels.start("base", status="failed", error="no such module")
    assert named() == first

    # Somebody used it all the same.
    kernels.cell(broken)
    assert named() == broken


@pytest.mark.parametrize("record", [{"status": "agent_managed"}, {"view_only": True}])
def test_a_kernel_that_was_used_is_named_whatever_is_known_of_it(kernels, record):
    """Or nobody would hear that its variables cannot be restored."""

    used = kernels.start("base", bootstrap=record)
    kernels.cell(used)
    named = kernels.service.create_checkpoint(kernels.root)["generation_refs"]
    assert named["python"]["generation_id"] == used


def test_a_kernel_that_nobody_has_used_yet_is_named_again(kernels):
    """The second time it was not started since the last checkpoint."""

    kernels.cell(kernels.start("base"))
    kernels.start("science")
    assert [kernels.left_with(), kernels.left_with()] == ["science", "science"]


def test_an_environment_that_does_not_start_stays_chosen(kernels):
    kernels.start("base")
    assert kernels.left_with() == "base"
    kernels.store.update_frame(kernels.root, runtime_env="science")
    kernels.start("science", status="failed", error="no such module")
    checkpoint = kernels.service.create_checkpoint(kernels.root)
    assert checkpoint["environment_pins"]["python"] == "science"
    assert "python" not in checkpoint["generation_refs"]


def test_a_fork_counts_its_own_kernels(kernels):
    """Its first checkpoint is the other branch's, with the kernels of that."""

    for _ in range(3):
        kernels.start("base")
    source = kernels.service.create_checkpoint(kernels.root)
    for branch in ("br-one", "br-two"):
        kernels.service.fork_branch(
            kernels.root,
            from_checkpoint_id=source["checkpoint_id"],
            branch_id=branch,
            name=branch,
        )
    assert kernels.left_with("br-one") == "base"
    # Before the branch has a checkpoint of its own, and after.
    kernels.start("science", branch="br-two")
    kernels.start("science", branch="br-one")
    assert kernels.left_with("br-two") == "science"
    assert kernels.left_with("br-one") == "science"
    assert kernels.left_with() == "base"


@pytest.mark.parametrize(
    "change",
    [
        lambda k: (k.workspace / "notes.txt").write_text("450 nm", encoding="utf-8"),
        _Kernels.register,
        lambda k: k.store.add_message(root_frame_id=k.root, role="user", content="?"),
        _Kernels.cell,
        lambda k: k.store.set_permission_rule(
            scope="conversation", scope_id=k.root, tool="bash", decision="ask"
        ),
        lambda k: k.store.set_capability_enabled(
            "skill", "notes", True, scope="session", scope_id=k.root
        ),
        lambda k: k.start("science"),
        lambda k: k.start("base", runtime_version="3.13"),
        lambda k: k.store.add_memory(content="450 nm", project_id="default"),
    ],
    ids=[
        "a file that nobody registered",
        "a version with the same bytes",
        "a message",
        "a Cell",
        "a rule",
        "a skill",
        "a kernel of another environment",
        "a kernel of the environment after an update",
        "a memory",
    ],
)
def test_a_branch_is_kept_once_more_only_when_something_changed(kernels, change):
    def left():
        checkpoint = kernels.service.leave_branch(kernels.root, kernels.root)
        return checkpoint["checkpoint_id"]

    kernels.start("base")
    kernels.register()
    first = left()
    # The kernel that a switch starts is a new one, and started the same.
    kernels.start("base")
    assert left() == first

    change(kernels)
    second = left()
    assert second != first
    assert left() == second


def test_a_branch_without_a_kernel_is_kept_with_the_environment_chosen_for_it(kernels):
    kernels.service.leave_branch(kernels.root, kernels.root)
    kernels.store.update_frame(kernels.root, runtime_env="science")
    left = kernels.service.leave_branch(kernels.root, kernels.root)
    assert left["environment_pins"]["python"] == "science"
