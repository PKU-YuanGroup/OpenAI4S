"""R6-LEAD-5: a Skill directory that cannot be entered costs that Skill only.

Discovery asked ``(child / "SKILL.md").exists()`` of every directory. For a
directory the process may not enter -- mode 0, or another user's -- that
question has no answer, and ``Path.exists`` gives two different ones:

* up to Python 3.13 it raises ``PermissionError``. Raised out of discovery,
  one such directory took the whole catalogue with it: no Skill could be
  listed, searched or loaded, the readable ones included;
* from 3.14 it answers ``False``, and the directory was no Skill at all: it
  left the catalogue without a word.

R5-ROB-1 already said what a Skill whose document cannot be read is: listed,
with the reason, and not loaded. A directory that cannot be entered is one
of those. Now it is on every Python.

Two more readers asked the same way and raised the same way up to 3.13: the
one that takes a bundled directory for a collection (``COLLECTION.json``),
and ``GET /licensing``, which walks the Skill directories itself. A closed
directory is no collection, and has no row on that page.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import json
import os

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.store import get_store

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)

FINE = (
    "---\nname: fine\ndescription: a readable one\n"
    "commercial_use: restricted\n---\nFine body.\n"
)
ODD = (
    "---\nname: declared-odd\ndescription: behind a closed door\n"
    "commercial_use: restricted\n---\nOdd body.\n"
)
REASON = "cannot read SKILL.md: "


def _config(tmp_path) -> Config:
    (tmp_path / "skills").mkdir(exist_ok=True)
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return config


@pytest.fixture(params=["user", "bundled"])
def closed(tmp_path, request):
    """A readable Skill beside one whose directory is mode 0, in one root."""

    bundled = tmp_path / "skills"
    user = tmp_path / "data" / "user-skills"
    base = user if request.param == "user" else bundled
    for directory, document in (("fine", FINE), ("odd", ODD)):
        (base / directory).mkdir(parents=True)
        (base / directory / "SKILL.md").write_text(document, encoding="utf-8")
        (base / directory / "kernel.py").write_text("X = 1\n", encoding="utf-8")
        (base / directory / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    config = _config(tmp_path)
    odd = base / "odd"
    os.chmod(odd, 0)
    try:
        yield config, SkillService(config), odd
    finally:
        os.chmod(odd, 0o755)


def test_the_readable_skills_are_still_discovered(closed):
    _config_, skills, _odd = closed

    skills.loader.discover()

    assert skills.load("fine")["content"] == FINE
    assert [row["name"] for row in skills.search({"query": "readable"})] == ["fine"]


def test_the_closed_directory_is_listed_with_the_reason(closed):
    _config_, skills, odd = closed

    found = skills.loader.discover()

    # It goes by its directory's name: what it declares cannot be read.
    assert sorted(found) == ["fine", "odd"]
    assert found["odd"].name == "odd" and found["odd"].root == odd
    assert found["odd"].document_error.startswith(REASON)
    assert found["odd"].has_kernel is False
    assert skills.loader.get("odd").sidecar_gate()["ok"] is False


def test_the_closed_directory_is_not_loaded_and_says_why(closed):
    _config_, skills, _odd = closed

    answer = skills.load("odd")

    assert "content" not in answer
    assert answer["error"].startswith("cannot load skill 'odd': " + REASON)


def test_opened_again_it_is_the_skill_it_declares(closed):
    _config_, skills, odd = closed
    assert skills.loader.discover()["odd"].document_error

    os.chmod(odd, 0o755)

    found = skills.loader.discover()
    assert found["odd"].name == "declared-odd"
    assert found["odd"].document_error == "" and found["odd"].has_kernel is True
    assert skills.load("declared-odd")["content"] == ODD


def test_the_licence_page_answers_and_lists_what_it_can_read(closed):
    """``GET /licensing`` walks the directories itself: it raised up to 3.13."""

    config, _skills, odd = closed
    store = get_store(config.db_path)

    answer = licensing_routes.payload(store, config)

    # What the closed Skill declares cannot be read, so it has no row; the
    # gate does not load it either.
    assert [row["name"] for row in answer["restricted_skills"]] == ["fine"]
    listed = {row["name"] for row in answer["third_party"] if row["kind"] == "skill"}
    assert "odd" not in listed
    assert ("fine" in listed) is (odd.parent == config.skills_dir)

    os.chmod(odd, 0o755)
    rows = licensing_routes.payload(store, config)["restricted_skills"]
    assert [row["name"] for row in rows] == ["declared-odd", "fine"]


def test_a_closed_collection_is_no_collection_and_takes_nothing_else_down(tmp_path):
    """The reader of ``COLLECTION.json`` raised for it up to Python 3.13."""

    bundled = tmp_path / "skills"
    (bundled / "fine").mkdir(parents=True)
    (bundled / "fine" / "SKILL.md").write_text(FINE, encoding="utf-8")
    collection = bundled / "bio"
    (collection / "member").mkdir(parents=True)
    (collection / "COLLECTION.json").write_text(
        json.dumps({"id": "bio", "prompt_line": "bio: {count}", "schema_version": 1}),
        encoding="utf-8",
    )
    (collection / "member" / "SKILL.md").write_text(
        ODD.replace("declared-odd", "member"), encoding="utf-8"
    )
    config = _config(tmp_path)
    skills = SkillService(config)
    assert sorted(skills.loader.discover()) == ["fine", "member"]
    assert list(skills.loader.collections()) == ["bio"]
    store = get_store(config.db_path)

    os.chmod(collection, 0)
    try:
        found = skills.loader.discover()

        assert skills.loader.collections() == {}
        # Whether it holds a marker or a document cannot be told: it is
        # listed as what cannot be read, and its members are not found.
        assert sorted(found) == ["bio", "fine"]
        assert found["bio"].document_error.startswith(REASON)
        assert skills.load("fine")["content"] == FINE
        rows = licensing_routes.payload(store, config)["restricted_skills"]
        assert [row["name"] for row in rows] == ["fine"]
    finally:
        os.chmod(collection, 0o755)

    assert sorted(skills.loader.discover()) == ["fine", "member"]
    rows = licensing_routes.payload(store, config)["restricted_skills"]
    assert [row["name"] for row in rows] == ["fine", "member"]


def test_the_licence_page_takes_for_a_collection_what_the_loader_does(tmp_path):
    """A marker the loader cannot read as JSON: its members are not Skills."""

    bundled = tmp_path / "skills"
    (bundled / "bio" / "member").mkdir(parents=True)
    (bundled / "bio" / "COLLECTION.json").write_text("{not json", encoding="utf-8")
    (bundled / "bio" / "member" / "SKILL.md").write_text(
        ODD.replace("declared-odd", "member"), encoding="utf-8"
    )
    config = _config(tmp_path)
    skills = SkillService(config)

    assert skills.loader.collections() == {}
    assert skills.loader.discover() == {}
    rows = licensing_routes.payload(get_store(config.db_path), config)
    assert rows["restricted_skills"] == []
