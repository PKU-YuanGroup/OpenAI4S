"""R1-MEM-16: a fact said again in another session counts as that session's.

The extractor is told to answer "skip" when an existing memory already says
an item, and a skip did nothing. So a proposed project fact said again in a
later session kept "1 session" for ever, and a held profile claim (H-42: held
until a second session proposes it) said again in a second session stayed
held: the extractor answered as told and the two-session rule was never met.
Only a repeat the extractor happened to call "merge" or "add" counted.

A skip now adds the session to the memory it names (or, naming none, the one
it repeats), as a merge without new wording does: a proposal gains it, a held
claim with two sessions is proposed. It never touches a confirmed row, never
counts for a row the item corrects, and never adds a row.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server.memory_capture import MemoryAutoCapture, parse_candidates
from openai4s.store import get_store


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _reply(text, *, into="m1", category="project", scope="project"):
    item = {
        "text": text,
        "lifetime": "durable",
        "category": category,
        "scope": scope,
        "action": "skip",
        "into": into,
    }
    return lambda messages, llm_cfg, **kwargs: {
        "content": json.dumps([item]),
        "usage": {},
    }


def _capture(store, frame, text, **reply):
    events = []
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_reply(text, **reply),
        broadcast=lambda root, event: events.append(event),
    )
    saved = service.capture(frame, "proj_x", text + " That is how it is.", object())
    service.announce(frame, saved)
    return saved, events


def _row(store, memory_id):
    rows = store.memories.candidates(["proj_x", "global"])
    return next(row for row in rows if row["memory_id"] == memory_id)


def test_a_skip_keeps_the_memory_it_names():
    (item,) = parse_candidates(
        json.dumps(
            [
                {
                    "text": "Plates are 384-well.",
                    "lifetime": "durable",
                    "action": "skip",
                    "into": "M2",
                }
            ]
        )
    )
    assert item["action"] == "skip" and item["into"] == "m2"


def test_a_proposed_fact_said_again_in_another_session_gains_it(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    fact = store.add_memory(
        content="Plates are 384-well.",
        block="project",
        project_id="proj_x",
        source="auto",
        status="pending",
        evidence=["frame-1"],
    )

    saved, _events = _capture(store, "frame-2", "The plates are 384-well ones.")

    assert [row["memory_id"] for row in saved] == [fact["memory_id"]]
    assert saved[0]["sessions"] == 2
    assert _row(store, fact["memory_id"])["evidence"] == ["frame-1", "frame-2"]
    # Its wording stays: a skip says the memory already says it.
    assert _row(store, fact["memory_id"])["content"] == "Plates are 384-well."
    (queued,) = store.memories.review("proj_x")["pending"]
    assert queued["sessions"] == 2

    # The same session saying it once more is not a third.
    again, _ = _capture(store, "frame-2", "The plates are 384-well ones.")
    assert again == []
    assert _row(store, fact["memory_id"])["evidence"] == ["frame-1", "frame-2"]


def test_a_skip_naming_no_memory_still_counts_for_the_one_it_repeats(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    fact = store.add_memory(
        content="Plates are 384-well.",
        block="project",
        project_id="proj_x",
        source="auto",
        status="pending",
        evidence=["frame-1"],
    )
    _capture(store, "frame-2", "Plates are 384-well.", into=None)
    assert _row(store, fact["memory_id"])["evidence"] == ["frame-1", "frame-2"]


def test_a_held_profile_claim_said_again_in_a_second_session_is_proposed(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    claim = store.add_memory(
        content="The user works on zebrafish development.",
        block="user",
        project_id="global",
        source="auto",
        status="held",
        evidence=["frame-1"],
    )

    saved, events = _capture(
        store,
        "frame-2",
        "I study zebrafish embryos.",
        category="user",
        scope="person",
    )

    assert [(row["memory_id"], row["status"]) for row in saved] == [
        (claim["memory_id"], "pending")
    ]
    assert [row["memory_id"] for row in events[0]["memories"]] == [claim["memory_id"]]
    assert store.memories.review("global")["held"] == []


def test_a_skip_never_counts_for_a_row_it_corrects(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    plates = store.add_memory(
        content="Plates are 384-well.",
        block="project",
        project_id="proj_x",
        source="auto",
        status="pending",
        evidence=["frame-1"],
    )

    # m1 is the only memory shown: the 384-well one, which this corrects.
    assert _capture(store, "frame-2", "Plates are 96-well.")[0] == []
    assert _row(store, plates["memory_id"])["evidence"] == ["frame-1"]
    assert len(store.memories.candidates(["proj_x", "global"])) == 1


def test_a_skip_leaves_a_confirmed_memory_as_it_is(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    genome = store.add_memory(
        content="The reference genome is hg38.", block="project", project_id="proj_x"
    )

    assert _capture(store, "frame-2", "The reference genome is hg38.")[0] == []
    confirmed = _row(store, genome["memory_id"])
    assert confirmed["status"] == "confirmed" and confirmed["evidence"] == []
    assert confirmed["updated_at"] is None
    assert len(store.memories.candidates(["proj_x", "global"])) == 1
