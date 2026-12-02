"""R1-MEM-30: a forgotten or dismissed memory, reworded, is not proposed again.

The capture keeps every forgotten and dismissed row to compare against, so
what a person removed or turned down is not proposed again. But it compared
by character similarity: the same line came back as a new ``pending``
proposal as soon as its words moved. With "Uses Seurat for single-cell
clustering." forgotten, "Uses Seurat for clustering single-cell data."
(similarity 0.66), "The user clusters single-cell data with Seurat." (0.50)
and "Prefers Seurat for single-cell clustering." (0.90, but "Uses" /
"Prefers" counted as a changed word) were each put to the person again. The
agent's completion facts and ``host.remember`` had the same gap.

A line that restates a turned-down one -- all its content words, in any
form, at most one more, the same numbers and negation, no retraction -- is
now recognised too. A line that names another tool, adds a version or two
new facts, negates or retracts it, is still new.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.host import memory as memory_service
from openai4s.server import project_facts
from openai4s.server.memory_capture import MemoryAutoCapture, restates
from openai4s.store import Store

FACT = "Uses Seurat for single-cell clustering."
SAME = [
    "Uses Seurat for clustering single-cell data.",
    "The user clusters single-cell data with Seurat.",
    "Prefers Seurat for single-cell clustering.",
    "uses seurat for single cell clustering",
]
NEW = [
    "Uses Scanpy for single-cell clustering.",
    "Uses Seurat for spatial clustering.",
    "Uses Seurat v5 for single-cell clustering.",
    "Uses Seurat for single-cell clustering of zebrafish retina.",
    "Does not use Seurat for single-cell clustering any more.",
    "Switched to Scanpy instead of Seurat for single-cell clustering.",
]


@pytest.mark.parametrize("again", SAME)
def test_a_rewording_restates_it(again):
    assert restates(again, FACT)


@pytest.mark.parametrize("other", NEW)
def test_a_different_line_does_not(other):
    assert not restates(other, FACT)


def test_a_one_word_line_is_too_little_to_recognise():
    assert not restates("Works on zebrafish retina.", "Works on zebrafish.")
    assert restates("样本分两批测序。", "样本分两批测序")
    assert not restates("样本分三批测序。", "样本分两批测序")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    first = store.new_frame(project_id="lab", kind="turn", status="ready")
    second = store.new_frame(project_id="lab", kind="turn", status="ready")
    yield store, first, second
    store.close()


def _capture(store, root, texts, category="preference", scope="person"):
    reply = json.dumps(
        [
            {
                "text": text,
                "lifetime": "durable",
                "category": category,
                "scope": scope,
                "action": "add",
                "into": None,
            }
            for text in texts
        ]
    )
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=lambda messages, cfg, **kwargs: {"content": reply, "usage": {}},
    )
    message = "I always cluster my single-cell data with Seurat, as usual."
    return [row["content"] for row in service.capture(root, "lab", message, object())]


@pytest.mark.parametrize("again", SAME)
def test_the_capture_does_not_propose_a_forgotten_memory_reworded(lab, again):
    store, first, second = lab
    row = store.add_memory(project_id="global", content=FACT)
    assert memory_service.forget(store, first, {"memory_id": row["memory_id"]})["ok"]

    assert _capture(store, second, [again]) == []
    assert store.memories.review("global") == {"pending": [], "held": []}


def test_the_capture_does_not_propose_a_dismissed_one_reworded(lab):
    store, first, second = lab
    row = store.add_memory(
        project_id="global",
        content=FACT,
        source="auto",
        status="pending",
        evidence=[first],
    )
    store.memories.set_status(row["memory_id"], "global", "dismissed")

    assert _capture(store, second, [SAME[1]]) == []


def test_the_capture_still_proposes_what_is_new(lab):
    store, first, second = lab
    row = store.add_memory(project_id="global", content=FACT)
    memory_service.forget(store, first, {"memory_id": row["memory_id"]})

    assert _capture(store, second, NEW[:2]) == NEW[:2]


def test_a_completion_fact_reworded_is_not_proposed_again(lab):
    store, first, second = lab
    row = store.add_memory(
        project_id="lab", content="Samples were sequenced in two batches."
    )
    memory_service.forget(store, first, {"memory_id": row["memory_id"]})
    record = {
        "output": {
            "summary": "Done.",
            "project_facts": [
                "Two batches were used to sequence the samples.",
                "Samples were sequenced on a NovaSeq 6000.",
            ],
        },
        "completion_bullets": [],
    }

    saved = project_facts.save(store, second, record)

    assert [r["content"] for r in saved] == [
        "Samples were sequenced on a NovaSeq 6000."
    ]


def test_remember_refuses_a_forgotten_memory_reworded(lab):
    store, first, second = lab
    row = store.add_memory(project_id="lab", content=FACT)
    memory_service.forget(store, first, {"memory_id": row["memory_id"]})

    result = memory_service.remember(store, second, SAME[1], root_frame_id=second)

    assert row["memory_id"] in result["error"]
    assert store.list_memories(project_id="lab") == []
