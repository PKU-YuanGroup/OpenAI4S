"""R1-MEM-21: a project fact completed again in another session counts there.

A completion's ``project_facts`` are proposed as pending project memories
(H-46), and a fact already known was skipped. So when two sessions of one
project each completed with "Raw counts are in data/counts.tsv ...", the
proposal kept the first session as its only evidence, ``GET /memory/pending``
for the second session did not list it, and nothing was shown under the
second answer -- the fact looked as if one session had ever said it.

A repeat of this project's still-pending fact from another session now adds
that session to its evidence and is returned (so announced) there too. The
same session does not count twice, a dismissed or confirmed fact is left as
it is, and a held claim about the person is not the agent's to corroborate.
"""

from __future__ import annotations

from openai4s.server import project_facts
from openai4s.store import Store

FACT = "Raw counts are in data/counts.tsv, genes by samples, raw integers."


def _record(*facts):
    return {
        "output": {"summary": "Done.", "project_facts": list(facts)},
        "completion_bullets": [],
    }


def _store(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    frames = [
        store.new_frame(project_id="lab", kind="turn", status="ready") for _ in range(3)
    ]
    return store, frames


def _row(store, memory_id):
    rows = store.memories.candidates(["lab", "global"])
    return next(row for row in rows if row["memory_id"] == memory_id)


def test_a_second_session_stating_the_fact_is_its_evidence(tmp_path):
    store, (first, second, _third) = _store(tmp_path)
    (row,) = project_facts.save(store, first, _record(FACT))

    again = project_facts.save(store, second, _record(FACT))

    assert [(r["memory_id"], r["status"], r["sessions"]) for r in again] == [
        (row["memory_id"], "pending", 2)
    ]
    assert _row(store, row["memory_id"])["evidence"] == [first, second]
    queue = store.memories.review("lab", root_frame_id=second)["pending"]
    assert [r["memory_id"] for r in queue] == [row["memory_id"]]
    # Its wording is the first session's; no second row.
    assert _row(store, row["memory_id"])["content"] == FACT
    assert len(store.memories.candidates(["lab", "global"])) == 1
    # The same session once more is not a third.
    assert project_facts.save(store, second, _record(FACT)) == []
    store.close()


def test_a_decided_fact_is_left_as_it_is(tmp_path):
    store, (first, second, third) = _store(tmp_path)
    (kept,) = project_facts.save(store, first, _record(FACT))
    store.memories.set_status(kept["memory_id"], "lab", "confirmed")
    other = "The cycler exports one sheet per plate."
    (turned_down,) = project_facts.save(store, first, _record(other))
    store.memories.set_status(turned_down["memory_id"], "lab", "dismissed")

    assert project_facts.save(store, second, _record(FACT, other)) == []
    assert _row(store, kept["memory_id"])["evidence"] == [first]
    assert _row(store, turned_down["memory_id"])["evidence"] == [first]
    store.close()


def test_a_held_claim_about_the_person_is_not_corroborated_by_the_agent(tmp_path):
    store, (first, second, _third) = _store(tmp_path)
    claim = store.add_memory(
        content="Works on zebrafish development.",
        block="user",
        project_id="global",
        source="auto",
        status="held",
        evidence=[first],
    )

    assert (
        project_facts.save(store, second, _record("Works on zebrafish development."))
        == []
    )
    held = _row(store, claim["memory_id"])
    assert held["status"] == "held" and held["evidence"] == [first]
    store.close()
