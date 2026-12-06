"""Property tests for how many memories a scope admits, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
scope is a real Store table: rows of a chosen age are seeded straight into it,
as an import or a year of use would leave them, and the write under test goes
through ``MemoryRepository.add`` and ``update`` as the host and the Memory
page call them.

| bug class | property | fixes |
|-----------|----------|-------|
| admission and injection read retention differently: an expired memory keeps its slot, or an edit does not reset its clock | `test_a_scope_is_full_only_when_the_memories_in_effect_fill_it` | 55da11bc3 |
"""

from __future__ import annotations

import time
import uuid

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.memory_budget import (
    MAX_MEMORIES_PER_SCOPE,
    MAX_STORED_PER_SCOPE,
    RETENTION_MS,
    select_with_rows,
)
from openai4s.storage.memories import MemoryLimitError
from openai4s.store import Store

_DAY_MS = 86_400_000
_AROUND_CAP = (0, 1, MAX_MEMORIES_PER_SCOPE - 1, MAX_MEMORIES_PER_SCOPE)
_AROUND_CEILING = (
    0,
    1,
    MAX_MEMORIES_PER_SCOPE,
    MAX_STORED_PER_SCOPE - MAX_MEMORIES_PER_SCOPE - 1,
    MAX_STORED_PER_SCOPE - MAX_MEMORIES_PER_SCOPE,
    MAX_STORED_PER_SCOPE,
)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    # One store for the module: every example writes into a scope of its own.
    opened = Store(tmp_path_factory.mktemp("memory_quota") / "memories.db")
    try:
        yield opened
    finally:
        opened.close()


def _seed(store, scope, *, live, expired, pending):
    now = int(time.time() * 1000)
    rows = []
    for index in range(live):
        rows.append((f"live {index}", now - _DAY_MS, "confirmed"))
    for index in range(expired):
        rows.append((f"old {index}", now - RETENTION_MS - 30 * _DAY_MS, "confirmed"))
    for index in range(pending):
        rows.append((f"proposal {index}", now - _DAY_MS, "pending"))
    repo = store.memories
    with repo._lock:
        repo._connection.executemany(
            "INSERT INTO memories(memory_id,project_id,block,content,created_at,"
            "status) VALUES(?,?,?,?,?,?)",
            [
                (f"mem_u_{uuid.uuid4().hex[:12]}", scope, "general", text, at, status)
                for text, at, status in rows
            ],
        )
        repo._connection.commit()


def _confirmed_rows(store, scope):
    repo = store.memories
    with repo._lock:
        rows = repo._connection.execute(
            "SELECT memory_id, content, created_at, updated_at FROM memories"
            " WHERE project_id=? AND status='confirmed'"
            " ORDER BY COALESCE(updated_at, created_at) DESC",
            (scope,),
        ).fetchall()
    return [dict(row) for row in rows]


@given(
    live=st.sampled_from(_AROUND_CAP),
    expired=st.sampled_from(_AROUND_CEILING),
    pending=st.sampled_from((0, 3)),
    edits=st.integers(0, 2),
)
@example(live=0, expired=MAX_MEMORIES_PER_SCOPE, pending=0, edits=0)
@example(live=MAX_MEMORIES_PER_SCOPE - 1, expired=1, pending=0, edits=1)
def test_a_scope_is_full_only_when_the_memories_in_effect_fill_it(
    store, live, expired, pending, edits
):
    """A new memory is refused as "full" exactly when the memories injection
    would still carry -- edited ones counted by their last edit -- fill the
    scope, and as "full of expired rows" only when it stores the ceiling;
    otherwise it is admitted.

    Generalises: 55da11bc3.
    """
    scope = f"proj-{uuid.uuid4().hex[:10]}"
    _seed(store, scope, live=live, expired=expired, pending=pending)
    old = [
        row for row in _confirmed_rows(store, scope) if row["content"].startswith("old")
    ]
    for row in old[:edits]:
        store.memories.update(
            row["memory_id"], content=row["content"] + " (corrected)", project_id=scope
        )
    rows = _confirmed_rows(store, scope)
    carried, _texts, _dropped = select_with_rows(
        rows, max_items=10**6, max_chars=10**6, max_total=10**9
    )
    in_effect, stored = len(carried), len(rows)
    try:
        store.memories.add(content="a new fact", project_id=scope)
    except MemoryLimitError as error:
        if in_effect >= MAX_MEMORIES_PER_SCOPE:
            assert error.code == "memory_scope_full", (error.code, in_effect, stored)
        else:
            assert error.code == "memory_scope_full_expired", (
                error.code,
                in_effect,
                stored,
            )
            assert stored >= MAX_STORED_PER_SCOPE, (in_effect, stored)
        return
    assert in_effect < MAX_MEMORIES_PER_SCOPE, (in_effect, stored)
    assert stored < MAX_STORED_PER_SCOPE, (in_effect, stored)
