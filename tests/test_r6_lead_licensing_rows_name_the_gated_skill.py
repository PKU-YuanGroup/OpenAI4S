"""R6-LEAD-2: Settings -> Licensing lists a restricted Skill under the name the gate asks for.

The licence gate refuses a restricted Skill until a confirmation names it,
and the name it asks about is the Skill's own: the ``name``
its frontmatter declares, or its directory's when it declares none.
``GET /licensing`` listed each restricted Skill under its directory's name,
always. For a Skill whose two names differ -- an import whose folder is named
after a repository, a document whose ``name`` was edited -- the row showed
one name and the gate waited for the other: confirming the row recorded a
name the gate never asked about. Settings then read "confirmed" and every
load was still refused, with a message that sent the user back to the same
page.

A second gap in the same list: it walked the bundled directory and the user's,
and not the members of a collection, which sit one level lower. A restricted
member was refused by the gate and had no row to confirm.

Now a row carries the name the loader gives the Skill, and members of a
collection are listed.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import json

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.store import get_store

RECIPE = "Load the weights and predict.\n"


def _restricted(name_line: str) -> str:
    return (
        "---\n" + name_line + "description: research-only weights\n"
        "commercial_use: restricted\n---\n" + RECIPE
    )


#: directory -> (document, the name the loader gives the Skill)
USER_SKILLS = {
    "same-name": (_restricted("name: same-name\n"), "same-name"),
    "imported_repo_dir": (_restricted("name: weights-nc\n"), "weights-nc"),
    "quoted-dir": (_restricted('name: "quoted-weights"\n'), "quoted-weights"),
    "commented-dir": (
        _restricted("name: commented-weights  # renamed in May\n"),
        "commented-weights",
    ),
    "no-name-declared": (_restricted(""), "no-name-declared"),
    # The loader takes no metadata from a document that starts with a
    # byte-order mark, so this Skill goes by its directory's name.
    "saved-with-a-mark": (
        "\ufeff" + _restricted("name: marked-weights\n"),
        "saved-with-a-mark",
    ),
}


@pytest.fixture
def world(tmp_path):
    for directory, (document, _name) in USER_SKILLS.items():
        root = tmp_path / "data" / "user-skills" / directory
        root.mkdir(parents=True)
        (root / "SKILL.md").write_bytes(document.encode("utf-8"))
    bundled = tmp_path / "skills"
    collection = bundled / "bio"
    (collection / "member-nc").mkdir(parents=True)
    (collection / "COLLECTION.json").write_text(
        json.dumps({"id": "bio", "prompt_line": "bio: {count}", "schema_version": 1}),
        encoding="utf-8",
    )
    (collection / "member-nc" / "SKILL.md").write_text(
        _restricted("name: member-nc\n"), encoding="utf-8"
    )
    (collection / "member-free").mkdir()
    (collection / "member-free" / "SKILL.md").write_text(
        "---\nname: member-free\ndescription: free\n---\nBody.\n", encoding="utf-8"
    )
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=bundled,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    store = get_store(config.db_path)
    licensing.set_use_intent(store, "commercial")
    return config, store, SkillService(config)


def _rows(store, config) -> dict:
    listed = licensing_routes.payload(store, config)["restricted_skills"]
    return {row["name"]: row for row in listed}


def test_each_row_is_named_as_the_loader_names_the_skill(world):
    config, store, skills = world
    skills.loader.discover()

    expected = sorted(name for _doc, name in USER_SKILLS.values()) + ["member-nc"]
    assert sorted(_rows(store, config)) == sorted(expected)
    for name in expected:
        assert skills.loader.get(name).name == name


@pytest.mark.parametrize("directory", sorted(USER_SKILLS))
def test_confirming_the_listed_row_is_what_loads_the_skill(world, directory):
    config, store, skills = world
    document, name = USER_SKILLS[directory]
    assert "Settings -> Licensing" in skills.load(name)["error"]

    # What the page does: confirm the row by the name and digest it carries.
    row = _rows(store, config)[name]
    assert row["confirmed"] is False
    licensing.set_confirmed(store, row["name"], row["digest"], True)

    assert _rows(store, config)[name]["confirmed"] is True
    loaded = skills.load(name)
    assert loaded.get("content") == document, loaded
    assert "license_notice" in loaded


def test_a_restricted_member_of_a_collection_has_a_row_to_confirm(world):
    config, store, skills = world
    assert "Settings -> Licensing" in skills.load("member-nc")["error"]

    rows = _rows(store, config)
    assert "member-nc" in rows and "member-free" not in rows
    member = rows["member-nc"]
    licensing.set_confirmed(store, member["name"], member["digest"], True)

    assert "content" in skills.load("member-nc")


def test_a_row_confirmed_is_the_only_one_that_loads(world):
    config, store, skills = world
    row = _rows(store, config)["weights-nc"]
    licensing.set_confirmed(store, row["name"], row["digest"], True)

    assert "content" in skills.load("weights-nc")
    for other in ("same-name", "quoted-weights", "member-nc"):
        assert "content" not in skills.load(other), other
    confirmed = {n for n, row in _rows(store, config).items() if row["confirmed"]}
    assert confirmed == {"weights-nc"}
