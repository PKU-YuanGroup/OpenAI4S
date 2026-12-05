"""H-42: a profile claim needs two sessions, and a check is not a habit.

A probe that only asked whether DESeq2, limma and Seurat were installed (none
were) left "works in bioinformatics and habitually uses DESeq2, limma and
Seurat". A claim about the person that rests on a name the message only
checked for is now dropped, and a ``user`` (profile) claim is ``held`` -- not
proposed -- until a second, different session proposes it too.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.store import get_store


class _Model:
    def __init__(self, items):
        self.items = items
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": json.dumps(self.items), "usage": {}}


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _item(text, category, scope="person", **extra):
    return {
        "text": text,
        "lifetime": "durable",
        "category": category,
        "scope": scope,
        **extra,
    }


def _capture(store, items, frame, message, project="proj_x"):
    service = MemoryAutoCapture(store=lambda: store, chat_call=_Model(items))
    return service.capture(frame, project, message, object())


def test_a_profile_claim_is_held_until_a_second_session_says_it(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    claim = [_item("Works on zebrafish fin regeneration.", "user")]
    message = "Plot the regeneration lengths of the zebrafish fins from today's run."

    [held] = _capture(store, claim, "frame-1", message)
    assert held["status"] == "held"
    queue = store.memories.review("global")
    assert queue["pending"] == [] and [r["content"] for r in queue["held"]] == [
        "Works on zebrafish fin regeneration."
    ]
    assert store.list_memories(project_id="all") == []

    # The same session again is not corroboration.
    assert _capture(store, claim, "frame-1", message) == []
    assert store.memories.review("global")["pending"] == []

    # A different session, in other words (the extractor merges it into the
    # one existing memory, m1): now it is put to the person.
    reworded = [
        _item(
            "Works on fin regeneration in zebrafish.",
            "user",
            action="merge",
            into="m1",
        )
    ]
    [corroborated] = _capture(store, reworded, "frame-2", message)
    assert corroborated["memory_id"] == held["memory_id"]
    assert corroborated["status"] == "pending" and corroborated["sessions"] == 2
    queue = store.memories.review("global")
    assert queue["held"] == [] and len(queue["pending"]) == 1
    # Still a proposal: nothing is in effect until a person confirms it.
    assert store.list_memories(project_id="all") == []


def test_a_preference_the_person_stated_is_proposed_at_once(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    [row] = _capture(
        store,
        [_item("Wants figure labels in English.", "preference")],
        "frame-1",
        "Make the figure; I always want figure labels in English.",
    )
    assert row["status"] == "pending"


@pytest.mark.parametrize(
    "message",
    [
        "Check whether DESeq2, limma and Seurat are installed in this R environment.",
        "帮我检查一下 DESeq2、limma、Seurat 这几个 R 包是否安装。",
        "Test if limma is available; also is DESeq2 installed?",
    ],
)
def test_names_the_message_only_checked_for_are_not_habits(tmp_path, message):
    store = get_store(Config(data_dir=tmp_path).db_path)
    saved = _capture(
        store,
        [
            _item(
                "Works in bioinformatics and habitually uses DESeq2, limma and Seurat.",
                "user",
            ),
            _item("Prefers limma for differential expression.", "preference"),
            # What the check found about this environment is a project fact.
            _item(
                "This environment has no DESeq2, limma or Seurat installed.",
                "fact",
                scope="project",
            ),
        ],
        "frame-1",
        message,
    )
    assert [row["content"] for row in saved] == [
        "This environment has no DESeq2, limma or Seurat installed."
    ]
    assert saved[0]["project_id"] == "proj_x"


def test_a_name_also_used_outside_a_check_still_counts(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    message = (
        "I analyse bulk RNA-seq with DESeq2 every week, "
        "but first check the plate layout and whether the counts file is complete."
    )
    [row] = _capture(
        store,
        [_item("Analyses bulk RNA-seq with DESeq2.", "user")],
        "frame-1",
        message,
    )
    assert row["content"] == "Analyses bulk RNA-seq with DESeq2."
    assert row["status"] == "held"


def test_do_not_install_is_not_a_check():
    from openai4s.server.memory_capture import probe_only

    message = (
        "Analyse the qPCR plate; do not install any packages for this one, "
        "and I always want figure labels in English."
    )
    assert probe_only("Wants figure labels in English.", message) is False
    assert probe_only("Uses R with DESeq2.", "Is DESeq2 installed in R?") is True
