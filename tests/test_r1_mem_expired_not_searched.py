"""R1-MEM: the agent's ``memory_search`` does not hand back an expired memory.

A memory untouched for longer than ``RETENTION_DAYS`` is withheld from the
prompt: "a stale instruction is followed silently" (memory_budget). H-44 says
it is "withheld from search too", but ``memory_search`` returned it -- and the
prompt's own note tells the agent to search before asking. A year-old
"align reads to hg19" came back to the agent as a saved convention while the
Context panel reported it as expired and not used.
"""

from __future__ import annotations

import time

from openai4s import memory_budget
from openai4s.config import Config
from openai4s.host import memory as memory_service
from openai4s.store import get_store


def _age(store, memory_id, ms):
    with store._lock:
        store._conn.execute(
            "UPDATE memories SET created_at=?, updated_at=? WHERE memory_id=?",
            (ms, ms, memory_id),
        )
        store._conn.commit()


def test_memory_search_leaves_out_what_the_prompt_withholds_as_expired(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(project_id="alpha", name="alpha")
    frame = store.new_frame(kind="turn", project_id="alpha", status="done")
    stale = store.add_memory(content="Align reads to hg19", project_id="alpha")
    live = store.add_memory(content="Align reads with STAR", project_id="alpha")
    now = int(time.time() * 1000)
    _age(store, stale["memory_id"], now - memory_budget.RETENTION_MS - 86_400_000)

    found = memory_service.search(store, frame, "align reads")

    assert [row["memory_id"] for row in found["memories"]] == [live["memory_id"]]
    assert found["count"] == 1
    # The person's Memory page still finds it, marked as omitted there.
    page = [row["memory_id"] for row in store.search_memories("alpha", "hg19")]
    assert page == [stale["memory_id"]]


def test_an_expired_memory_does_not_take_a_live_ones_place(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(project_id="alpha", name="alpha")
    frame = store.new_frame(kind="turn", project_id="alpha", status="done")
    now = int(time.time() * 1000)
    expired_at = now - memory_budget.RETENTION_MS - 86_400_000
    for index in range(25):
        row = store.add_memory(
            content=f"plate plate plate layout note {index}", project_id="alpha"
        )
        _age(store, row["memory_id"], expired_at)
    live = store.add_memory(content="plate layout is 384-well", project_id="alpha")

    found = memory_service.search(store, frame, "plate")

    assert [row["memory_id"] for row in found["memories"]] == [live["memory_id"]]
