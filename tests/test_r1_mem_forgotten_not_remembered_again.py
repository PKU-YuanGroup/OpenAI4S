"""R1-MEM-27: a forgotten memory is not saved back by the agent's ``remember``.

A person has the agent forget "Uses Seurat for single-cell clustering."
(``memory_forget``: the row becomes ``forgotten``). In the next session they
mention Seurat again, and the agent -- told to save "a lasting preference
or a fact about their work" -- calls ``host.remember`` with the same line.
``remember`` compared it only with memories in effect, so it saved a new
``confirmed`` row: the memory the person had removed was back in every
prompt, with no review. A near-duplicate of a forgotten memory in the
session's project or the global tier is now refused (a soft-fail naming the
forgotten id); the person brings it back with that change's undo.
"""

from __future__ import annotations

import pytest

from openai4s.host import memory as memory_service
from openai4s.store import Store

FACT = "Uses Seurat for single-cell clustering."


@pytest.fixture
def lab(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    store.create_project(name="Other", project_id="other")
    first = store.new_frame(project_id="lab", kind="turn", status="ready")
    second = store.new_frame(project_id="lab", kind="turn", status="ready")
    yield store, first, second
    store.close()


def _forget(store, frame, scope, text):
    row = store.add_memory(project_id=scope, content=text)
    assert memory_service.forget(store, frame, {"memory_id": row["memory_id"]})["ok"]
    return row["memory_id"]


def _remember(store, frame, text):
    return memory_service.remember(store, frame, text, "user", root_frame_id=frame)


def _in_effect(store):
    return [row["content"] for row in store.list_memories(project_id="lab")]


@pytest.mark.parametrize(
    "again",
    [
        FACT,
        "uses seurat for single-cell clustering",
        "Uses Seurat for single cell clustering.",
    ],
)
def test_the_next_session_does_not_save_it_back(lab, again):
    store, first, second = lab
    gone = _forget(store, first, "lab", FACT)

    result = _remember(store, second, again)

    assert result == {"error": memory_service.FORGOTTEN_NOTE.format(memory_id=gone)}
    assert _in_effect(store) == []
    (row,) = store.memories.candidates(["lab", "global"])
    assert (row["memory_id"], row["status"]) == (gone, "forgotten")


def test_a_forgotten_global_memory_is_not_saved_into_a_project(lab):
    store, first, second = lab
    gone = _forget(store, first, "global", FACT)
    assert gone in _remember(store, second, FACT)["error"]
    assert _in_effect(store) == []


def test_the_undo_still_brings_it_back(lab):
    store, first, second = lab
    gone = _forget(store, first, "lab", FACT)
    store.memories.restore(gone, "lab")
    assert _remember(store, second, FACT) == {
        "ok": True,
        "memory_id": gone,
        "duplicate": True,
    }
    assert _in_effect(store) == [FACT]


def test_a_different_fact_and_another_projects_forgetting_do_not_block(lab):
    store, first, second = lab
    _forget(store, first, "lab", FACT)
    elsewhere = store.add_memory(
        project_id="other", content="Reads are single-end 50 bp."
    )
    store.memories.forget(elsewhere["memory_id"], "other")

    assert _remember(store, second, "Uses Scanpy for spatial transcriptomics.")["ok"]
    assert _remember(store, second, "Reads are single-end 50 bp.")["ok"]
    assert sorted(_in_effect(store)) == [
        "Reads are single-end 50 bp.",
        "Uses Scanpy for spatial transcriptomics.",
    ]


def test_a_replaced_value_points_the_agent_at_memory_update(lab):
    store, _first, second = lab
    old = store.add_memory(project_id="lab", content="The FDR threshold is 0.05.")
    proposal = store.memories.add(
        project_id="lab",
        content="The FDR threshold is 0.01.",
        source="auto",
        status="pending",
        evidence=[second],
        replaces=old["memory_id"],
    )
    # R1-MEM-12: keeping the correction forgets the value it replaced.
    store.memories.set_status(proposal["memory_id"], "lab", "confirmed")

    refused = _remember(store, second, "The FDR threshold is 0.05.")["error"]
    assert old["memory_id"] in refused and "memory_update" in refused
    assert _in_effect(store) == ["The FDR threshold is 0.01."]
