"""H-47: a memory can be filed under another project or category.

The Memory page groups entries as "About you" (the global tier) and one group
per project. Before this, an entry saved in the wrong place could only be
deleted and typed again: PATCH changes the category but never the scope. The
move is one write, so the entry is never in two places and never in none.
"""

from __future__ import annotations

import pytest

from openai4s.storage import memories as memories_mod
from openai4s.storage.memories import MemoryLimitError
from openai4s.store import get_store
from tests.test_h45_memory_update_forget import _api


def _projects(store, *names):
    for name in names:
        store.create_project(name=name, description="", context="")
    ids = {p["name"]: p["project_id"] for p in store.list_projects()}
    return [ids[name] for name in names]


def test_a_memory_moves_to_another_project_and_category_in_one_write(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    alpha, beta = _projects(store, "alpha", "beta")
    row = store.add_memory(
        content="Plates are 384-well", block="fact", project_id=alpha
    )

    moved = store.memories.move(
        row["memory_id"], alpha, to_project_id=beta, block="project"
    )

    assert moved["memory_id"] == row["memory_id"]
    assert (moved["project_id"], moved["block"]) == (beta, "project")
    assert moved["content"] == "Plates are 384-well"
    assert moved["status"] == "confirmed"
    assert moved["updated_at"] is not None  # a move is a touch, like an edit
    assert store.list_memories(alpha) == []
    assert [m["memory_id"] for m in store.list_memories(beta)] == [row["memory_id"]]


def test_a_memory_moves_between_about_you_and_a_project(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    (alpha,) = _projects(store, "alpha")
    row = store.add_memory(content="I am a postdoc", block="user", project_id=alpha)

    store.memories.move(row["memory_id"], alpha, to_project_id="global")
    assert [m["project_id"] for m in store.list_memories("global")] == ["global"]

    # Category only: the scope stays where it is.
    again = store.memories.move(row["memory_id"], "global", block="preference")
    assert (again["project_id"], again["block"]) == ("global", "preference")


def test_a_move_refuses_what_it_cannot_do_and_changes_nothing(tmp_path, monkeypatch):
    store = get_store(tmp_path / "openai4s.db")
    alpha, beta = _projects(store, "alpha", "beta")
    row = store.add_memory(content="Reference gene is ACTB", project_id=alpha)

    def code(**kwargs):
        with pytest.raises(MemoryLimitError) as caught:
            store.memories.move(row["memory_id"], **kwargs)
        return caught.value.code

    assert code(project_id=beta, to_project_id=alpha) == "memory_not_found"
    assert code(project_id=alpha) == "memory_no_change"
    assert code(project_id=alpha, to_project_id=alpha, block="general") == (
        "memory_no_change"
    )
    assert code(project_id=alpha, to_project_id="all") == "memory_scope_invalid"
    assert code(project_id=alpha, block="  ") == "memory_empty"

    store.add_memory(content="Beta already holds one", project_id=beta)
    monkeypatch.setattr(memories_mod, "MAX_MEMORIES_PER_SCOPE", 1)
    assert code(project_id=alpha, to_project_id=beta) == "memory_scope_full"
    monkeypatch.undo()

    store.memories.forget(row["memory_id"], alpha)
    assert code(project_id=alpha, to_project_id=beta) == "memory_not_found"
    assert store.memories.restore(row["memory_id"], alpha)["project_id"] == alpha


def test_the_move_route(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    alpha, beta = _projects(store, "alpha", "beta")
    row = store.add_memory(
        content="Plates are 384-well", block="fact", project_id=alpha
    )
    mid = row["memory_id"]

    # Inert without a scope, as the contract prober's blind POST sends it.
    blind = call("POST", f"/memory/{mid}/move")
    assert (blind["code"], blind["body"].get("code")) == (400, "memory_scope_required")
    body_only = call("POST", f"/memory/{mid}/move", {"project_id": alpha, "to": beta})
    assert body_only["code"] == 400
    assert store.list_memories(alpha)[0]["memory_id"] == mid

    unknown = call(
        "POST", f"/memory/{mid}/move?project_id={alpha}", {"to": "proj_nope"}
    )
    assert (unknown["code"], unknown["body"].get("code")) == (
        400,
        "memory_scope_unknown",
    )
    every = call("POST", f"/memory/{mid}/move?project_id={alpha}", {"to": "all"})
    assert (every["code"], every["body"].get("code")) == (400, "memory_scope_invalid")
    wrong = call("POST", f"/memory/{mid}/move?project_id={beta}", {"to": alpha})
    assert wrong["code"] == 404
    typed = call("POST", f"/memory/{mid}/move?project_id={alpha}", {"to": 3})
    assert typed["code"] == 400
    same = call("POST", f"/memory/{mid}/move?project_id={alpha}", {})
    assert (same["code"], same["body"].get("code")) == (400, "memory_no_change")

    moved = call(
        "POST",
        f"/memory/{mid}/move?project_id={alpha}",
        {"to": beta, "block": "project"},
    )
    assert moved["code"] == 200
    assert (moved["body"]["project_id"], moved["body"]["block"]) == (beta, "project")
    assert store.list_memories(alpha) == []
    assert [m["memory_id"] for m in store.list_memories(beta)] == [mid]

    home = call("POST", f"/memory/{mid}/move?project_id={beta}", {"to": "global"})
    assert home["code"] == 200 and home["body"]["project_id"] == "global"
