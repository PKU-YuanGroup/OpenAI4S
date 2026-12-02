"""R1-MEM: deleting a session takes its undecided memory proposals with it.

The capture (H-40) and a completion's project facts (H-46) store sentences
drawn from a session's messages as ``pending`` / ``held`` memories, with the
session in ``evidence``. Deleting the session left them in the review queue:
still listed as "needs your OK", still returned for the deleted session's id
by ``GET /memory/pending?frame_id=``, one click from every later prompt -- and
the deleted session still counted as one of the two sessions a held profile
claim needs (H-42).
"""

from __future__ import annotations

from openai4s.config import Config
from openai4s.store import get_store


def _propose(store, scope, text, evidence, *, status="pending", block="project"):
    return store.add_memory(
        content=text,
        block=block,
        project_id=scope,
        source="auto",
        status=status,
        evidence=evidence,
    )


def test_deleting_a_session_drops_what_only_it_proposed(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="alpha", description="", context="")
    alpha = store.list_projects()[0]["project_id"]
    gone = store.new_frame(kind="turn", project_id=alpha, status="done")
    other = store.new_frame(kind="turn", project_id=alpha, status="done")

    only_gone = _propose(store, alpha, "Samples are from patient cohort B", [gone])
    held = _propose(
        store, "global", "Works on zebrafish", [gone], status="held", block="user"
    )
    shared = _propose(store, alpha, "Counts are in counts.csv", [other, gone])
    kept = store.add_memory(content="Reference gene is ACTB", project_id=alpha)

    store.delete_frame(gone)

    rows = {
        row["memory_id"]: row for row in store.memories.candidates([alpha, "global"])
    }
    assert only_gone["memory_id"] not in rows
    assert held["memory_id"] not in rows
    assert rows[shared["memory_id"]]["evidence"] == [other]
    assert rows[shared["memory_id"]]["status"] == "pending"
    assert rows[kept["memory_id"]]["status"] == "confirmed"
    assert store.memories.review(alpha, root_frame_id=gone) == {
        "pending": [],
        "held": [],
    }
