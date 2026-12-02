"""H-43: a capture lands in the project, labelled with a real category.

Every automatic capture went to the global tier labelled ``preference`` -- 33
of 34 rows in one run -- so a qPCR task's reference gene and method followed
the person into an unrelated simulation project. Each item now names its
category (``user`` / ``preference`` / ``project`` / ``fact``) and whom it is
about; it is stored in the session's project unless it is a statement about
the person, which alone goes global (and never in team mode).
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server.memory_capture import MemoryAutoCapture, parse_candidates
from openai4s.storage.memories import CONFIRMED
from openai4s.store import get_store

MESSAGE = (
    "Analyse the qPCR plate with the ddCt method against GAPDH; I study "
    "zebrafish fin regeneration."
)

REPLY = json.dumps(
    [
        {
            "text": "Uses GAPDH as the qPCR reference gene.",
            "lifetime": "durable",
            "category": "project",
            "scope": "project",
        },
        {
            "text": "Studies zebrafish fin regeneration.",
            "lifetime": "durable",
            "category": "user",
            "scope": "person",
        },
        {
            # A fact cannot be about the person, whatever the scope says.
            "text": "Quantifies qPCR with the ddCt method.",
            "lifetime": "durable",
            "category": "fact",
            "scope": "person",
        },
    ]
)


class _Model:
    def __init__(self, reply):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": self.reply, "usage": {}}


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _placed(rows):
    return {row["content"]: (row["project_id"], row["block"]) for row in rows}


def test_project_items_stay_in_the_project_and_only_the_person_goes_global(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    model = _Model(REPLY)
    service = MemoryAutoCapture(store=lambda: store, chat_call=model)
    saved = service.capture("frame-1", "proj_qpcr", MESSAGE, object())
    assert _placed(saved) == {
        "Uses GAPDH as the qPCR reference gene.": ("proj_qpcr", "project"),
        "Studies zebrafish fin regeneration.": ("global", "user"),
        "Quantifies qPCR with the ddCt method.": ("proj_qpcr", "fact"),
    }
    # The extractor was asked for both labels.
    system = model.calls[0][0]["content"]
    assert '"category"' in system and '"scope"' in system

    for row in saved:
        store.memories.set_status(row["memory_id"], row["project_id"], CONFIRMED)
    # Once confirmed, an unrelated project inherits only the person.
    assert [m["content"] for m in store.list_memories(project_id="proj_sim")] == [
        "Studies zebrafish fin regeneration."
    ]
    assert len(store.list_memories(project_id="proj_qpcr")) == 3

    # Known in either scope: the next capture proposes nothing again.
    assert service.capture("frame-2", "proj_qpcr", MESSAGE, object()) == []


def test_team_mode_keeps_even_the_person_in_the_project(tmp_path):
    real = get_store(Config(data_dir=tmp_path).db_path)

    class _TeamStore:
        """The real Store, with the session owned by user u-1."""

        team = type(
            "T", (), {"session_owner": staticmethod(lambda fid: {"user_id": "u-1"})}
        )()

        def __getattr__(self, name):
            return getattr(real, name)

    store = _TeamStore()
    service = MemoryAutoCapture(
        store=lambda: store, chat_call=_Model(REPLY), team_mode=lambda: True
    )
    saved = service.capture("frame-1", "proj_team", MESSAGE, object())
    assert {row["project_id"] for row in saved} == {"proj_team"}
    assert _placed(saved)["Studies zebrafish fin regeneration."] == (
        "proj_team",
        "user",
    )


@pytest.mark.parametrize(
    ("category", "scope", "expected"),
    [
        ("user", "person", ("user", "person")),
        ("Preference", "PERSON", ("preference", "person")),
        # A project item is always the project's convention or fact: kept as
        # `preference` it would hide every global preference in that project.
        ("preference", "project", ("project", "project")),
        ("user", None, ("project", "project")),
        ("fact", "person", ("fact", "project")),
        ("project", "person", ("project", "project")),
        ("hobby", "person", ("preference", "person")),
        (None, None, ("fact", "project")),
    ],
)
def test_parse_candidates_normalises_category_and_scope(category, scope, expected):
    item = {"text": "A durable line about the work.", "lifetime": "durable"}
    if category is not None:
        item["category"] = category
    if scope is not None:
        item["scope"] = scope
    [kept] = parse_candidates(json.dumps([item]))
    assert (kept["category"], kept["scope"]) == expected
