"""R6-REV-5: a save does not replace a Skill directory it cannot read.

A save of a Skill keeps what it does not edit: the frontmatter the form does
not own, and every other file in the Skill's directory. It learns what is
there by asking whether ``SKILL.md`` exists. For a directory the daemon may
not enter -- mode 0, another user's -- that has no answer, and
``Path.exists`` gives two:

* up to Python 3.13 it raises ``PermissionError``, out of the request;
* from 3.14 it answers ``False``, which here meant "a new Skill". The save
  answered 200 and swapped the whole directory for one holding the new
  ``SKILL.md`` alone: ``kernel.py``, the references and every field of the
  old frontmatter were gone from the Skill, and the directory it could not
  read was left beside it under a hidden name.

Settings -> Skills did this (``PUT|PATCH /skills/{name}``, ``POST /skills``,
``POST /skills/import``), and so did ``host.skills.edit`` from a Cell.

Now the question is asked once, and "cannot be told" is not "no":

* a request that rewrites the document it read answers 409
  ``skill_document_unreadable`` with the system's reason, as it does for any
  other document it cannot read (R5-LEAD-1);
* an import of a whole document answers ``skill_write_failed``, as it does
  where the directory cannot be read as a package (R5-REV-6);
* ``host.skills.edit`` raises with the same reason;
* nothing is written, and nothing is left beside the directory.

And ``DELETE /skills/{name}`` said ``ok`` for this directory while every file
of it was still there. It answers ``skill_write_failed`` when the directory
is still there afterwards.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import gateway as gateway_mod
from tests.test_r5_lead_skill_document_readers import GOOD_DOC, _within

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)

FIRST = (
    "---\nname: odd\ndescription: the first one\nlicense: CC-BY-NC-4.0\n"
    "requirements: [gpu]\n---\nFirst body.\n"
)
FILES = {
    "SKILL.md": FIRST,
    "kernel.py": "def helper():\n    return 'MARKER-SIDECAR-4e1b'\n",
    "references/notes.md": "MARKER-NOTES-93c0\n",
}
WHOLE = "---\nname: odd\ndescription: imported\n---\nImported body.\n"
NEW = {"description": "new", "body": "New body."}
CANNOT_READ = "cannot read SKILL.md: "
REWRITES = [
    ("PUT", "/skills/odd", NEW),
    ("PATCH", "/skills/odd", NEW),
    ("POST", "/skills", {"name": "odd", **NEW}),
    ("POST", "/skills/import", {"name": "odd", **NEW}),
]


@pytest.fixture
def daemon(tmp_path):
    """A readable Skill beside ``odd``, whose directory is mode 0."""

    good = tmp_path / "skills" / "good"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text(GOOD_DOC, encoding="utf-8")
    root = tmp_path / "data" / "user-skills" / "odd"
    for relative, text in FILES.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    handler = object.__new__(
        gateway_mod.make_handler(config, gateway_mod.WSHub(), SimpleNamespace())
    )

    def call(method: str, path: str, body: dict | None = None):
        replies: list = []
        handler._query = lambda: {}
        handler._body = lambda: body or {}
        handler._json = lambda value, code=200: replies.append((code, value))
        _within(lambda: handler._api(method, path))
        assert replies, (method, path)
        return replies[-1]

    os.chmod(root, 0)
    try:
        yield config, call, root
    finally:
        for entry in root.parent.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                os.chmod(entry, 0o755)


def _nothing_was_replaced(root, before: os.stat_result) -> None:
    """The directory is the one that was there, with every file as it was."""

    now = os.lstat(root)
    assert (now.st_ino, now.st_mode) == (before.st_ino, before.st_mode)
    # Nothing beside it either: no staged copy, no directory moved aside.
    assert sorted(entry.name for entry in root.parent.iterdir()) == ["odd"]
    os.chmod(root, 0o755)
    try:
        found = {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in root.rglob("*")
            if path.is_file()
        }
    finally:
        os.chmod(root, 0)
    assert found == FILES


@pytest.mark.parametrize(("method", "path", "body"), REWRITES)
def test_a_request_that_rewrites_what_it_read_answers_409_and_replaces_nothing(
    daemon, method, path, body
):
    _config, call, root = daemon
    before = os.lstat(root)

    status, answer = call(method, path, body)

    assert (status, answer["code"]) == (409, "skill_document_unreadable"), answer
    assert answer["error"].startswith(CANNOT_READ)
    _nothing_was_replaced(root, before)


def test_an_import_of_a_whole_document_fails_the_write_and_replaces_nothing(daemon):
    _config, call, root = daemon
    before = os.lstat(root)

    status, answer = call("POST", "/skills/import", {"content": WHOLE})

    # It reads no document, and it keeps the Skill's other files beside the
    # one it brings: a write that could not be made (R5-REV-6).
    assert (status, answer["code"]) == (500, "skill_write_failed"), answer
    assert answer["error"].startswith("cannot read the Skill directory 'odd': ")
    _nothing_was_replaced(root, before)


@pytest.mark.parametrize(
    "spec",
    [
        {"name": "odd", "content": WHOLE},
        {"name": "odd", "path": "notes.md", "content": "a note\n"},
        {"name": "odd", "old_string": "First", "content": "Second"},
    ],
    ids=["the_document", "another_file", "a_replacement"],
)
def test_an_edit_from_a_cell_is_refused_and_replaces_nothing(daemon, spec):
    config, _call, root = daemon
    before = os.lstat(root)
    skills = SkillService(config)

    with pytest.raises(PermissionError) as refused:
        _within(lambda: skills.edit(spec))

    assert str(refused.value).startswith("cannot edit skill 'odd': " + CANNOT_READ)
    _nothing_was_replaced(root, before)


def test_a_delete_that_removed_nothing_does_not_say_ok(daemon):
    _config, call, root = daemon
    before = os.lstat(root)

    status, answer = call("DELETE", "/skills/odd")

    assert (status, answer["code"]) == (500, "skill_write_failed"), answer
    assert answer["error"].startswith("could not delete the Skill directory 'odd': ")
    _nothing_was_replaced(root, before)
    # It is still listed: nothing was removed, and the catalogue says so.
    listed = [row["name"] for row in call("GET", "/skills/catalog")[1]["skills"]]
    assert "odd" in listed


def test_opened_again_a_save_keeps_the_other_files_and_a_delete_removes_them(daemon):
    _config, call, root = daemon
    assert call("PUT", "/skills/odd", NEW)[0] == 409

    os.chmod(root, 0o755)

    status, answer = call("PUT", "/skills/odd", NEW)
    assert (status, answer.get("ok")) == (200, True), answer
    document = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "New body." in document and "description: new" in document
    # The frontmatter the form does not own, and the files beside it.
    assert "license: CC-BY-NC-4.0" in document and "requirements: [gpu]" in document
    assert (root / "kernel.py").read_text(encoding="utf-8") == FILES["kernel.py"]
    assert (root / "references" / "notes.md").is_file()

    status, answer = call("DELETE", "/skills/odd")
    assert status == 200 and "error" not in answer, answer
    assert not root.exists()


@pytest.mark.parametrize("target", ["missing.md", "kernel.py"])
def test_a_document_that_is_a_link_is_still_refused_as_unsafe(daemon, target):
    """The one question asked is ``lstat``: a link is a link, dangling or not."""

    _config, call, root = daemon
    os.chmod(root, 0o755)
    (root / "SKILL.md").unlink()
    os.symlink(target, root / "SKILL.md")

    for method, path, body in REWRITES + [
        ("POST", "/skills/import", {"content": WHOLE})
    ]:
        status, answer = call(method, path, body)
        assert (status, answer["code"]) == (400, "skill_name_unsafe"), (method, answer)
    assert os.readlink(root / "SKILL.md") == target
    assert (root / "kernel.py").read_text(encoding="utf-8") == FILES["kernel.py"]
