"""R7-REV-7: deleting a Skill removes its whole directory, or nothing.

A delete removed a Skill's directory an entry at a time. With a part of it
that cannot be listed (mode 0) or whose files cannot be removed (mode 0555,
or 0600 with no permission to search it), the removal stopped there, after
the entries before it were gone:

* a Skill with no recorded version: ``DELETE /skills/{name}`` answered 500
  with ``SKILL.md`` and ``kernel.py`` already removed. The Skill was no
  longer listed, a retry answered 404, and the rest of the directory stayed
  where it was. ``host.skills.delete`` raised the same way;
* a Skill with a recorded version: the directory was moved aside as
  ``.<name>.delete-<id>``, the delete answered ``ok``, and the part that
  could not be removed stayed in that hidden directory.

Now a delete first looks at the whole directory: each directory in it must
be listable and let its entries be removed, and so must the one that holds
it. When one does not, nothing is removed: Settings answers 500
``skill_write_failed`` naming the part, ``host.skills.delete`` raises the
same, the Skill is still listed with every file, and a retry answers the
same.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import gateway as gateway_mod
from openai4s.skills_loader import SkillVersionService
from tests.test_r5_lead_skill_document_readers import _within

_NOT_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)

FILES = {
    "SKILL.md": "---\nname: odd\ndescription: the first one\n---\nFirst body.\n",
    "kernel.py": "def helper():\n    return 'MARKER-SIDECAR-90a3'\n",
    "references/notes.md": "MARKER-NOTES-5e17\n",
    "references/deep/table.tsv": "a\tb\n1\t2\n",
}
#: What stands in the way, where, and the mode that puts it there.
BLOCKERS = {
    "unlistable": ("odd/references", 0),
    "unlistable_below": ("odd/references/deep", 0),
    "files_not_removable": ("odd/references", 0o555),
    "not_searchable": ("odd/references/deep", 0o600),
    "the_skill_directory": ("odd", 0o555),
    "the_folder_holding_it": (".", 0o555),
}
REASONS = {
    "unlistable": "'odd/references' cannot be listed: Permission denied",
    "unlistable_below": "'odd/references/deep' cannot be listed: Permission denied",
    "files_not_removable": "'odd/references' does not allow its entries to be removed",
    "not_searchable": "'odd/references/deep' does not allow its entries to be removed",
    "the_skill_directory": "'odd' does not allow its entries to be removed",
    "the_folder_holding_it": "'user-skills' does not allow 'odd' to be removed",
}
WEB = "could not delete the Skill directory 'odd': {}. Nothing was removed."
HOST = "cannot delete skill 'odd': {}. Nothing was removed."


@pytest.fixture(params=[False, True], ids=["files_only", "versioned"])
def skill(tmp_path, request):
    """The Skill ``odd``, as files or as an installed version, and Settings."""

    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    root = tmp_path / "data" / "user-skills" / "odd"
    if request.param:
        SkillVersionService(config).install("odd", FILES, require_sidecar_gate=False)
    else:
        for relative, text in FILES.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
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

    try:
        yield config, call, root
    finally:
        # Opened wherever a delete may have left it, so tmp_path can go.
        os.chmod(root.parent, 0o755)
        for entry in root.parent.iterdir():
            for directory in (entry, entry / "references", entry / "references/deep"):
                if directory.is_dir() and not directory.is_symlink():
                    os.chmod(directory, 0o755)


def _tree(base: Path) -> dict[str, object]:
    """Every entry under ``base``: a file's bytes, a directory's mode."""

    found: dict[str, object] = {}
    for directory, dirs, files in os.walk(base):
        for name in dirs:
            path = Path(directory, name)
            found[path.relative_to(base).as_posix()] = oct(os.lstat(path).st_mode)
        for name in files:
            path = Path(directory, name)
            found[path.relative_to(base).as_posix()] = path.read_bytes()
    return found


@pytest.fixture(params=sorted(BLOCKERS))
def blocked(skill, request):
    """``skill`` with one directory set to the mode that stands in the way."""

    config, call, root = skill
    where, mode = BLOCKERS[request.param]
    directory = root.parent / where
    original = os.lstat(directory).st_mode & 0o7777
    before = (os.lstat(root), _tree(root.parent), original)
    os.chmod(directory, mode)
    try:
        yield config, call, root, request.param, directory, before
    finally:
        if os.path.lexists(directory):
            os.chmod(directory, original)


def _intact(root: Path, directory: Path, before) -> None:
    """The directory as it was, every file in it, and nothing beside it."""

    stat_before, tree_before, original = before
    # Not a copy put back: the same directory.
    assert os.lstat(root).st_ino == stat_before.st_ino
    mode = os.lstat(directory).st_mode
    os.chmod(directory, original)
    try:
        # Nothing moved aside, staged or removed; every mode as it was.
        assert _tree(root.parent) == tree_before
    finally:
        os.chmod(directory, mode)


@_NOT_ROOT
def test_a_delete_from_settings_removes_nothing_and_says_why(blocked):
    _config, call, root, blocker, directory, before = blocked

    answers = [call("DELETE", "/skills/odd") for _ in range(2)]

    expected = (
        500,
        {"error": WEB.format(REASONS[blocker]), "code": "skill_write_failed"},
    )
    # And a retry is answered the same: the Skill is still there to delete.
    assert answers == [expected, expected], answers
    _intact(root, directory, before)
    listed = [row["name"] for row in call("GET", "/skills/catalog")[1]["skills"]]
    assert "odd" in listed


@_NOT_ROOT
def test_a_delete_from_a_cell_removes_nothing_and_says_why(blocked):
    config, _call, root, blocker, directory, before = blocked
    skills = SkillService(config)

    for _attempt in range(2):
        with pytest.raises(OSError) as refused:
            _within(lambda: skills.delete("odd"))
        assert str(refused.value) == HOST.format(REASONS[blocker])

    _intact(root, directory, before)
    assert skills.get("odd")["name"] == "odd"


@_NOT_ROOT
@pytest.mark.parametrize(
    "blocked", ["unlistable", "files_not_removable"], indirect=True
)
def test_opened_again_a_delete_removes_the_whole_directory(blocked):
    _config, call, root, _blocker, directory, _before = blocked
    assert call("DELETE", "/skills/odd")[0] == 500

    os.chmod(directory, 0o755)

    status, answer = call("DELETE", "/skills/odd")
    assert (status, answer) == (200, {"ok": True})
    assert sorted(root.parent.iterdir()) == []


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError(errno.EACCES, "Permission denied"),
        OSError(errno.EIO, "Input/output error"),
    ],
    ids=["refused", "any_other_error"],
)
def test_a_listing_the_system_fails_removes_nothing_as_root_too(
    skill, monkeypatch, failure
):
    """Simulated: a process running as root may list and empty any directory.

    The listing call itself is made to fail for ``references``, as it fails
    for anyone else; this runs wherever the suite runs.
    """

    _config, call, root = skill
    before = _tree(root.parent)
    refused = os.path.realpath(root / "references")
    real_scandir = os.scandir

    def scandir(path="."):
        if isinstance(path, (str, os.PathLike)) and os.path.realpath(path) == refused:
            raise type(failure)(failure.errno, failure.strerror, os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    status, answer = call("DELETE", "/skills/odd")
    monkeypatch.undo()

    reason = f"'odd/references' cannot be listed: {failure.strerror}"
    assert (status, answer) == (
        500,
        {"error": WEB.format(reason), "code": "skill_write_failed"},
    )
    assert _tree(root.parent) == before
