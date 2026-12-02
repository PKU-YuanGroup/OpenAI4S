"""R1-MEM: a corrected memory is not taken for a duplicate of the one it corrects.

The near-duplicate check (H-41, reused by `host.remember` in H-45 and by the
completion's project facts in H-46) is a character-similarity ratio. Two
lines that differ in one number or one word are *more* alike by that measure
than two wordings of the same preference: "...is hg38" and "...is hg19" score
0.95, "labels in English" and "labels in Chinese" 0.85. So `host.remember`
of a correction answered ``{"ok": true, "duplicate": true}`` with the old
memory's id and saved nothing -- the agent was told it had remembered while
the stale value stayed in every later prompt -- and the capture dropped the
person's correction of a confirmed memory without proposing it.

A line that replaces a word or number of the other, or adds or drops a
negation, is now a different memory. A restatement still merges.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.host import memory as memory_service
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.store import get_store


def _session(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    return store, alpha, frame


@pytest.mark.parametrize(
    "old, new",
    [
        (
            "The reference genome for this project is hg38",
            "The reference genome for this project is hg19",
        ),
        (
            "Use a significance threshold of p < 0.05",
            "Use a significance threshold of p < 0.01",
        ),
        (
            "Figure axis labels should be in English",
            "Figure axis labels should be in Chinese",
        ),
        ("Plots should use a log scale", "Plots should not use a log scale"),
        ("图表的坐标轴标签用英文", "图表的坐标轴标签用中文"),
    ],
)
def test_remember_saves_a_correction_instead_of_calling_it_a_duplicate(
    tmp_path, old, new
):
    store, alpha, frame = _session(tmp_path)
    first = memory_service.remember(store, frame, old)

    second = memory_service.remember(store, frame, new)

    assert "duplicate" not in second
    assert second["memory_id"] != first["memory_id"]
    assert sorted(m["content"] for m in store.list_memories(alpha)) == sorted(
        [old, new]
    )


def test_remember_still_does_not_save_a_restatement_twice(tmp_path):
    store, alpha, frame = _session(tmp_path)
    first = memory_service.remember(store, frame, "Plates are 384-well")

    again = memory_service.remember(store, frame, "plates are 384-well plates.")

    assert again == {"ok": True, "memory_id": first["memory_id"], "duplicate": True}
    assert len(store.list_memories(alpha)) == 1


def test_the_capture_proposes_a_correction_of_a_confirmed_memory(tmp_path, monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)
    store, alpha, frame = _session(tmp_path)
    store.add_memory(
        content="Figures are exported at 300 dpi.", block="project", project_id=alpha
    )

    def model(messages, llm_cfg, **kwargs):
        item = {
            "text": "Figures are exported at 600 dpi.",
            "lifetime": "durable",
            "category": "project",
            "scope": "project",
            "action": "add",
        }
        return {"content": json.dumps([item]), "usage": {}}

    service = MemoryAutoCapture(store=lambda: store, chat_call=model)
    saved = service.capture(
        frame, alpha, "From now on export every figure at 600 dpi please.", object()
    )

    assert [(row["content"], row["status"]) for row in saved] == [
        ("Figures are exported at 600 dpi.", "pending")
    ]
