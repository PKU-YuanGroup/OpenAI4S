"""Property tests for a Skill's directory on disk, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
Skills are real directories under a real data directory, and the doors are
the ones the daemon serves: the Host's ``host.skills.edit`` and ``.delete``,
and Settings' save and delete (``SkillCustomizationService``).

| bug class | property | fixes |
|-----------|----------|-------|
| a save or a delete of a Skill with a part it cannot list, enter or empty does half its work: files dropped from a save, a delete that stops part way | `test_a_skill_save_or_delete_is_whole_or_changes_nothing` | d2091d4ce, eae4fb9e4, 1629b2d32 |
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillVersionService

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)

_FILES = {
    "SKILL.md": "---\nname: {name}\ndescription: the first one\n---\nFirst body.\n",
    "kernel.py": "def helper():\n    return 'first'\n",
    "references/notes.md": "the notes\n",
    "references/deep/table.tsv": "a\tb\n1\t2\n",
}
_NEW_KERNEL = "def helper():\n    return 'second'\n"

#: What stands in the way, as the entry (relative to the Skill's directory;
#: ``""`` is the directory, ``".."`` the folder holding it) and its mode.
_BLOCKERS = {
    "none": None,
    "unlistable": ("references", 0),
    "unlistable_below": ("references/deep", 0),
    "files_not_removable": ("references", 0o555),
    "not_searchable": ("references/deep", 0o600),
    "skill_directory_locked": ("", 0o555),
    "skill_directory_unenterable": ("", 0),
    "folder_holding_it_locked": ("..", 0o555),
    "unreadable_file": ("kernel.py", 0),
}


@pytest.fixture(scope="module")
def config(tmp_path_factory):
    base = tmp_path_factory.mktemp("skill-packages")
    (base / "skills").mkdir()
    config = Config(
        data_dir=base / "data",
        skills_dir=base / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return config


def _unlock(base: Path) -> None:
    """Every directory under ``base`` listable and writable, each file readable."""

    if not os.path.lexists(base):
        return
    os.chmod(base, 0o755)
    for directory, dirs, files in os.walk(base):
        for entry in dirs:
            os.chmod(os.path.join(directory, entry), 0o755)
        for entry in files:
            os.chmod(os.path.join(directory, entry), 0o644)


def _tree(root: Path) -> dict[str, str] | None:
    """Each file under ``root`` and its text, or None where ``root`` is gone."""

    if not os.path.lexists(root):
        return None
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _answer(call) -> bool:
    """Whether the door answered success: no exception, no ``error``."""

    try:
        reply = call()
    except (OSError, ValueError, KeyError):
        return False  # an exception is a refusal
    return isinstance(reply, dict) and "error" not in reply


@given(
    door=st.sampled_from(["host_edit", "web_save", "host_delete", "web_delete"]),
    blocker=st.sampled_from(sorted(_BLOCKERS)),
    versioned=st.booleans(),
)
@example(door="web_save", blocker="unlistable", versioned=False)
@example(door="host_edit", blocker="unlistable", versioned=True)
@example(door="host_delete", blocker="files_not_removable", versioned=False)
@example(door="web_delete", blocker="unlistable", versioned=False)
@example(door="web_save", blocker="skill_directory_unenterable", versioned=False)
@example(door="host_edit", blocker="skill_directory_unenterable", versioned=True)
def test_a_skill_save_or_delete_is_whole_or_changes_nothing(
    config, door, blocker, versioned
):
    """A save of a Skill keeps every file it does not edit and a delete
    removes the whole directory, or either refuses and leaves every file of
    the Skill as it was -- whatever part of the directory cannot be listed,
    entered, read or emptied; with nothing in the way each succeeds.

    Generalises: d2091d4ce, eae4fb9e4, 1629b2d32.
    """
    personal = Path(config.data_dir) / "user-skills"
    personal.mkdir(parents=True, exist_ok=True)
    name = f"odd{uuid.uuid4().hex[:10]}"
    files = {path: text.format(name=name) for path, text in _FILES.items()}
    root = personal / name
    if versioned:
        SkillVersionService(config).install(name, files, require_sidecar_gate=False)
    else:
        for relative, text in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
    assert _tree(root) == files

    where = _BLOCKERS[blocker]
    try:
        if where is not None:
            os.chmod(root / where[0], where[1])
        host = SkillService(config)
        web = SkillCustomizationService(host.loader)
        calls = {
            "host_edit": lambda: host.edit(
                {"name": name, "path": "kernel.py", "content": _NEW_KERNEL}
            ),
            "web_save": lambda: web.create_or_update(
                name, "the second one", "Second body.\n", existing=True
            ),
            "host_delete": lambda: host.delete(name),
            "web_delete": lambda: web.delete(name),
        }
        succeeded = _answer(calls[door])
    finally:
        _unlock(personal)
    after = _tree(root)
    leftovers = sorted(p.name for p in personal.iterdir() if name in p.name)
    shutil.rmtree(personal)

    if not succeeded:
        assert after == files, "a refused change left the Skill changed"
    elif door.endswith("delete"):
        assert after is None, "a delete answered success with the Skill there"
        assert leftovers == [], f"a delete left part of the Skill: {leftovers}"
    elif door == "host_edit":
        assert after == {**files, "kernel.py": _NEW_KERNEL}, after
    else:
        assert after is not None and "Second body." in after["SKILL.md"], after
        assert {k: v for k, v in after.items() if k != "SKILL.md"} == {
            k: v for k, v in files.items() if k != "SKILL.md"
        }, "a save dropped or changed a file it does not edit"
    if blocker == "none":
        assert succeeded, f"{door} refused a Skill with nothing in the way"
