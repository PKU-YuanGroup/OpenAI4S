"""H-41: near-duplicate memories merge instead of piling up.

Dedupe was an exact, case-insensitive match, so one real run stored "prefers
Chinese" in nine wordings. The same single extractor call now sees the
scope's existing memories and answers add / merge (into one of them) / skip,
and a character-similarity check catches what it still lets through. A merge
folds into a still-proposed row (this session becomes evidence for it); a
confirmed or dismissed row is never rewritten and nothing is proposed beside
it.
"""

from __future__ import annotations

import json
import re

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.store import get_store

MESSAGE = "Summarise these results for me, in Chinese as usual, with ggplot2 plots."


class _Model:
    """Answers with ``reply(user_content)``; records every call."""

    def __init__(self, reply):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": json.dumps(self.reply(messages[1]["content"])), "usage": {}}


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _seeded(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    proposed = store.add_memory(
        content="User prefers Chinese.",
        block="preference",
        project_id="global",
        source="auto",
        status="pending",
        evidence=["frame-0"],
    )
    confirmed = store.add_memory(
        content="Plots with ggplot2.", block="preference", project_id="global"
    )
    turned_down = store.add_memory(
        content="Prefers dark-themed figures.",
        block="preference",
        project_id="global",
        source="auto",
        status="pending",
        evidence=["frame-0"],
    )
    store.memories.set_status(turned_down["memory_id"], "global", "dismissed")
    return store, proposed, confirmed, turned_down


def _alias(content, text):
    """The id the extractor was shown for ``text``."""
    match = re.search(rf"^(m\d+): {re.escape(text)}$", content, re.M)
    assert match, content
    return match.group(1)


def _item(text, **extra):
    return {
        "text": text,
        "lifetime": "durable",
        "category": "preference",
        "scope": "person",
        **extra,
    }


def _pending(store):
    return store.memories.review("global")["pending"]


def test_one_call_sees_the_existing_memories_and_its_merge_folds_into_a_proposal(
    tmp_path,
):
    store, proposed, confirmed, _turned_down = _seeded(tmp_path)
    model = _Model(
        lambda content: [
            _item(
                "Prefers answers in Simplified Chinese.",
                action="merge",
                into=_alias(content, "User prefers Chinese."),
            )
        ]
    )
    service = MemoryAutoCapture(store=lambda: store, chat_call=model)
    saved = service.capture("frame-1", "proj_x", MESSAGE, object())

    assert len(model.calls) == 1
    shown = model.calls[0][1]["content"]
    assert MESSAGE in shown
    assert "User prefers Chinese." in shown and "Plots with ggplot2." in shown
    assert "dark-themed" not in shown  # dismissed: compared in code, not shown

    assert [row["memory_id"] for row in saved] == [proposed["memory_id"]]
    assert saved[0]["content"] == "Prefers answers in Simplified Chinese."
    assert saved[0]["sessions"] == 2
    assert [row["memory_id"] for row in _pending(store)] == [proposed["memory_id"]]


def test_what_the_model_calls_new_is_still_merged_when_it_is_a_near_duplicate(
    tmp_path,
):
    store, proposed, confirmed, turned_down = _seeded(tmp_path)
    model = _Model(
        lambda content: [
            _item("The user prefers Chinese."),  # no action: an add
            _item("Prefers dark themed figures", action="add"),
            _item("Works on zebrafish fin regeneration.", category="user"),
        ]
    )
    service = MemoryAutoCapture(store=lambda: store, chat_call=model)
    saved = service.capture("frame-2", "proj_x", MESSAGE, object())

    assert [row["content"] for row in saved] == [
        # The proposal gained a session; its wording stays.
        "User prefers Chinese.",
        "Works on zebrafish fin regeneration.",
    ]
    assert saved[0]["memory_id"] == proposed["memory_id"]
    assert saved[0]["sessions"] == 2
    assert sorted(row["content"] for row in _pending(store)) == [
        "User prefers Chinese.",
        "Works on zebrafish fin regeneration.",
    ]
    # The confirmed memory and the dismissed proposal are untouched.
    everything = {
        row["memory_id"]: row for row in store.memories.candidates(["global"])
    }
    assert everything[confirmed["memory_id"]]["content"] == "Plots with ggplot2."
    assert everything[confirmed["memory_id"]]["status"] == "confirmed"
    assert everything[turned_down["memory_id"]]["status"] == "dismissed"
    assert len(everything) == 4


def test_a_merge_into_a_confirmed_memory_or_a_skip_changes_nothing(tmp_path):
    store, _proposed, confirmed, _turned_down = _seeded(tmp_path)
    model = _Model(
        lambda content: [
            _item(
                "Always plots with ggplot2 and theme_bw.",
                action="merge",
                into=_alias(content, "Plots with ggplot2."),
            ),
            _item("Studies something new entirely.", action="skip"),
            # Called new, but it repeats the confirmed memory.
            _item("plots with GGPLOT2!", action="add"),
        ]
    )
    service = MemoryAutoCapture(store=lambda: store, chat_call=model)
    assert service.capture("frame-3", "proj_x", MESSAGE, object()) == []
    rows = store.memories.candidates(["global"])
    assert len(rows) == 3
    kept = next(row for row in rows if row["memory_id"] == confirmed["memory_id"])
    assert kept["content"] == "Plots with ggplot2." and kept["status"] == "confirmed"


def test_similarity_is_over_letters_and_digits_case_folded():
    from openai4s.server.memory_capture import SIMILARITY_THRESHOLD, similarity

    near = [
        ("User prefers Chinese.", "The user prefers Chinese"),
        ("用户偏好使用中文", "用户偏好使用中文进行交流"),
        ("Plots with ggplot2.", "plots with GGPLOT2!"),
    ]
    for left, right in near:
        assert similarity(left, right) >= SIMILARITY_THRESHOLD, (left, right)
    far = [
        ("Prefers English axis labels.", "Prefers Chinese."),
        ("Uses DESeq2 for bulk RNA-seq.", "Uses Seurat for single-cell data."),
    ]
    for left, right in far:
        assert similarity(left, right) < SIMILARITY_THRESHOLD, (left, right)
