"""Durable plan/review/memory state bound to immutable checkpoints."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading

import pytest

from openai4s.server.session_domain import SessionDomainService
from openai4s.storage.checkpoint_state import (
    CheckpointStateRepository,
    _comment_place,
)
from openai4s.store import Store


def _session(tmp_path):
    database = tmp_path / "openai4s.db"
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    store = Store(database)
    store.create_project(name="Checkpoint state", project_id="science")
    root = store.new_frame(project_id="science", kind="turn", status="ready")
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    return database, workspace, store, root, service


def _agent_memory(store: Store, root: str, verb: str, **spec) -> str:
    """A memory change by this session's agent, recorded as the gateway does.

    A restore undoes only the session's own memory changes (R1-MEM): those
    are the agent's, stored as `memory` steps.
    """
    from openai4s.host import memory as memory_service

    def sink(event):
        if event.get("phase") == "begin":
            store.add_step(
                step_id=event["step_id"],
                frame_id=root,
                kind=event["kind"],
                title=event.get("title"),
                input=event.get("input"),
            )
        else:
            store.update_step(
                event["step_id"],
                status=event.get("status"),
                output=event.get("output"),
                summary=event.get("summary"),
            )

    if verb == "remember":
        result = memory_service.remember(
            store,
            root,
            spec["content"],
            spec.get("block"),
            root_frame_id=root,
            on_step=sink,
        )
    else:
        result = getattr(memory_service, verb)(store, root, spec, on_step=sink)
    assert result.get("ok"), result
    return str(result["memory_id"])


def _memory_ids(store: Store) -> list[str]:
    return [row["memory_id"] for row in store.list_memories(project_id="science")]


def _forgotten_ids(store: Store) -> list[str]:
    return [
        row["memory_id"]
        for row in store.memories.candidates(["science"])
        if row["status"] == "forgotten"
    ]


def _review_step(store: Store, root: str, step_id: str, verdict: str) -> None:
    store.add_step(
        step_id=step_id,
        frame_id=root,
        kind="review",
        title="Reviewer",
        input={"mode": "manual", "model": "review-model"},
        status="running",
    )
    store.update_step(
        step_id,
        status="done",
        output={"verdict": verdict, "issues": []},
        summary=f"Review {verdict}",
    )


def _annotation(
    store: Store, root: str, workspace, body: str, name: str = "review.png", **place
) -> dict:
    path = workspace / name
    path.write_bytes(b"review-image")
    artifact = store.save_artifact(
        path=str(path),
        filename=path.name,
        content_type="image/png",
        size_bytes=path.stat().st_size,
        checksum=hashlib.sha256(path.read_bytes()).hexdigest(),
        frame_id=root,
        root_frame_id=root,
        project_id="science",
    )
    return store.add_annotation(
        root_frame_id=root,
        artifact_id=artifact["artifact_id"],
        artifact_name=path.name,
        rel_x=0.25,
        rel_y=0.75,
        body=body,
        **place,
    )


def test_checkpoint_state_schema_migrates_pre_quarantine_table(tmp_path):
    connection = sqlite3.connect(tmp_path / "legacy-state.db")
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE checkpoint_state_snapshots("
        "checkpoint_id TEXT PRIMARY KEY,root_frame_id TEXT NOT NULL,"
        "branch_id TEXT NOT NULL,project_id TEXT NOT NULL,"
        "schema_version INTEGER NOT NULL,state_json TEXT NOT NULL,"
        "state_sha256 TEXT NOT NULL,source_checkpoint_id TEXT,"
        "created_at INTEGER NOT NULL)"
    )
    connection.commit()

    CheckpointStateRepository(
        connection,
        threading.RLock(),
        clock_ms=lambda: 1,
    )

    columns = {
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(checkpoint_state_snapshots)"
        ).fetchall()
    }
    assert {"trust_state", "import_source_sha256"} <= columns
    connection.close()


def test_checkpoint_captures_full_structured_state_and_survives_reopen(tmp_path):
    database, workspace, store, root, service = _session(tmp_path)
    plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="Protein design",
        rationale="Preserve the complete rationale",
        confidence="high",
        steps=[
            {
                "id": "s1",
                "title": "Generate",
                "detail": "Generate candidates",
                "deliverables": ["sequences.csv"],
            }
        ],
    )
    store.set_plan_step_status(plan["plan_id"], "s1", "completed", "done")
    memory = store.add_memory(
        project_id="science",
        block="facts",
        content="The active scaffold is 2XYZ.",
    )
    _review_step(store, root, "review-first", "pass")
    store.set_setting(f"review:auto:{root}", "1")
    store.set_setting(f"review:model:{root}", "review-model")
    annotation = _annotation(store, root, workspace, "Inspect this active site")

    checkpoint = service.create_checkpoint(root, reason="full_state")
    snapshot = store.get_checkpoint_state_snapshot(
        checkpoint["checkpoint_id"], include_state=True
    )

    assert snapshot is not None
    assert snapshot["counts"] == {
        "plans": 1,
        "review_steps": 1,
        "annotations": 1,
        "memories": 1,
    }
    state = snapshot["state"]
    assert state["plans"][0]["rationale"] == "Preserve the complete rationale"
    assert state["plans"][0]["steps"][0]["deliverables"] == ["sequences.csv"]
    assert state["plans"][0]["step_status"]["s1"]["note"] == "done"
    assert state["review"]["steps"][0]["output"]["verdict"] == "pass"
    assert state["review"]["settings"]["auto_review"]["value"] == "1"
    assert (
        state["review"]["annotations"][0]["annotation_id"]
        == annotation["annotation_id"]
    )
    # The snapshot keeps the table's columns; G-125's `source` is derived from
    # the id when a row is read, so it is compared through the id.
    # H-40: with its review state, so a restore cannot confirm a pending row.
    assert state["memory"]["entries"] == [
        {
            **{key: value for key, value in memory.items() if key != "source"},
            "evidence": None,
            "replaces": None,  # R1-MEM-12: only a proposed correction has one
        }
    ]
    digest = snapshot["state_sha256"]
    store.close()

    reopened = Store(database)
    durable = reopened.get_checkpoint_state_snapshot(
        checkpoint["checkpoint_id"], include_state=True
    )
    assert durable is not None
    assert durable["state_sha256"] == digest
    assert durable["state"] == state
    with pytest.raises(PermissionError, match="checkpoint_state_snapshots"):
        reopened.query("SELECT * FROM checkpoint_state_snapshots")
    reopened.close()


def test_revert_restart_and_undo_restore_plan_review_and_memory(tmp_path):
    database, workspace, store, root, service = _session(tmp_path)
    plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="First plan",
        rationale="first rationale",
        confidence="medium",
        steps=[{"id": "s1", "title": "First step"}],
    )
    first_id = _agent_memory(
        store, root, "remember", content="first memory", block="facts"
    )
    _review_step(store, root, "review-first", "pass")
    store.set_setting(f"review:auto:{root}", "0")
    store.set_setting(f"review:model:{root}", "first-reviewer")
    annotation = _annotation(store, root, workspace, "first annotation")
    first = service.create_checkpoint(root, reason="first")

    store.update_plan(
        plan["plan_id"],
        title="Second plan",
        rationale="second rationale",
        steps=[{"id": "s2", "title": "Second step"}],
        status="completed",
        step_status={"s2": {"status": "completed", "note": "second"}},
    )
    _agent_memory(store, root, "forget", memory_id=first_id)
    second_id = _agent_memory(
        store, root, "remember", content="second memory", block="facts"
    )
    store.update_step(
        "review-first",
        status="error",
        output={"verdict": "issues", "issues": [{"title": "second"}]},
        summary="Second review state",
    )
    _review_step(store, root, "review-second", "issues")
    store.set_setting(f"review:auto:{root}", "1")
    store.set_setting(f"review:model:{root}", "second-reviewer")
    store.update_annotation(annotation["annotation_id"], body="second annotation")
    service.create_checkpoint(root, reason="second")

    reverted = service.revert_apply(
        root,
        target_checkpoint_id=first["checkpoint_id"],
    )
    assert reverted["ok"] is True
    assert reverted["projection"]["session_state"]["applied"] is True
    assert reverted["projection"]["partial"] is False
    revert_checkpoint_id = reverted["checkpoint"]["checkpoint_id"]
    cloned = store.get_checkpoint_state_snapshot(revert_checkpoint_id)
    assert cloned["source_checkpoint_id"] == first["checkpoint_id"]
    assert store.get_plan(plan["plan_id"])["title"] == "First plan"
    assert store.get_plan(plan["plan_id"])["steps"][0]["id"] == "s1"
    # R1-MEM-28: the second memory is undone, but the forgotten first one
    # stays forgotten -- a revert does not bring back what was forgotten.
    assert _memory_ids(store) == []
    assert _forgotten_ids(store) == [first_id]
    reviews = [item for item in store.list_steps(root) if item["kind"] == "review"]
    assert [item["step_id"] for item in reviews] == ["review-first"]
    assert reviews[0]["output"]["verdict"] == "pass"
    assert store.get_setting(f"review:auto:{root}") == "0"
    assert store.get_setting(f"review:model:{root}") == "first-reviewer"
    assert store.list_annotations(root)[0]["body"] == "first annotation"

    store.close()
    store = Store(database)
    service = SessionDomainService(
        store,
        data_dir=tmp_path,
        workspace=lambda _root, _branch: workspace,
    )
    assert store.get_plan(plan["plan_id"])["title"] == "First plan"
    assert _memory_ids(store) == []
    assert _forgotten_ids(store) == [first_id]

    undone = service.revert_undo(
        root,
        revert_checkpoint_id=revert_checkpoint_id,
    )
    assert undone["ok"] is True
    assert undone["projection"]["session_state"]["applied"] is True
    restored_plan = store.get_plan(plan["plan_id"])
    assert restored_plan["title"] == "Second plan"
    assert restored_plan["steps"][0]["id"] == "s2"
    assert _memory_ids(store) == [second_id]
    reviews = [item for item in store.list_steps(root) if item["kind"] == "review"]
    assert [item["step_id"] for item in reviews] == [
        "review-first",
        "review-second",
    ]
    assert reviews[0]["output"]["verdict"] == "issues"
    assert store.get_setting(f"review:auto:{root}") == "1"
    assert store.get_setting(f"review:model:{root}") == "second-reviewer"
    assert store.list_annotations(root)[0]["body"] == "second annotation"
    assert (
        undone["checkpoint"]["metadata"]["reverted_to"]
        == reverted["undo_checkpoint_id"]
    )
    undo_state = store.get_checkpoint_state_snapshot(
        undone["checkpoint"]["checkpoint_id"]
    )
    assert undo_state["source_checkpoint_id"] == reverted["undo_checkpoint_id"]
    store.close()


def test_legacy_checkpoint_is_partial_and_preserves_live_state(tmp_path):
    _database, _workspace, store, root, service = _session(tmp_path)
    plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="At checkpoint",
        rationale="",
        confidence="low",
        steps=[{"id": "s1", "title": "One"}],
    )
    checkpoint = service.create_checkpoint(root, reason="legacy")
    with store._lock:
        store._conn.execute(
            "DELETE FROM checkpoint_state_snapshots WHERE checkpoint_id=?",
            (checkpoint["checkpoint_id"],),
        )
        store._conn.commit()
    store.update_plan(plan["plan_id"], title="Live state must survive")
    live_memory = store.add_memory(project_id="science", content="live memory")

    projection = store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=root,
        checkpoint_id=checkpoint["checkpoint_id"],
        expected_current_branch_id=root,
    )

    assert projection["partial"] is True
    assert projection["session_state"]["available"] is False
    assert projection["session_state"]["reason"] == (
        "legacy_checkpoint_without_domain_state_snapshot"
    )
    assert store.get_plan(plan["plan_id"])["title"] == "Live state must survive"
    assert store.list_memories(project_id="science") == [live_memory]
    store.close()


def test_branch_activation_restores_an_exact_empty_domain_state(tmp_path):
    _database, _workspace, store, root, service = _session(tmp_path)
    empty = service.create_checkpoint(root, reason="empty")

    store.create_plan(
        frame_id=root,
        project_id="science",
        title="Later plan",
        rationale="",
        confidence="high",
        steps=[{"id": "s1", "title": "Later"}],
    )
    _agent_memory(store, root, "remember", content="later memory")
    _review_step(store, root, "review-later", "pass")
    store.set_setting(f"review:auto:{root}", "1")
    service.create_checkpoint(root, reason="later")
    branch = store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=empty["checkpoint_id"],
        branch_id="branch-empty",
    )

    projection = store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=branch["branch_id"],
        checkpoint_id=empty["checkpoint_id"],
        expected_current_branch_id=root,
    )

    assert projection["current_branch_id"] == "branch-empty"
    assert projection["session_state"]["plans"]["count"] == 0
    assert projection["session_state"]["review"]["step_count"] == 0
    assert projection["session_state"]["memory"]["count"] == 0
    assert store.get_plan_by_frame(root) is None
    assert store.list_memories(project_id="science") == []
    assert [step for step in store.list_steps(root) if step["kind"] == "review"] == []
    assert store.get_setting(f"review:auto:{root}") is None
    store.close()


def test_what_a_deleted_file_took_with_it_does_not_keep_a_checkpoint_shut(tmp_path):
    _database, workspace, store, root, service = _session(tmp_path)
    pin = _annotation(store, root, workspace, "look here")
    kept = _annotation(store, root, workspace, "and here", "kept.png")
    plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="Plan",
        rationale="",
        confidence="high",
        steps=[{"id": "s1", "title": "One"}],
        artifact_id=pin["artifact_id"],
    )
    checkpoint = service.create_checkpoint(root, reason="before")
    store.delete_artifact(pin["artifact_id"])
    assert store.get_plan(plan["plan_id"])["artifact_id"] is None

    projection = store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=root,
        checkpoint_id=checkpoint["checkpoint_id"],
    )

    assert projection["artifacts"]["missing"] == ["review.png"]
    assert projection["session_state"]["review"]["annotation_count"] == 1
    assert [row["annotation_id"] for row in store.list_annotations(root)] == [
        kept["annotation_id"]
    ]
    # The plan is as it was right after the deletion: there, without the file.
    assert projection["session_state"]["plans"]["count"] == 1
    assert store.get_plan(plan["plan_id"])["artifact_id"] is None
    store.close()


def test_a_checkpoint_tells_whether_it_has_the_state_as_it_is(tmp_path):
    _database, workspace, store, root, service = _session(tmp_path)
    head = service.create_checkpoint(root)["checkpoint_id"]
    assert store.checkpoint_state_is_current(head) is True
    assert store.checkpoint_state_is_current("cp-of-nobody") is False

    changes = [
        lambda: _annotation(store, root, workspace, "look here"),
        lambda: _review_step(store, root, "step-1", "pass"),
        lambda: _agent_memory(store, root, "remember", content="450 nm"),
        lambda: store.set_setting(f"review:auto:{root}", "0"),
    ]
    for change in changes:
        change()
        assert store.checkpoint_state_is_current(head) is False
        head = service.create_checkpoint(root)["checkpoint_id"]
        assert store.checkpoint_state_is_current(head) is True
    store.close()


def test_a_comment_keeps_its_place_on_a_page(tmp_path):
    """The agent is told the passage, and not a point of a picture."""

    _database, workspace, store, root, service = _session(tmp_path)
    place = {"kind": "pdf", "locator": '{"page": 3, "quote": "3.2 uM"}'}
    _annotation(store, root, workspace, "of which plate?", "paper.pdf", **place)
    before = store.list_annotations(root)
    assert place.items() <= before[0].items()
    target = service.create_checkpoint(root)["checkpoint_id"]
    _annotation(store, root, workspace, "another", "other.png")
    service.create_checkpoint(root)

    service.revert_apply(root, target_checkpoint_id=target)
    assert store.list_annotations(root) == before
    store.close()


@pytest.mark.parametrize(
    "written, place",
    [
        ({"kind": "html", "locator": '{"quote":"IC50"}'}, ("html", '{"quote":"IC50"}')),
        ({}, (None, None)),
        ({"kind": 3, "locator": {"quote": "IC50"}}, (None, None)),
        ({"kind": "pdf", "locator": "{{{"}, ("pdf", None)),
        ({"kind": "pdf", "locator": "[1]"}, ("pdf", None)),
        ({"kind": "pdf", "locator": "[" * 200_000}, ("pdf", None)),
    ],
    ids=["page", "older", "not text", "not JSON", "not an object", "deep"],
)
def test_a_place_that_nobody_can_read_is_left_out(written, place):
    """A session package may have anything there."""

    assert _comment_place(written) == place


def test_corrupt_state_fails_closed_and_checkpoint_insert_is_atomic(
    monkeypatch, tmp_path
):
    _database, _workspace, store, root, service = _session(tmp_path)
    plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="Captured",
        rationale="",
        confidence="high",
        steps=[{"id": "s1", "title": "One"}],
    )
    checkpoint = service.create_checkpoint(root, reason="captured")
    store.update_plan(plan["plan_id"], title="Live mutation")
    with store._lock:
        store._conn.execute(
            "UPDATE checkpoint_state_snapshots SET state_json=? "
            "WHERE checkpoint_id=?",
            ('{"version":1,"plans":[]}', checkpoint["checkpoint_id"]),
        )
        store._conn.commit()

    with pytest.raises(ValueError, match="checksum|invalid"):
        store.activate_session_branch_checkpoint(
            root_frame_id=root,
            branch_id=root,
            checkpoint_id=checkpoint["checkpoint_id"],
            expected_current_branch_id=root,
        )
    assert store.get_plan(plan["plan_id"])["title"] == "Live mutation"

    original = store._checkpoint_states.capture_checkpoint

    def fail_capture(**_fields):
        raise RuntimeError("state capture failed")

    monkeypatch.setattr(store._checkpoint_states, "capture_checkpoint", fail_capture)
    with pytest.raises(RuntimeError, match="state capture failed"):
        service.create_checkpoint(root, reason="must_rollback")
    monkeypatch.setattr(store._checkpoint_states, "capture_checkpoint", original)
    assert [item["checkpoint_id"] for item in store.list_session_checkpoints(root)] == [
        checkpoint["checkpoint_id"]
    ]
    store.close()


def test_quarantined_import_remaps_all_identities_and_forces_review_off(tmp_path):
    _database, workspace, store, root, service = _session(tmp_path)
    source_plan = store.create_plan(
        frame_id=root,
        project_id="science",
        title="Exported plan",
        rationale="untrusted but structured",
        confidence="high",
        steps=[{"id": "s1", "title": "One"}],
    )
    source_memory = store.add_memory(
        project_id="science", block="facts", content="imported memory"
    )
    _review_step(store, root, "review-source", "pass")
    store.set_setting(f"review:auto:{root}", "1")
    store.set_setting(f"review:model:{root}", "source-reviewer")
    source_annotation = _annotation(store, root, workspace, "source annotation")
    source_artifact = store.get_artifact(source_annotation["artifact_id"])
    store.update_plan(
        source_plan["plan_id"], artifact_id=source_artifact["artifact_id"]
    )
    source_checkpoint = service.create_checkpoint(root, reason="export")
    envelope = store.get_checkpoint_state_snapshot(
        source_checkpoint["checkpoint_id"], include_state=True
    )
    changes_before_preflight = store._conn.total_changes
    preflight = store.validate_checkpoint_state_import(envelope)
    assert preflight["valid"] is True
    assert preflight["contains_bodies"] is False
    assert preflight["artifact_ids"] == [source_artifact["artifact_id"]]
    assert "state" not in preflight
    assert store._conn.total_changes == changes_before_preflight

    store.create_project(name="Imported", project_id="imported-project")
    imported_root = store.new_frame(
        project_id="imported-project", kind="turn", status="ready"
    )
    imported_path = workspace / "imported-review.png"
    imported_path.write_bytes(b"imported-review-image")
    imported_artifact = store.save_artifact(
        path=str(imported_path),
        filename=imported_path.name,
        content_type="image/png",
        size_bytes=imported_path.stat().st_size,
        checksum=hashlib.sha256(imported_path.read_bytes()).hexdigest(),
        frame_id=imported_root,
        root_frame_id=imported_root,
        project_id="imported-project",
    )
    imported_checkpoint = store.create_session_checkpoint(
        root_frame_id=imported_root,
        branch_id=imported_root,
        reason="imported",
        workspace_tree_id="b" * 64,
        capability_state={"version": 1, "states": []},
        permission_state={"conversation": []},
        metadata={"imported": True, "trust_state": "quarantined"},
    )

    projection = store.import_quarantined_checkpoint_state(
        envelope,
        checkpoint_id=imported_checkpoint["checkpoint_id"],
        root_frame_id=imported_root,
        branch_id=imported_root,
        project_id="imported-project",
        artifact_id_map={
            source_artifact["artifact_id"]: imported_artifact["artifact_id"]
        },
    )

    assert projection["trust_state"] == "quarantined_import"
    assert projection["quarantined"] is True
    assert projection["contains_bodies"] is False
    assert "state" not in projection
    listed = store.list_checkpoint_state_snapshots(imported_root)
    assert listed == [projection]
    imported = store.get_checkpoint_state_snapshot(
        imported_checkpoint["checkpoint_id"], include_state=True
    )
    state = imported["state"]
    imported_plan = state["plans"][0]
    imported_review = state["review"]["steps"][0]
    imported_annotation = state["review"]["annotations"][0]
    imported_memory = state["memory"]["entries"][0]
    assert imported_plan["plan_id"] != source_plan["plan_id"]
    assert imported_plan["frame_id"] == imported_root
    assert imported_plan["project_id"] == "imported-project"
    assert imported_plan["artifact_id"] == imported_artifact["artifact_id"]
    assert imported_review["step_id"] != "review-source"
    assert imported_review["frame_id"] == imported_root
    assert imported_annotation["annotation_id"] != source_annotation["annotation_id"]
    assert imported_annotation["artifact_id"] == imported_artifact["artifact_id"]
    assert imported_memory["memory_id"] != source_memory["memory_id"]
    assert imported_memory["project_id"] == "imported-project"
    assert state["review"]["settings"]["auto_review"] == {
        "present": True,
        "value": "0",
        "updated_at": state["review"]["settings"]["auto_review"]["updated_at"],
    }
    assert state["review"]["settings"]["reviewer_model"]["present"] is False

    activated = store.activate_session_branch_checkpoint(
        root_frame_id=imported_root,
        branch_id=imported_root,
        checkpoint_id=imported_checkpoint["checkpoint_id"],
        expected_current_branch_id=imported_root,
    )
    assert activated["session_state"]["trust_state"] == "quarantined_import"
    assert store.get_setting(f"review:auto:{imported_root}") == "0"
    assert store.get_setting(f"review:model:{imported_root}") is None
    assert store.get_plan_by_frame(imported_root)["plan_id"] == imported_plan["plan_id"]
    # R1-MEM: a restore writes back only a session's own memory changes. The
    # package importer writes an imported session's memories itself (from
    # memory.json), so an imported snapshot row is left to it and counted.
    assert store.list_memories(project_id="imported-project") == []
    assert activated["session_state"]["memory"]["left_as_is"] == 1
    store.close()


def test_quarantined_import_rejects_corruption_without_partial_state(tmp_path):
    _database, _workspace, store, root, service = _session(tmp_path)
    source = service.create_checkpoint(root, reason="source")
    envelope = store.get_checkpoint_state_snapshot(
        source["checkpoint_id"], include_state=True
    )
    envelope = {**envelope, "state_sha256": "0" * 64}

    store.create_project(name="Imported", project_id="imported-project")
    imported_root = store.new_frame(
        project_id="imported-project", kind="turn", status="ready"
    )
    target = store.create_session_checkpoint(
        root_frame_id=imported_root,
        branch_id=imported_root,
        reason="imported",
        workspace_tree_id="c" * 64,
        metadata={"imported": True},
    )

    with pytest.raises(ValueError, match="checksum"):
        store.import_quarantined_checkpoint_state(
            envelope,
            checkpoint_id=target["checkpoint_id"],
            root_frame_id=imported_root,
            branch_id=imported_root,
            project_id="imported-project",
        )
    assert store.get_checkpoint_state_snapshot(target["checkpoint_id"]) is None
    assert store.list_checkpoint_state_snapshots(imported_root) == []

    scoped = store.get_checkpoint_state_snapshot(
        source["checkpoint_id"], include_state=True
    )
    scoped_state = scoped["state"]
    scoped_state["memory"]["project_id"] = "another-project"
    scoped_body = json.dumps(
        scoped_state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    scoped = {
        **scoped,
        "state": scoped_state,
        "state_sha256": hashlib.sha256(scoped_body).hexdigest(),
    }
    before = store._conn.total_changes
    with pytest.raises(ValueError, match="project scope"):
        store.validate_checkpoint_state_import(scoped)
    assert store._conn.total_changes == before
    store.close()


def test_a_checkpoint_taken_mid_send_restores_a_pin_the_user_can_act_on(tmp_path):
    """The state a real restore used to leave behind, through the real service.

    A checkpoint can be taken while a turn is in flight, so the snapshot
    captures a pin that is `reserved` with a live holder. The request that held
    it does not survive the restore. Writing the raw pair back gives a pin no
    UI can free; writing the status without the holder -- which is what this
    did, because `reservation_id` was simply not in the INSERT -- gives
    `reserved` with a NULL holder, which is worse: `recover_stranded_admissions`
    matches on the holder, so the one pass built to clean this up cannot even
    see it. The comment is unreachable for the life of the session.
    """
    _database, workspace, store, root, service = _session(tmp_path)
    annotation = _annotation(store, root, workspace, "mid-flight comment")
    annotation_id = annotation["annotation_id"]

    admitted, claimed = store.reserve_with_admission(
        reservation_id="resv-midflight-checkpoint",
        root_frame_id=root,
        annotation_ids=[annotation_id],
    )
    assert admitted and len(claimed) == 1
    assert store.get_annotation(annotation_id)["status"] == "reserved"

    checkpoint = service.create_checkpoint(root, reason="taken mid-flight")
    # The snapshot is audit state and keeps the holder -- that is the record of
    # what was in flight when the checkpoint was taken.
    snapshot = store.get_checkpoint_state_snapshot(
        checkpoint["checkpoint_id"], include_state=True
    )
    captured = snapshot["state"]["review"]["annotations"][0]
    assert captured["status"] == "reserved"
    assert captured["reservation_id"] == "resv-midflight-checkpoint"

    store.restore_checkpoint_state_snapshot(
        checkpoint_id=checkpoint["checkpoint_id"],
        root_frame_id=root,
        project_id="science",
    )

    restored = store.get_annotation(annotation_id)
    assert restored["status"] == "open", restored
    assert restored["reservation_id"] is None, restored
    # The ledger is settled in the SAME transaction. Left non-terminal it
    # contradicted the pin it describes, and reconciliation derives from the
    # rows while the ledger is non-terminal -- so the answer changed from
    # `released` to `sent` the moment the user resolved that pin. The same
    # admission, two answers, the second reached by an ordinary review action.
    assert store.get_admission("resv-midflight-checkpoint")["state"] == "released"
    # And it is a pin the composer offers, which is the whole point.
    assert annotation_id in {
        row["annotation_id"]
        for row in store.list_annotations(root)
        if row["status"] == "open"
    }

    # A later review action cannot change what that admission is reported as.
    # While the ledger stayed non-terminal, reconciliation derived the state
    # from the pin -- so resolving it flipped the answer from `released` to
    # `sent`, and the user was told a turn had carried a comment it never saw.
    for after in ("resolved", "dismissed"):
        store.update_annotation(annotation_id, status=after)
        assert (
            store.get_admission("resv-midflight-checkpoint")["state"] == "released"
        ), after
    store.close()


def test_a_quarantined_import_activates_without_a_held_pin(tmp_path):
    """The real import path, end to end -- export, validate, remap, activate.

    An earlier version of this test forked a branch inside the *same* session
    and activated it. That exercises `activate_session_branch_checkpoint` and
    nothing else: no envelope, no identity remap, no quarantine, and the pin it
    checked was one this Store had reserved itself. It could not have failed
    for the reason it claimed to test, so it was evidence about branching
    labelled as evidence about import.

    Here the held pin is captured into an envelope in one session and imported
    into another, where every identity is remapped. Two claims, and they are
    about different sessions: the imported pin must arrive as something the
    receiving user can act on, and the *source* session must be untouched.

    The second is the root-scope claim. Restoring into the target settles the
    target's holders and nothing else -- the source session may still have a
    live turn holding that pin, and an import into an unrelated session has no
    standing to decide anything about it. So the source admission is asserted
    to remain exactly `reserved`, not "settled": writing it the other way round
    would assert the bug.
    """
    _database, workspace, store, root, service = _session(tmp_path)
    source_annotation = _annotation(store, root, workspace, "held when exported")
    source_pin = source_annotation["annotation_id"]
    source_artifact = store.get_artifact(source_annotation["artifact_id"])
    store.reserve_with_admission(
        reservation_id="resv-exported-while-held",
        root_frame_id=root,
        annotation_ids=[source_pin],
    )
    assert store.get_annotation(source_pin)["status"] == "reserved"

    source_checkpoint = service.create_checkpoint(root, reason="export while held")
    envelope = store.get_checkpoint_state_snapshot(
        source_checkpoint["checkpoint_id"], include_state=True
    )
    # The envelope is audit state and carries the holder -- that is the record
    # of what was in flight when it was taken.
    assert envelope["state"]["review"]["annotations"][0]["status"] == "reserved"
    assert store.validate_checkpoint_state_import(envelope)["valid"] is True

    store.create_project(name="Imported", project_id="imported-project")
    imported_root = store.new_frame(
        project_id="imported-project", kind="turn", status="ready"
    )
    imported_path = workspace / "imported-held.png"
    imported_path.write_bytes(b"imported-held-image")
    imported_artifact = store.save_artifact(
        path=str(imported_path),
        filename=imported_path.name,
        content_type="image/png",
        size_bytes=imported_path.stat().st_size,
        checksum=hashlib.sha256(imported_path.read_bytes()).hexdigest(),
        frame_id=imported_root,
        root_frame_id=imported_root,
        project_id="imported-project",
    )
    imported_checkpoint = store.create_session_checkpoint(
        root_frame_id=imported_root,
        branch_id=imported_root,
        reason="imported",
        workspace_tree_id="b" * 64,
        capability_state={"version": 1, "states": []},
        permission_state={"conversation": []},
        metadata={"imported": True, "trust_state": "quarantined"},
    )
    store.import_quarantined_checkpoint_state(
        envelope,
        checkpoint_id=imported_checkpoint["checkpoint_id"],
        root_frame_id=imported_root,
        branch_id=imported_root,
        project_id="imported-project",
        artifact_id_map={
            source_artifact["artifact_id"]: imported_artifact["artifact_id"]
        },
    )
    store.activate_session_branch_checkpoint(
        root_frame_id=imported_root,
        branch_id=imported_root,
        checkpoint_id=imported_checkpoint["checkpoint_id"],
        expected_current_branch_id=imported_root,
    )

    rows = store.list_annotations(imported_root)
    assert rows, "activation restored no annotations at all"
    for row in rows:
        assert row["annotation_id"] != source_pin, "identities were not remapped"
        assert row["status"] == "open", row
        assert row["reservation_id"] is None, row

    # The source session is untouched: its turn may still be holding that pin,
    # and an import into another session does not get to decide otherwise.
    source_ledger = store.get_admission("resv-exported-while-held")
    assert source_ledger["state"] == "reserved", source_ledger
    assert source_ledger["root_frame_id"] == root
    assert store.get_annotation(source_pin)["status"] == "reserved"

    # And no ledger row was invented for the target. An envelope carries no
    # ledger, and a correlation nothing produced would be believed by a
    # reconcile.
    assert (
        store.get_admission("resv-exported-while-held", root_frame_id=imported_root)
        is None
    )
    assert store.list_admissions(imported_root) == []
    store.close()


def test_an_activated_checkpoint_settles_the_admission_monotonically(tmp_path):
    """Branch activation restores inside its own atomic publication
    transaction rather than through the narrow repair facade, so it is a second
    entry into the same INSERT and needs its own assertion.

    Named for what it actually drives. It is a local fork and activate, and it
    is not evidence about import -- that is the test above.
    """
    _database, workspace, store, root, service = _session(tmp_path)
    annotation = _annotation(store, root, workspace, "held when captured")
    annotation_id = annotation["annotation_id"]
    store.reserve_with_admission(
        reservation_id="resv-branch-activation-1",
        root_frame_id=root,
        annotation_ids=[annotation_id],
    )
    checkpoint = service.create_checkpoint(root, reason="held")

    branch = store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        name="from a held checkpoint",
    )
    store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=branch["branch_id"],
        checkpoint_id=checkpoint["checkpoint_id"],
    )

    rows = store.list_annotations(root)
    assert rows, "activation restored no annotations at all"
    for row in rows:
        assert row["status"] != "reserved", row
        assert row["reservation_id"] is None, row
    assert store.get_admission("resv-branch-activation-1")["state"] == "released"

    # Monotonic: a later review action cannot rewrite that outcome.
    for after in ("resolved", "dismissed"):
        store.update_annotation(annotation_id, status=after)
        assert (
            store.get_admission("resv-branch-activation-1")["state"] == "released"
        ), after
    store.close()


def test_a_restore_does_not_rewrite_an_admission_that_already_sent(tmp_path):
    """The CAS half of the rule above.

    Settling the ledger on restore has to be a compare-and-set on the
    non-terminal states, not an assignment. A checkpoint taken *after* a send
    captures pins whose admission is already `sent`; stamping `released` over
    it would tell a client its comments were never taken, on the strength of a
    restore that has nothing to say about a turn that already finished.
    """
    _database, workspace, store, root, service = _session(tmp_path)
    annotation = _annotation(store, root, workspace, "already sent")
    annotation_id = annotation["annotation_id"]
    store.reserve_with_admission(
        reservation_id="resv-already-sent-restore",
        root_frame_id=root,
        annotation_ids=[annotation_id],
    )
    # Captured WHILE held, so the snapshot names this holder -- otherwise the
    # settle loop has nothing to iterate and the CAS is never reached, and the
    # test passes without exercising the property it is named for.
    checkpoint = service.create_checkpoint(root, reason="captured while held")
    captured = store.get_checkpoint_state_snapshot(
        checkpoint["checkpoint_id"], include_state=True
    )
    assert (
        captured["state"]["review"]["annotations"][0]["reservation_id"]
        == "resv-already-sent-restore"
    )

    # ...and only then does the turn finish. The holder is in the snapshot and
    # the ledger is terminal, which is exactly the pair the CAS exists for.
    store.finalize_annotations_sent(
        "resv-already-sent-restore",
        root_frame_id=root,
        expected_ids=[annotation_id],
        job_id="job-before-checkpoint",
    )
    assert store.get_admission("resv-already-sent-restore")["state"] == "sent"
    store.restore_checkpoint_state_snapshot(
        checkpoint_id=checkpoint["checkpoint_id"],
        root_frame_id=root,
        project_id="science",
    )

    ledger = store.get_admission("resv-already-sent-restore")
    assert ledger["state"] == "sent", ledger
    assert ledger["job_id"] == "job-before-checkpoint", ledger
    store.close()


def test_a_revert_settles_an_admission_taken_after_the_checkpoint(tmp_path):
    """The holder the snapshot cannot know about.

    A checkpoint taken while a pin is `open` records no holder for it. If a
    turn then reserves that pin and the session is reverted to that older
    checkpoint, the restore deletes the live `reserved` row -- and its ledger
    entry, which the snapshot never mentioned, was left `reserved` forever.
    Reserved against a pin that no longer exists: unreachable by any UI action,
    and permanently in flight to every recovery pass that goes looking.

    So the holders about to be overwritten are read before the delete and
    unioned with the snapshot's.
    """
    _database, workspace, store, root, service = _session(tmp_path)
    annotation = _annotation(store, root, workspace, "open when captured")
    annotation_id = annotation["annotation_id"]

    # Captured while it is open. The snapshot names no holder at all.
    checkpoint = service.create_checkpoint(root, reason="before the send")
    captured = store.get_checkpoint_state_snapshot(
        checkpoint["checkpoint_id"], include_state=True
    )
    assert captured["state"]["review"]["annotations"][0]["status"] == "open"
    assert captured["state"]["review"]["annotations"][0]["reservation_id"] is None

    # ...and only then is it claimed.
    store.reserve_with_admission(
        reservation_id="resv-taken-after-capture",
        root_frame_id=root,
        annotation_ids=[annotation_id],
    )
    assert store.get_admission("resv-taken-after-capture")["state"] == "reserved"

    store.restore_checkpoint_state_snapshot(
        checkpoint_id=checkpoint["checkpoint_id"],
        root_frame_id=root,
        project_id="science",
    )

    restored = store.get_annotation(annotation_id)
    assert restored["status"] == "open", restored
    assert restored["reservation_id"] is None, restored
    ledger = store.get_admission("resv-taken-after-capture")
    assert ledger["state"] == "released", ledger

    # Monotonic afterwards: a review action cannot flip that outcome.
    for after in ("resolved", "dismissed"):
        store.update_annotation(annotation_id, status=after)
        assert (
            store.get_admission("resv-taken-after-capture")["state"] == "released"
        ), after
    store.close()


def test_a_revert_settles_only_its_own_frames_admissions(tmp_path):
    """Scope. Reading the live holders before the delete must not reach past
    the frame being restored -- a neighbouring session's in-flight turn is none
    of this restore's business."""
    _database, workspace, store, root, service = _session(tmp_path)
    neighbour = store.new_frame(project_id="science", kind="turn", status="ready")
    mine = _annotation(store, root, workspace, "mine")
    theirs = store.add_annotation(
        root_frame_id=neighbour,
        artifact_id=mine["artifact_id"],
        artifact_name="review.png",
        rel_x=0.1,
        rel_y=0.1,
        body="theirs",
    )["annotation_id"]

    checkpoint = service.create_checkpoint(root, reason="mine only")
    store.reserve_with_admission(
        reservation_id="resv-mine-in-flight-0001",
        root_frame_id=root,
        annotation_ids=[mine["annotation_id"]],
    )
    store.reserve_with_admission(
        reservation_id="resv-theirs-in-flight-01",
        root_frame_id=neighbour,
        annotation_ids=[theirs],
    )

    store.restore_checkpoint_state_snapshot(
        checkpoint_id=checkpoint["checkpoint_id"],
        root_frame_id=root,
        project_id="science",
    )

    assert store.get_admission("resv-mine-in-flight-0001")["state"] == "released"
    # Untouched, and still holding.
    assert store.get_admission("resv-theirs-in-flight-01")["state"] == "reserved"
    assert store.get_annotation(theirs)["status"] == "reserved"
    store.close()
