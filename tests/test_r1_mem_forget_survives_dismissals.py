"""R1-MEM: a forgotten memory can still be brought back after later dismissals.

H-45 made the agent's ``memory_forget`` undoable: the row is kept out of effect
and ``POST /memory/{id}/restore`` (the conversation line's Undo) puts it back.
The forgotten row shared the ``dismissed`` state with proposals a person turned
down, and each scope keeps only the newest 100 dismissed rows. Dismissing 100
proposals after a forget deleted the forgotten memory -- the person's own
words -- and the Undo answered ``memory_not_found``.
"""

from __future__ import annotations

from openai4s.config import Config
from openai4s.store import get_store


def _store(tmp_path):
    return get_store(Config(data_dir=tmp_path).db_path)


def test_a_forgotten_memory_survives_a_hundred_later_dismissals(tmp_path):
    store = _store(tmp_path)
    kept = store.add_memory(content="Reference gene is ACTB", project_id="alpha")
    store.memories.forget(kept["memory_id"], "alpha")

    for index in range(105):
        proposal = store.add_memory(
            content=f"Proposal number {index} about plate layout",
            project_id="alpha",
            source="auto",
            status="pending",
            evidence=["f-x"],
        )
        store.memories.set_status(proposal["memory_id"], "alpha", "dismissed")

    restored = store.memories.restore(kept["memory_id"], "alpha")

    assert restored["status"] == "confirmed"
    assert restored["content"] == "Reference gene is ACTB"
    listed = [row["memory_id"] for row in store.memories.list("alpha")]
    assert kept["memory_id"] in listed


def test_a_forgotten_memory_stays_out_of_effect_and_is_not_proposed_again(tmp_path):
    store = _store(tmp_path)
    kept = store.add_memory(content="Reference gene is ACTB", project_id="alpha")
    store.memories.forget(kept["memory_id"], "alpha")

    assert store.memories.list("alpha") == []
    assert store.memories.search("alpha", "ACTB") == []
    assert store.memories.review("alpha") == {"pending": [], "held": []}
    # Still compared against, so the capture does not propose it again.
    known = [row["memory_id"] for row in store.memories.candidates(["alpha"])]
    assert kept["memory_id"] in known


def test_a_memory_forgotten_before_this_change_can_still_be_restored(tmp_path):
    store = _store(tmp_path)
    kept = store.add_memory(content="Reference gene is ACTB", project_id="alpha")
    # A row forgotten by an older build carries the shared `dismissed` state.
    store._conn.execute(
        "UPDATE memories SET status='dismissed' WHERE memory_id=?",
        (kept["memory_id"],),
    )
    store._conn.commit()

    assert store.memories.restore(kept["memory_id"], "alpha")["status"] == "confirmed"
