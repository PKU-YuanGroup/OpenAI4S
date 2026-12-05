"""A licence confirmation names the Skill's document, not only its name.

Under a commercial use intent a Skill whose licence restricts commercial use
is refused until someone confirms on Settings -> Licensing that they hold a
licence for it. The confirmation was recorded against the Skill's name, so:

* two different restricted Skills that go by one name -- say one in each of
  two projects -- were confirmed together by one tick, and the page had one
  row for the name, showing the note of whichever it found first;
* a Skill whose document changed after the confirmation (a new model, new
  terms) stayed confirmed.

A confirmation now names the Skill and the SHA-256 of its ``SKILL.md`` as it
is read. The page has a row for each document, and a changed document is
confirmed again. Confirmations recorded before, by name alone, are not read.

Separately, only ``commercial_use: restricted`` restricted: ``no`` and
``non-commercial`` declared nothing, and such a Skill loaded under a
commercial intent with no notice. Both restrict now.

Offline: nothing here starts a kernel or dials out.
"""

from __future__ import annotations

import json

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.skills_loader.versions import project_skills_root
from openai4s.store import get_store


def _document(note: str, value: str = "restricted", body: str = "Fold it.") -> str:
    return (
        "---\nname: lab-fold\ndescription: folds a sequence\n"
        f"commercial_use: {value}\ncommercial_use_note: {note}\n---\n{body}\n"
    )


FIRST = _document("Weights are CC-BY-NC.", body="MARKER-FIRST-0b1e")
SECOND = _document("Data is for academic use only.", body="MARKER-SECOND-7c2d")


@pytest.fixture
def daemon(tmp_path):
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    store = get_store(config.db_path)
    return config, store


def _write(root, text: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(text, encoding="utf-8")


def _two_projects(config, store) -> tuple[str, str]:
    one = store.create_project(name="One")["project_id"]
    two = store.create_project(name="Two")["project_id"]
    _write(project_skills_root(config, one) / "lab-fold", FIRST)
    _write(project_skills_root(config, two) / "lab-fold", SECOND)
    return one, two


def _in(config, project_id: str) -> SkillService:
    skills = SkillService(config)
    skills.set_scope(project_id=project_id)
    return skills


def _rows(store, config) -> list[dict]:
    return licensing_routes.payload(store, config)["restricted_skills"]


def test_two_skills_of_one_name_are_two_rows_each_with_its_note(daemon):
    config, store = daemon
    _two_projects(config, store)

    rows = _rows(store, config)

    # In the order the projects are listed; each row is one document.
    assert sorted((row["name"], row["digest"], row["note"]) for row in rows) == sorted(
        [
            ("lab-fold", licensing.document_digest(FIRST), "Weights are CC-BY-NC."),
            (
                "lab-fold",
                licensing.document_digest(SECOND),
                "Data is for academic use only.",
            ),
        ]
    )
    assert [row["confirmed"] for row in rows] == [False, False]


def test_confirming_one_of_them_does_not_confirm_the_other(daemon):
    config, store = daemon
    one, two = _two_projects(config, store)
    licensing.set_use_intent(store, "commercial")

    licensing.set_confirmed(store, "lab-fold", licensing.document_digest(FIRST), True)

    assert "MARKER-FIRST-0b1e" in _in(config, one).load("lab-fold")["content"]
    refused = _in(config, two).load("lab-fold")
    assert "content" not in refused and "Settings -> Licensing" in refused["error"]
    with pytest.raises(PermissionError, match="Settings -> Licensing"):
        _in(config, two).read({"name": "lab-fold"})
    # And a kernel of each project: the second one does not import it.
    refusals = licensing.kernel_refusals(
        store,
        [
            ("lab-fold", "one-fold", project_skills_root(config, one) / "lab-fold"),
            ("lab-fold", "two-fold", project_skills_root(config, two) / "lab-fold"),
        ],
    )
    assert list(refusals) == ["two-fold"]
    confirmed = {row["note"]: row["confirmed"] for row in _rows(store, config)}
    assert confirmed == {
        "Weights are CC-BY-NC.": True,
        "Data is for academic use only.": False,
    }


def test_a_changed_document_is_confirmed_again(daemon):
    config, store = daemon
    root = config.data_dir / "user-skills" / "lab-fold"
    _write(root, FIRST)
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "lab-fold", licensing.document_digest(FIRST), True)
    skills = SkillService(config)
    assert "MARKER-FIRST-0b1e" in skills.load("lab-fold")["content"]

    changed = FIRST.replace("MARKER-FIRST-0b1e", "MARKER-CHANGED-5e9a")
    _write(root, changed)

    refused = skills.load("lab-fold")
    assert "content" not in refused
    assert "SKILL.md as it is now" in refused["error"]
    with pytest.raises(PermissionError):
        skills.read({"name": "lab-fold", "path": "SKILL.md"})
    (row,) = _rows(store, config)
    assert row["digest"] == licensing.document_digest(changed)
    assert row["confirmed"] is False

    licensing.set_confirmed(store, row["name"], row["digest"], True)
    assert "MARKER-CHANGED-5e9a" in skills.load("lab-fold")["content"]


