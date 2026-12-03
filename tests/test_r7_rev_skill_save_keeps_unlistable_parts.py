"""R7-REV-2: a save that would leave part of a Skill behind is refused.

A save of a Skill keeps every file of its directory that it does not edit: it
reads the directory as a package, writes the package with its edit into a
staged copy, swaps the copy in and removes the old directory. The package
was read with ``Path.rglob``, which passes over a subdirectory it cannot list
-- mode 0, another user's -- without a word, on Python 3.10 to 3.14 alike.

So a save of a Skill holding such a subdirectory answered success, and the
Skill it left had none of the files in it. Removing the old directory with
``rmtree(ignore_errors=True)`` could not remove that part either: it stayed
beside the Skill in a hidden ``.<name>.backup-<id>`` directory that nothing
lists. Settings -> Skills did this (``PUT|PATCH /skills/{name}``,
``POST /skills``, ``POST /skills/import``), and so did ``host.skills.edit``
and ``host.skills.publish`` from a Cell.

Now reading the package lists every subdirectory it keeps, and one it cannot
list fails the read, with the Skill's directory and the part named. Settings
answers 500 ``skill_write_failed``; ``host.skills.edit`` and ``publish`` raise
it out of the dispatcher, and the kernel manager answers the host call with
it as the error. The Skill's directory is left as it was, and nothing is
staged or moved aside.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.host_dispatch import build_dispatcher
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from tests.test_r5_lead_skill_document_readers import _within

_NOT_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)

FIRST = "---\nname: odd\ndescription: the first one\n---\nFirst body.\n"
FILES = {
    "SKILL.md": FIRST,
    "kernel.py": "def helper():\n    return 'MARKER-SIDECAR-2b7e'\n",
    "references/notes.md": "MARKER-NOTES-c41d\n",
    "references/deep/table.tsv": "a\tb\n1\t2\n",
}
WHOLE = "---\nname: odd\ndescription: imported\n---\nImported body.\n"
NEW = {"description": "new", "body": "New body."}
SAVES = [
    ("PUT", "/skills/odd", NEW),
    ("PATCH", "/skills/odd", NEW),
    ("POST", "/skills", {"name": "odd", **NEW}),
    ("POST", "/skills/import", {"name": "odd", **NEW}),
    ("POST", "/skills/import", {"content": WHOLE}),
]
SAVE_IDS = ["put", "patch", "create", "import_form", "import_document"]
EDITS = [
    {"name": "odd", "content": WHOLE},
    {"name": "odd", "path": "kernel.py", "content": "X = 2\n"},
    {"name": "odd", "old_string": "First", "content": "Second"},
]
EDIT_IDS = ["the_document", "another_file", "a_replacement"]
#: Each directory the save cannot list, the top one and one below it.
CLOSED = ["references", "references/deep"]


def _refusal(closed: str, why: str = "Permission denied") -> str:
    """What a save is refused with: the Skill, the part, and the system's reason."""

    return (
        f"cannot read the Skill directory 'odd': 'odd/{closed}' cannot be listed: {why}"
    )


@pytest.fixture
def skill(tmp_path):
    """The Skill ``odd``, written as files, and a way to ask Settings."""

    (tmp_path / "skills").mkdir()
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

    try:
        yield config, call, root
    finally:
        # Opened wherever a save may have left it, so tmp_path can be removed.
        for entry in root.parent.iterdir():
            for directory in (entry, *(entry / name for name in CLOSED)):
                if directory.is_dir() and not directory.is_symlink():
                    os.chmod(directory, 0o755)


def _tree(root: Path) -> dict[str, object]:
    """Every entry under ``root``: a file's bytes, a directory's mode."""

    found: dict[str, object] = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs:
            path = Path(directory, name)
            found[path.relative_to(root).as_posix()] = oct(os.lstat(path).st_mode)
        for name in files:
            path = Path(directory, name)
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


@pytest.fixture
def closed(skill, request):
    """``skill`` with the directory ``request.param`` made mode 0."""

    config, call, root = skill
    directory = root / request.param
    before = (os.lstat(root), _tree(root))
    os.chmod(directory, 0)
    try:
        yield config, call, root, request.param, before
    finally:
        if os.path.lexists(directory):
            os.chmod(directory, 0o755)


