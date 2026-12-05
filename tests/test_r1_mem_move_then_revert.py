"""R1-MEM: a memory moved to another scope does not break an earlier revert.

H-47 lets the Memory page move a memory out of a project. A checkpoint taken
before the move still listed it, and the checkpoint restore refused that row
as "a foreign identity": every revert (and branch switch) to an earlier
checkpoint of every session in the project raised, after the workspace had
already been restored, and left the session behind the revert barrier
(view-only, 423). The moved memory now stays where it was moved.
"""

from __future__ import annotations

from openai4s.server.session_domain import SessionDomainService
from openai4s.storage.snapshots import revert_recovery_setting_key
from openai4s.store import Store


def _session(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Science", project_id="science")
    store.create_project(name="Other", project_id="other")
    root = store.new_frame(project_id="science", kind="turn", status="ready")
    service = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    return store, root, service


def test_a_revert_after_moving_a_memory_to_about_you_succeeds(tmp_path):
    store, root, service = _session(tmp_path)
    kept = store.add_memory(project_id="science", block="fact", content="Kept here")
    moved = store.add_memory(
        project_id="science", block="user", content="I am a postdoc"
    )
    first = service.create_checkpoint(root, reason="first")
    store.memories.move(moved["memory_id"], "science", to_project_id="global")

    reverted = service.revert_apply(root, target_checkpoint_id=first["checkpoint_id"])

    assert reverted["ok"] is True
    assert reverted["projection"]["session_state"]["applied"] is True
    # Not locked behind the revert barrier.
    assert store.get_setting(revert_recovery_setting_key(root)) is None
    # The moved memory stays where it was moved, once.
    rows = store.memories.candidates(["science", "global"])
    assert sorted((row["memory_id"], row["project_id"]) for row in rows) == sorted(
        [(kept["memory_id"], "science"), (moved["memory_id"], "global")]
    )
    store.close()


def test_a_branch_switch_after_moving_a_memory_to_another_project_succeeds(
    tmp_path,
):
    store, root, service = _session(tmp_path)
    moved = store.add_memory(project_id="science", content="Plates are 384-well")
    first = service.create_checkpoint(root, reason="first")
    store.memories.move(moved["memory_id"], "science", to_project_id="other")

    projection = store.restore_checkpoint_state_snapshot(
        checkpoint_id=first["checkpoint_id"],
        root_frame_id=root,
        project_id="science",
    )

    assert projection["applied"] is True
    assert [m["memory_id"] for m in store.list_memories("other")] == [
        moved["memory_id"]
    ]
    assert store.memories.candidates(["science"]) == []
    store.close()
