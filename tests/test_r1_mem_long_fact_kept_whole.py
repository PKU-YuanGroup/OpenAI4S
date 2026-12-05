"""R1-MEM-17: a fact a little over the asked-for length is kept whole.

Capture and the completion's ``project_facts`` ask for one short sentence of
at most 200 characters, and ``acceptable`` dropped anything longer. Through
``finalize_response`` the schema refuses such a fact and the model is told;
through ``host.submit_output`` -- whose guidance never names a length -- and
through the capture's extractor it simply vanished. A completion naming two
facts, one of them 204 characters ("DESeq2 is not installed here ... so
differential expression uses edgeR's quasi-likelihood pipeline ..."), put one
to the person and lost the other without a word.

A single line up to ``MAX_LINE_CHARS`` (300) is now kept whole -- not cut,
which could drop the clause that qualifies it. Past that, or with a line
break, it is still refused.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server import project_facts
from openai4s.server.memory_capture import (
    MAX_ITEM_CHARS,
    MAX_LINE_CHARS,
    MemoryAutoCapture,
    acceptable,
)
from openai4s.store import get_store

LONG = (
    "DESeq2 is not installed in this environment and cannot be installed from a "
    "session, so differential expression here uses edgeR's quasi-likelihood "
    "pipeline, which is installed and gives comparable results."
)
SHORT = "Raw counts are in data/counts.tsv, genes by samples, raw integers."


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def test_the_bounds():
    assert MAX_ITEM_CHARS < len(LONG) <= MAX_LINE_CHARS
    assert acceptable(LONG) == LONG
    assert acceptable("x" * MAX_LINE_CHARS) == "x" * MAX_LINE_CHARS
    assert acceptable("x" * (MAX_LINE_CHARS + 1)) is None
    assert acceptable("First line.\nSecond line.") is None


def test_a_submitted_completion_proposes_its_long_fact_whole(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    record = {
        "output": {"summary": "Done.", "project_facts": [LONG, SHORT]},
        "completion_bullets": [],
    }

    rows = project_facts.save(store, "frame-1", record)

    assert [row["content"] for row in rows] == [LONG, SHORT]
    assert all(row["status"] == "pending" for row in rows)


def test_the_capture_keeps_a_long_item_whole(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    item = {
        "text": LONG,
        "lifetime": "durable",
        "category": "fact",
        "scope": "project",
        "action": "add",
    }
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=lambda messages, cfg, **kw: {
            "content": json.dumps([item]),
            "usage": {},
        },
    )

    saved = service.capture(
        "frame-1", "proj_x", "DESeq2 is missing here, use edgeR instead.", object()
    )

    assert [row["content"] for row in saved] == [LONG]
