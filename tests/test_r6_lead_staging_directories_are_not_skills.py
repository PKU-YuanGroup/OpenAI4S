"""R6-LEAD-6: a directory the daemon stages a Skill in is not a Skill.

A save builds the new Skill directory beside the old one and swaps them:
``.<name>.stage-<id>`` is built, the Skill's directory is moved aside as
``.<name>.backup-<id>``, the stage takes its place, and the backup is
removed. A delete moves the directory aside as ``.<name>.delete-<id>``
first. All three sit in the directory discovery walks, and each holds a
``SKILL.md`` that declares the Skill's own name.

Discovery took them for Skills. It walks in name order, and a name that
starts with a dot comes first: the copy claimed the declared name, and the
Skill's own directory was then dropped as the duplicate. So:

* while a save ran, a reader in another thread was handed the document the
  save was replacing, or a directory that was gone by the time it read;
* a copy left behind -- the daemon stopped between the swap and the removal,
  or the removal failed -- shadowed the Skill from then on. ``load_skill``
  returned the old document, Settings showed the old document, a save from
  Settings was refused as an unsafe path, since the directory it found was
  the hidden one, and a delete removed the Skill's own directory and left
  the copy: the Skill was back, with its old document.

No Skill directory this product makes starts with a dot: a directory name is
letters, digits, ``-`` and ``_``. Now a directory whose name starts with one
is not a Skill, to discovery and to Settings -> Licensing.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import licensing_routes
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.store import get_store

OLD = (
    "---\nname: odd\ndescription: the old one\n"
    "commercial_use: restricted\n---\nOLD body.\n"
)
LEFT_BEHIND = ["backup", "stage", "delete"]


@pytest.fixture
def saved_twice(tmp_path):
    """A Skill imported, then saved again: ``odd`` holds the new document."""

    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    web = SkillCustomizationService(SkillLoader(cfg=config))
    assert web.import_document(content=OLD)["ok"] is True
    saved = web.create_or_update("odd", "the new one", "NEW body.", existing=True)
    assert saved["ok"] is True
    return config, web.loader.user_skills_dir()


def _leave_behind(user, kind: str):
    """What the daemon leaves when it stops before it has removed its copy."""

    copy = user / f".odd.{kind}-0123456789abcdef0123456789abcdef"
    copy.mkdir()
    (copy / "SKILL.md").write_text(OLD, encoding="utf-8")
    return copy


@pytest.mark.parametrize("kind", LEFT_BEHIND)
def test_a_copy_left_behind_does_not_shadow_the_skill(saved_twice, kind):
    config, user = saved_twice
    _leave_behind(user, kind)
    skills = SkillService(config)

    found = skills.loader.discover()

    assert sorted(found) == ["odd"]
    assert found["odd"].root == user / "odd"
    loaded = skills.load("odd")
    assert "NEW body." in loaded["content"] and "OLD body." not in loaded["content"]
    assert "NEW body." in skills.read({"name": "odd"})


@pytest.mark.parametrize("kind", LEFT_BEHIND)
def test_settings_reads_and_saves_the_skill_not_the_copy(saved_twice, kind):
    config, user = saved_twice
    copy = _leave_behind(user, kind)
    web = SkillCustomizationService(SkillLoader(cfg=config))

    assert web.get("odd")["body"] == "NEW body.\n"
    assert [row["name"] for row in web.catalog()] == ["odd"]

    saved = web.create_or_update("odd", "a third", "THIRD body.", existing=True)

    # It was refused as an unsafe path: the directory found was the copy.
    assert saved.get("ok") is True, saved
    assert "THIRD body." in (user / "odd" / "SKILL.md").read_text(encoding="utf-8")
    assert (copy / "SKILL.md").read_text(encoding="utf-8") == OLD

    # A delete removed the Skill's directory and left the copy, which was
    # then the Skill: deleted, it was back with its old document.
    assert web.delete("odd") == {"ok": True}
    assert not (user / "odd").exists()
    assert SkillService(config).loader.discover() == {}
    assert web.get("odd")["code"] == "skill_not_found"


def test_a_reader_during_a_save_is_handed_the_skill(saved_twice):
    """Between the swap and the removal the copy is there: read at that point."""

    config, user = saved_twice
    web = SkillCustomizationService(SkillLoader(cfg=config))
    reader = SkillService(config)
    activate = web.versions.repository.activate
    seen: list = []

    def read_then_activate(*args, **kwargs):
        # The new directory is in place and the old one is still beside it.
        hidden = [entry.name for entry in user.iterdir() if entry.name.startswith(".")]
        assert len(hidden) == 1 and hidden[0].startswith(".odd.backup-"), hidden
        seen.append((sorted(reader.loader.discover()), reader.load("odd")))
        return activate(*args, **kwargs)

    web.versions.repository.activate = read_then_activate
    assert web.create_or_update("odd", "a third", "THIRD body.", existing=True)["ok"]

    listed, loaded = seen[0]
    assert listed == ["odd"]
    assert "THIRD body." in loaded["content"]


def test_the_licence_page_has_one_row_for_the_skill(saved_twice):
    config, user = saved_twice
    for kind in LEFT_BEHIND:
        _leave_behind(user, kind)
    store = get_store(config.db_path)

    rows = licensing_routes.payload(store, config)["restricted_skills"]

    assert [row["name"] for row in rows] == ["odd"]
    assert [root.name for root in licensing_routes._skill_roots(config)] == ["odd"]
    # And confirming that row is what loads it.
    licensing.set_use_intent(store, "commercial")
    assert "Settings -> Licensing" in SkillService(config).load("odd")["error"]
    licensing.set_confirmed(store, rows[0]["name"], rows[0]["digest"], True)
    assert "NEW body." in SkillService(config).load("odd")["content"]


def test_a_hidden_directory_is_no_skill_and_a_dotted_name_inside_is(tmp_path):
    """The rule is the first character of the directory's name, nothing else."""

    user = tmp_path / "data" / "user-skills"
    for directory in (".hidden", "v1.2-notes", "plain"):
        (user / directory).mkdir(parents=True)
        (user / directory / "SKILL.md").write_text(
            f"---\nname: {directory.lstrip('.')}\ndescription: d\n---\nBody.\n",
            encoding="utf-8",
        )
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )

    assert sorted(SkillLoader(cfg=config).discover()) == ["plain", "v1.2-notes"]