def test_a_confirmation_recorded_by_name_alone_is_not_read(daemon):
    """What an install confirmed before the upgrade: each is confirmed again."""

    config, store = daemon
    _write(config.data_dir / "user-skills" / "lab-fold", FIRST)
    store.set_setting("licensing_confirmed_skills", json.dumps(["lab-fold"]))
    licensing.set_use_intent(store, "commercial")

    assert "Settings -> Licensing" in SkillService(config).load("lab-fold")["error"]
    assert [row["confirmed"] for row in _rows(store, config)] == [False]


def test_withdrawing_one_document_leaves_the_others(daemon):
    config, store = daemon
    one, two = _two_projects(config, store)
    licensing.set_use_intent(store, "commercial")
    for text in (FIRST, SECOND):
        licensing.set_confirmed(
            store, "lab-fold", licensing.document_digest(text), True
        )

    licensing.set_confirmed(store, "lab-fold", licensing.document_digest(SECOND), False)

    assert "content" in _in(config, one).load("lab-fold")
    assert "content" not in _in(config, two).load("lab-fold")
    assert licensing.confirmed_documents(store) == {
        ("lab-fold", licensing.document_digest(FIRST))
    }


@pytest.mark.parametrize("value", ["no", "non-commercial", '"No"', "Non-Commercial"])
def test_no_and_non_commercial_restrict(daemon, value):
    config, store = daemon
    text = _document("Research use only.", value=value)
    _write(config.data_dir / "user-skills" / "lab-fold", text)
    skills = SkillService(config)

    loaded = skills.load("lab-fold")
    assert "Research use only." in loaded["license_notice"]
    assert [row["name"] for row in _rows(store, config)] == ["lab-fold"]

    licensing.set_use_intent(store, "commercial")
    assert "Settings -> Licensing" in skills.load("lab-fold")["error"]
    licensing.set_confirmed(store, "lab-fold", licensing.document_digest(text), True)
    assert "content" in skills.load("lab-fold")


def test_a_skill_that_allows_commercial_use_is_not_restricted(daemon):
    config, store = daemon
    _write(
        config.data_dir / "user-skills" / "lab-fold",
        _document("Weights are Apache-2.0.", value="yes"),
    )
    licensing.set_use_intent(store, "commercial")

    loaded = SkillService(config).load("lab-fold")
    assert "content" in loaded and "license_notice" not in loaded
    assert _rows(store, config) == []


@pytest.mark.parametrize(
    "digest",
    [None, "", "0" * 63, "0" * 65, "G" * 64, "A" * 64, 7],
    ids=["missing", "empty", "short", "long", "not hex", "upper case", "a number"],
)
def test_a_confirmation_without_a_document_digest_is_refused(daemon, digest):
    _config, store = daemon

    with pytest.raises(ValueError, match="digest"):
        licensing.set_confirmed(store, "lab-fold", digest, True)
    assert licensing.confirmed_documents(store) == set()
