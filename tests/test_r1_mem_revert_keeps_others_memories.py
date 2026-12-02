"""R1-MEM: a revert undoes this session's own memory changes and nothing else.

A checkpoint stores the project's memories, and restoring it (a revert, its
undo, a branch switch) used to put the whole project's memory set back as it
was: what OTHER sessions of the project proposed and a person kept since, what
a person typed or corrected on the Memory page -- all deleted or rewritten by
one session's revert. Now a restore changes a memory only when the difference
is this session's own doing: its agent's ``remember`` / ``memory_update`` /
``memory_forget`` (recorded as ``memory`` steps), its own undecided proposals,
and what an earlier restore of the same session wrote. R1-MEM-28: except a
forget -- a memory that is forgotten now is never put back by a restore.
"""

from __future__ import annotations

from openai4s.host import memory as memory_service
from openai4s.server.session_domain import SessionDomainService
from openai4s.store import Store


def _session(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Science", project_id="science")
    root = store.new_frame(project_id="science", kind="turn", status="ready")
    other = store.new_frame(project_id="science", kind="turn", status="ready")
    service = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    return store, root, other, service


def _steps(store, root):
    """The gateway's step sink: each memory change is a stored `memory` step."""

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

    return sink


def _remember(store, root, text):
    result = memory_service.remember(
        store, root, text, "facts", root_frame_id=root, on_step=_steps(store, root)
    )
    assert result.get("ok") and not result.get("duplicate"), result
    return result["memory_id"]


def _rows(store):
    return {
        row["memory_id"]: (row["status"], row["content"])
        for row in store.memories.candidates(["science"])
    }


def test_a_revert_leaves_what_other_sessions_and_a_person_did(tmp_path):
    store, root, other, service = _session(tmp_path)
    older = store.add_memory(project_id="science", content="Plates are 384-well")
    first = service.create_checkpoint(root, reason="first")
    # Another session proposes a convention and a person keeps it.
    kept = store.add_memory(
        project_id="science",
        content="Counts are TPM-normalised",
        source="auto",
        status="pending",
        evidence=[other],
    )
    store.memories.set_status(kept["memory_id"], "science", "confirmed")
    # A person types one on the Memory page and corrects an older one.
    typed = store.add_memory(project_id="science", content="Use DESeq2 for DE")
    store.update_memory(
        older["memory_id"], project_id="science", content="Plates are 96-well"
    )

    reverted = service.revert_apply(root, target_checkpoint_id=first["checkpoint_id"])

    assert reverted["ok"] is True
    assert _rows(store) == {
        older["memory_id"]: ("confirmed", "Plates are 96-well"),
        kept["memory_id"]: ("confirmed", "Counts are TPM-normalised"),
        typed["memory_id"]: ("confirmed", "Use DESeq2 for DE"),
    }
    memory = reverted["projection"]["session_state"]["memory"]
    assert memory["undone"] == 0
    assert memory["left_as_is"] == 3
    store.close()


def test_a_revert_undoes_this_sessions_own_changes_and_its_undo_redoes_them(
    tmp_path,
):
    store, root, other, service = _session(tmp_path)
    person = store.add_memory(project_id="science", content="Plates are 384-well")
    early = _remember(store, root, "Reads are paired-end")
    first = service.create_checkpoint(root, reason="first")

    late = _remember(store, root, "Reference genome is hg38")
    sink = _steps(store, root)
    memory_service.update(
        store,
        root,
        {"memory_id": early, "content": "Reads are paired-end 2x150"},
        on_step=sink,
    )
    memory_service.forget(store, root, {"memory_id": person["memory_id"]}, on_step=sink)
    proposal = store.add_memory(
        project_id="science",
        content="Samples are from cohort B",
        source="auto",
        status="pending",
        evidence=[root],
    )
    theirs = store.add_memory(
        project_id="science",
        content="Figures use 600 dpi",
        source="auto",
        status="pending",
        evidence=[other],
    )
    after = _rows(store)

    reverted = service.revert_apply(root, target_checkpoint_id=first["checkpoint_id"])

    assert _rows(store) == {
        # R1-MEM-28: what the session forgot stays forgotten.
        person["memory_id"]: ("forgotten", "Plates are 384-well"),
        early: ("confirmed", "Reads are paired-end"),
        theirs["memory_id"]: ("pending", "Figures use 600 dpi"),
    }
    assert reverted["projection"]["session_state"]["memory"]["undone"] == 3
    assert proposal["memory_id"] not in _rows(store)
    assert late not in _rows(store)

    undone = service.revert_undo(
        root, revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"]
    )

    assert undone["ok"] is True
    assert _rows(store) == after
    store.close()


def test_a_branch_switch_leaves_another_sessions_kept_memory(tmp_path):
    store, root, other, service = _session(tmp_path)
    empty = service.create_checkpoint(root, reason="empty")
    mine = _remember(store, root, "Reference genome is hg38")
    service.create_checkpoint(root, reason="later")
    theirs = store.add_memory(
        project_id="science",
        content="Counts are TPM-normalised",
        source="auto",
        status="pending",
        evidence=[other],
    )
    store.memories.set_status(theirs["memory_id"], "science", "confirmed")
    branch = store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=empty["checkpoint_id"],
        branch_id="branch-empty",
    )

    store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=branch["branch_id"],
        checkpoint_id=empty["checkpoint_id"],
        expected_current_branch_id=root,
    )

    assert _rows(store) == {
        theirs["memory_id"]: ("confirmed", "Counts are TPM-normalised")
    }
    assert mine not in _rows(store)
    store.close()