def _left_as_it_was(root: Path, closed: str, before) -> None:
    """The same directory, every file in it as it was, nothing beside it."""

    stat_before, tree_before = before
    now = os.lstat(root)
    assert (now.st_ino, now.st_mode) == (stat_before.st_ino, stat_before.st_mode)
    # No staged copy, no directory moved aside.
    assert sorted(entry.name for entry in root.parent.iterdir()) == ["odd"]
    # Opened with the mode it was made with, which is the umask's to choose:
    # 0o755 on one machine and 0o775 on the next.
    os.chmod(root / closed, stat.S_IMODE(int(tree_before[closed], 8)))
    try:
        assert _tree(root) == tree_before
    finally:
        os.chmod(root / closed, 0)


@_NOT_ROOT
@pytest.mark.parametrize("closed", CLOSED, indirect=True)
@pytest.mark.parametrize(("method", "path", "body"), SAVES, ids=SAVE_IDS)
def test_a_save_from_settings_is_refused_and_changes_nothing(
    closed, method, path, body
):
    _config, call, root, where, before = closed

    status, answer = call(method, path, body)

    assert (status, answer.get("code")) == (500, "skill_write_failed"), answer
    assert answer["error"] == _refusal(where), answer
    _left_as_it_was(root, where, before)


@_NOT_ROOT
@pytest.mark.parametrize("closed", CLOSED, indirect=True)
@pytest.mark.parametrize("spec", EDITS, ids=EDIT_IDS)
def test_an_edit_from_a_cell_is_refused_and_changes_nothing(closed, spec):
    config, _call, root, where, before = closed

    with pytest.raises(OSError) as refused:
        _within(lambda: SkillService(config).edit(spec))

    assert str(refused.value) == _refusal(where)
    _left_as_it_was(root, where, before)


@_NOT_ROOT
@pytest.mark.parametrize("closed", ["references"], indirect=True)
def test_the_host_call_from_a_cell_answers_the_refusal(closed, monkeypatch):
    """``host.skills.edit`` reaches the dispatcher as ``skills_edit``.

    Approved here as an unattended run that allows it, so the call reaches
    the Skill service; what it answers is the refusal of the edit itself.
    """

    config, _call, root, where, before = closed
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "allow")
    store = get_store(config.db_path)
    dispatcher = build_dispatcher(config, frame_id=store.new_frame(kind="turn"))

    with pytest.raises(OSError) as refused:
        _within(lambda: dispatcher("skills_edit", [EDITS[1]]))

    assert str(refused.value) == _refusal(where)
    _left_as_it_was(root, where, before)


@_NOT_ROOT
@pytest.mark.parametrize("closed", CLOSED, indirect=True)
def test_a_publish_from_a_cell_is_refused_and_changes_nothing(closed):
    config, _call, root, where, before = closed

    with pytest.raises(OSError) as refused:
        _within(lambda: SkillService(config).publish("odd"))

    assert str(refused.value) == _refusal(where)
    _left_as_it_was(root, where, before)


@_NOT_ROOT
@pytest.mark.parametrize("closed", ["references"], indirect=True)
def test_opened_again_a_save_keeps_every_file(closed):
    _config, call, root, where, _before = closed
    assert call("PUT", "/skills/odd", NEW)[0] == 500

    os.chmod(root / where, 0o755)

    status, answer = call("PUT", "/skills/odd", NEW)
    assert (status, answer.get("ok")) == (200, True), answer
    assert "New body." in (root / "SKILL.md").read_text(encoding="utf-8")
    for relative in ("kernel.py", "references/notes.md", "references/deep/table.tsv"):
        assert (root / relative).read_text(encoding="utf-8") == FILES[relative]
    assert sorted(entry.name for entry in root.parent.iterdir()) == ["odd"]


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError(errno.EACCES, "Permission denied"),
        OSError(errno.EIO, "Input/output error"),
    ],
    ids=["refused", "any_other_error"],
)
def test_a_listing_the_system_fails_is_refused_as_root_too(skill, monkeypatch, failure):
    """Simulated: a process running as root may list a mode-0 directory.

    The listing call itself is made to fail for ``references``, as it fails
    for anyone else; this runs wherever the suite runs.
    """

    _config, call, root = skill
    before = _tree(root)
    refused = os.path.realpath(root / "references")
    real_scandir = os.scandir

    def scandir(path="."):
        if isinstance(path, (str, os.PathLike)) and os.path.realpath(path) == refused:
            raise type(failure)(failure.errno, failure.strerror, os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    status, answer = call("PUT", "/skills/odd", NEW)
    monkeypatch.undo()

    assert (status, answer.get("code")) == (500, "skill_write_failed"), answer
    assert answer["error"] == _refusal("references", failure.strerror), answer
    assert sorted(entry.name for entry in root.parent.iterdir()) == ["odd"]
    assert _tree(root) == before
