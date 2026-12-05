"""R5-REV-3: a Skill whose document cannot be read when it is loaded is not loaded.

R5-LEAD-1 made every reader of a ``SKILL.md`` read it the way discovery does,
and for the window between discovery and the read it kept a fallback: when
the document had turned unreadable in between, ``host.load_skill`` answered
with the copy the loader held. The licence gate reads the document too, and
reads what cannot be read as empty, which declares nothing. So in that window
a Skill marked ``commercial_use: restricted`` was loaded under a commercial
use intent, with no licence confirmed and no notice. Before R5-LEAD-1 the
read raised and nothing was loaded.

Now the load reads the document once. Unreadable, it answers with the reason
and no recipe. Readable, the licence is judged by the text that is returned,
not by a second read of a file that may have changed in between.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.store import get_store
from tests.test_r5_lead_skill_document_readers import (
    NOT_REGULAR,
    NOT_UTF8,
    _needs_fifo,
    _release,
    _within,
)

RESTRICTED = (
    "---\n"
    "name: weights-nc\n"
    "description: research-only weights\n"
    "commercial_use: restricted\n"
    "commercial_use_note: Weights are released for research only.\n"
    "---\n"
    "Load the weights and predict.\n"
)
PLAIN = RESTRICTED.replace("commercial_use: restricted\n", "").replace(
    "commercial_use_note: Weights are released for research only.\n", ""
)
#: Reads as "permission denied" where a directory cannot be opened as a file.
ODD = [
    pytest.param("fifo", NOT_REGULAR, marks=_needs_fifo),
    ("directory", "cannot read SKILL.md: "),
    ("not_utf8", NOT_UTF8),
]


@pytest.fixture
def loaded_once(tmp_path, monkeypatch):
    """A restricted Skill that discovery has read, and will not read again."""

    root = tmp_path / "data" / "user-skills" / "weights-nc"
    root.mkdir(parents=True)
    document = root / "SKILL.md"
    document.write_text(RESTRICTED, encoding="utf-8")
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    store = get_store(config.db_path)
    skills = SkillService(config)
    skills.loader.discover()
    assert skills.loader.get("weights-nc").document_error == ""
    monkeypatch.setattr(skills.loader, "discover", lambda: None)
    try:
        yield skills, store, document
    finally:
        if document.is_fifo():
            _release(document)


def _turn_odd(document, kind: str) -> None:
    document.unlink()
    if kind == "fifo":
        os.mkfifo(document)
    elif kind == "directory":
        document.mkdir()
    else:
        document.write_bytes(RESTRICTED.encode("utf-8") + b"\xff\xfe")


@pytest.mark.parametrize(("kind", "reason"), ODD)
@pytest.mark.parametrize("intent", ["commercial", "non_commercial", ""])
def test_a_document_that_turned_unreadable_is_not_loaded(
    loaded_once, kind, reason, intent
):
    skills, store, document = loaded_once
    if intent:
        licensing.set_use_intent(store, intent)
    _turn_odd(document, kind)

    answer = _within(lambda: skills.load("weights-nc"))

    # No recipe: not the loader's copy either, which no gate has judged.
    assert "content" not in answer, answer
    assert answer["error"].startswith("cannot load skill 'weights-nc': " + reason)


def test_the_restriction_is_read_from_the_text_that_is_returned(
    loaded_once, monkeypatch
):
    skills, store, document = loaded_once
    licensing.set_use_intent(store, "commercial")
    # The file changes between the load's read and any second read: the
    # second sees a document that declares nothing.
    monkeypatch.setattr(licensing, "document_text", lambda path: (PLAIN, ""))

    refused = skills.load("weights-nc")

    assert "content" not in refused, refused
    assert "Settings -> Licensing" in refused["error"]


def test_the_notice_is_read_from_the_text_that_is_returned(loaded_once, monkeypatch):
    skills, _store, _document = loaded_once
    monkeypatch.setattr(licensing, "document_text", lambda path: (PLAIN, ""))

    loaded = skills.load("weights-nc")

    assert loaded["content"] == RESTRICTED
    assert "research only" in loaded["license_notice"]


def test_a_readable_restricted_skill_is_gated_as_before(loaded_once):
    skills, store, _document = loaded_once

    loaded = skills.load("weights-nc")
    assert loaded["content"] == RESTRICTED and "license_notice" in loaded

    licensing.set_use_intent(store, "commercial")
    refused = skills.load("weights-nc")
    assert "content" not in refused and "Settings -> Licensing" in refused["error"]

    licensing.set_confirmed(
        store, "weights-nc", licensing.document_digest(RESTRICTED), True
    )
    again = skills.load("weights-nc")
    assert again["content"] == RESTRICTED and "license_notice" in again


def test_the_licence_page_still_reads_each_document_itself(loaded_once):
    # GET /licensing has no text in hand: it reads the file, as before.
    _skills, _store, document = loaded_once

    assert licensing.skill_restriction(document.parent) == {
        "note": "Weights are released for research only.",
        "license": "",
    }
    document.write_text(PLAIN, encoding="utf-8")
    assert licensing.skill_restriction(document.parent) is None
