"""Two Skill readers, pinned where a mutation of them went unnoticed.

The review of R6 mutated the Skill readers and ran the suite; two of the
mutants it made passed every test:

* ``entry_exists`` answers "no", not "cannot be told", for a path one of
  whose parents is a regular file (``NotADirectoryError``). Dropping that
  case answered ``None`` there, and nothing asked about such a path.
  ``host.skills.edit`` does: an edit that names a Skill whose directory is
  a regular file is refused as an unsafe path, and leaves the file alone.
* ``_read_collection`` looks at ``COLLECTION.json`` with ``is_file`` before
  it reads it. Dropping the look reads a FIFO there, and the read waits for
  a writer that never comes: every listing of the bundled Skills hung. No
  test put a FIFO there.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.loader import _read_collection, entry_exists
from tests.test_r5_lead_skill_document_readers import _needs_fifo, _release, _within

FINE = "---\nname: fine\ndescription: a readable one\n---\nFine body.\n"
#: Each answer below comes in well under a second; a hang fails the test.
WAIT_S = 5.0


def _config(tmp_path) -> Config:
    (tmp_path / "skills").mkdir(exist_ok=True)
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return config


def test_a_path_below_a_regular_file_does_not_exist(tmp_path):
    plain = tmp_path / "plain.txt"
    plain.write_text("not a directory\n", encoding="utf-8")
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "SKILL.md").write_text(FINE, encoding="utf-8")

    assert entry_exists(plain / "SKILL.md") is False
    assert entry_exists(plain / "deeper" / "SKILL.md") is False
    # The other two answers, beside it.
    assert entry_exists(tmp_path / "missing" / "SKILL.md") is False
    assert entry_exists(tmp_path / "folder" / "SKILL.md") is True


def test_an_edit_naming_a_skill_whose_directory_is_a_file_is_refused(tmp_path):
    config = _config(tmp_path)
    stray = config.data_dir / "user-skills" / "stray"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("a file where a Skill directory would be\n", encoding="utf-8")

    with pytest.raises(ValueError, match="^unsafe user Skill path$"):
        SkillService(config).edit(
            {"name": "stray", "content": FINE.replace("fine", "stray")}
        )

    assert stray.read_text(encoding="utf-8") == (
        "a file where a Skill directory would be\n"
    )
    assert sorted(entry.name for entry in stray.parent.iterdir()) == ["stray"]


@_needs_fifo
def test_a_collection_marker_that_is_a_fifo_is_no_collection_and_holds_nothing(
    tmp_path,
):
    config = _config(tmp_path)
    (config.skills_dir / "fine").mkdir()
    (config.skills_dir / "fine" / "SKILL.md").write_text(FINE, encoding="utf-8")
    collection = config.skills_dir / "bio"
    (collection / "member").mkdir(parents=True)
    (collection / "member" / "SKILL.md").write_text(
        FINE.replace("fine", "member"), encoding="utf-8"
    )
    marker = collection / "COLLECTION.json"
    os.mkfifo(marker)
    loader = SkillLoader(cfg=config)
    try:
        assert _within(lambda: _read_collection(collection), WAIT_S) is None
        assert _within(loader.collections, WAIT_S) == {}
        # Not a collection, and no Skill either: its members are not found.
        assert sorted(_within(loader.discover, WAIT_S)) == ["fine"]
    finally:
        _release(marker)
