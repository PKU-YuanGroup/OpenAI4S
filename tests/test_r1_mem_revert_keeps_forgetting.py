"""R1-MEM-28: a checkpoint revert does not bring back a forgotten memory.

A revert undoes the session's own memory changes since the checkpoint, and
the agent's ``memory_forget`` was one of them: a person had the agent forget
"Uses Seurat for single-cell clustering.", later reverted the session to a
checkpoint from before that turn to redo an analysis, and the memory was
``confirmed`` again -- back in every prompt. A branch switch did the same.
A memory that is forgotten now is left as it is by every restore: not put
back in effect, and not deleted either (the capture keeps comparing against
it). Its undo is still the way back. The session's other own changes are
still undone.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.host import memory as memory_service
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.server.session_domain import SessionDomainService
from openai4s.store import Store

FACT = "Uses Seurat for single-cell clustering."


@pytest.fixture
def lab(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    root = store.new_frame(project_id="lab", kind="turn", status="ready")
    service = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    yield store, root, service
    store.close()


def _sink(store, root):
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


def _forget(store, root, memory_id):
    result = memory_service.forget(
        store, root, {"memory_id": memory_id}, on_step=_sink(store, root)
    )
    assert result["ok"], result


def _remember(store, root, text):
    result = memory_service.remember(
        store, root, text, "facts", root_frame_id=root, on_step=_sink(store, root)
    )
    assert result.get("ok") and not result.get("duplicate"), result
    return result["memory_id"]


def _rows(store):
    return {
        row["memory_id"]: (row["status"], row["content"])
        for row in store.memories.candidates(["lab"])
    }


def test_a_revert_to_before_the_forget_leaves_it_forgotten(lab):
    store, root, service = lab
    kept = store.add_memory(project_id="lab", content=FACT)
    before = service.create_checkpoint(root, reason="before")
    _forget(store, root, kept["memory_id"])
    added = _remember(store, root, "Reads are paired-end 2x150.")

    reverted = service.revert_apply(root, target_checkpoint_id=before["checkpoint_id"])

    assert _rows(store) == {kept["memory_id"]: ("forgotten", FACT)}
    assert added not in _rows(store)  # the session's own remember is undone
    memory = reverted["projection"]["session_state"]["memory"]
    assert (memory["undone"], memory["left_as_is"]) == (1, 1)

    undone = service.revert_undo(
        root, revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"]
    )
    assert undone["ok"] is True
    assert _rows(store) == {
        kept["memory_id"]: ("forgotten", FACT),
        added: ("confirmed", "Reads are paired-end 2x150."),
    }
    # The forget's own undo still brings it back.
    store.memories.restore(kept["memory_id"], "lab")
    assert _rows(store)[kept["memory_id"]] == ("confirmed", FACT)


def test_a_memory_remembered_then_forgotten_is_not_deleted_by_the_revert(
    lab, monkeypatch
):
    store, root, service = lab
    before = service.create_checkpoint(root, reason="before")
    mine = _remember(store, root, FACT)
    _forget(store, root, mine)

    service.revert_apply(root, target_checkpoint_id=before["checkpoint_id"])

    # Kept as forgotten, so a later capture of the same line proposes nothing.
    assert _rows(store) == {mine: ("forgotten", FACT)}
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)
    reply = json.dumps(
        [
            {
                "text": FACT,
                "lifetime": "durable",
                "category": "project",
                "scope": "project",
                "action": "add",
                "into": None,
            }
        ]
    )
    capture = MemoryAutoCapture(
        store=lambda: store,
        chat_call=lambda messages, cfg, **kwargs: {"content": reply, "usage": {}},
    )
    later = store.new_frame(project_id="lab", kind="turn", status="ready")
    message = "We cluster all single-cell data with Seurat in this project."
    assert capture.capture(later, "lab", message, object()) == []
    assert _rows(store) == {mine: ("forgotten", FACT)}


def test_a_branch_switch_to_before_the_forget_leaves_it_forgotten(lab):
    store, root, service = lab
    kept = store.add_memory(project_id="lab", content=FACT)
    before = service.create_checkpoint(root, reason="before")
    _forget(store, root, kept["memory_id"])
    service.create_checkpoint(root, reason="after")
    branch = store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=before["checkpoint_id"],
        branch_id="branch-before",
    )

    store.activate_session_branch_checkpoint(
        root_frame_id=root,
        branch_id=branch["branch_id"],
        checkpoint_id=before["checkpoint_id"],
        expected_current_branch_id=root,
    )

    assert _rows(store) == {kept["memory_id"]: ("forgotten", FACT)}
