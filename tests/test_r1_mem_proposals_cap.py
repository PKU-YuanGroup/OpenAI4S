"""R1-MEM: proposals nobody asked for do not take the slots of kept memories.

A scope holds at most ``MAX_MEMORIES_PER_SCOPE`` live memories. Since H-40 and
H-46 the automatic capture (up to 3 per call) and every completed turn's
project facts (up to 5, with no daily allowance) add ``pending`` / ``held``
rows, and those were counted against the same limit. An unattended run could
fill a project with proposals; then every ``host.remember`` and every
Memory-page save there was refused with "already holds 200 live memories;
delete one first", while the page listed only the few memories in effect.

A kept memory now competes only with kept memories; a proposal still competes
with everything not dismissed, so proposals stay bounded.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config
from openai4s.host import memory as memory_service
from openai4s.memory_budget import MAX_MEMORIES_PER_SCOPE
from openai4s.storage.memories import MemoryLimitError
from openai4s.store import get_store


def _session(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    for name in ("alpha", "beta"):
        store.create_project(name=name, description="", context="")
    ids = {p["name"]: p["project_id"] for p in store.list_projects()}
    frame = store.new_frame(kind="turn", project_id=ids["alpha"], status="ready")
    return store, ids["alpha"], ids["beta"], frame


def _propose(store, scope, count, *, status="pending"):
    return [
        store.add_memory(
            content=f"Proposed fact number {index}",
            block="project",
            project_id=scope,
            source="auto",
            status=status,
            evidence=["f-earlier"],
        )
        for index in range(count)
    ]


def _code(call):
    with pytest.raises(MemoryLimitError) as caught:
        call()
    return caught.value.code


def test_a_scope_full_of_proposals_still_takes_what_a_person_or_agent_keeps(
    tmp_path,
):
    store, alpha, _beta, frame = _session(tmp_path)
    _propose(store, alpha, MAX_MEMORIES_PER_SCOPE)

    saved = store.add_memory(content="Reference gene is ACTB", project_id=alpha)
    remembered = memory_service.remember(store, frame, "Plates are 384-well")

    assert saved["status"] == "confirmed"
    assert remembered.get("ok") is True and "error" not in remembered
    assert len(store.list_memories(alpha)) == 2


def test_proposals_stay_bounded(tmp_path):
    store, alpha, _beta, _frame = _session(tmp_path)
    _propose(store, alpha, MAX_MEMORIES_PER_SCOPE - 1, status="held")
    store.add_memory(content="Kept by the person", project_id=alpha)

    assert _code(lambda: _propose(store, alpha, 1)) == "memory_scope_full"


def test_keeping_a_proposal_respects_the_limit_of_kept_memories(tmp_path, monkeypatch):
    from openai4s.storage import memories as memories_mod

    store, alpha, _beta, _frame = _session(tmp_path)
    (proposal,) = _propose(store, alpha, 1)
    monkeypatch.setattr(memories_mod, "MAX_MEMORIES_PER_SCOPE", 2)
    store.add_memory(content="First kept", project_id=alpha)
    store.add_memory(content="Second kept", project_id=alpha)

    assert (
        _code(
            lambda: store.memories.set_status(proposal["memory_id"], alpha, "confirmed")
        )
        == "memory_scope_full"
    )
    # Dismissing is never refused.
    store.memories.set_status(proposal["memory_id"], alpha, "dismissed")


def test_restore_and_move_count_only_what_competes(tmp_path):
    store, alpha, beta, _frame = _session(tmp_path)
    kept = store.add_memory(content="Kept in alpha", project_id=alpha)
    forgotten = store.add_memory(content="Forgotten in alpha", project_id=alpha)
    store.memories.forget(forgotten["memory_id"], alpha)
    _propose(store, alpha, MAX_MEMORIES_PER_SCOPE - 1)
    _propose(store, beta, MAX_MEMORIES_PER_SCOPE)

    # The agent's forget is undone although alpha is full of proposals.
    assert store.memories.restore(forgotten["memory_id"], alpha)["status"] == (
        "confirmed"
    )
    # A kept memory moves into a project full of proposals; a proposal does not.
    assert (
        store.memories.move(kept["memory_id"], alpha, to_project_id=beta)["project_id"]
        == beta
    )
    pending = store.memories.review(alpha)["pending"][0]
    assert (
        _code(
            lambda: store.memories.move(pending["memory_id"], alpha, to_project_id=beta)
        )
        == "memory_scope_full"
    )
