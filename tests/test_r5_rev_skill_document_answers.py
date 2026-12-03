"""R5-REV-5, R5-REV-6: which requests answer an unreadable SKILL.md, and how.

R5-LEAD-1 said every reader of a ``SKILL.md`` reads it the way discovery does,
that ``GET`` and ``PUT|PATCH /skills/{name}`` answer 409
``skill_document_unreadable``, and that a document that cannot be read is
never replaced. Read against the code, three things were off:

* one reader was left. The review a rollback returns read the restored
  document the ordinary way: a document that turned into a FIFO in that
  window held ``POST /skills/{name}/rollback`` forever, and one that turned
  into bytes that are not UTF-8 raised out of it (R5-REV-5);
* the 409 is also the answer of ``POST /skills``, and of
  ``POST /skills/import`` given ``{name, description, body}``, when they name
  that Skill: each rewrites the document it read. And the document may be one
  the daemon is not permitted to open, not only a FIFO, a directory or bytes
  that are not UTF-8 (R5-REV-6);
* an import of a whole document (``content``) reads nothing from disk. It
  replaces a ``SKILL.md`` that is not UTF-8, and where the entry cannot be
  packaged it fails as a write that could not be made (R5-REV-6).

And ``GET /licensing`` reads only a ``SKILL.md`` that is a file, so of the odd
documents only the one that is not UTF-8 ever reached its reader (R5-REV-4).

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import licensing_routes
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.store import get_store
from tests.test_r5_lead_skill_document_readers import (
    GOOD_DOC,
    NOT_REGULAR,
    NOT_UTF8,
    NOT_UTF8_DOC,
    _needs_fifo,
    _release,
    _within,
)

#: A file its owner may not read: nothing to try where the owner is root, or
#: where a mode does not say who may read (Windows).
_needs_modes = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a file mode that refuses its owner",
)
#: Where a directory cannot be opened as a file the reason is the system's own.
CANNOT_READ = "cannot read SKILL.md: "
ODD = [
    pytest.param("fifo", NOT_REGULAR, marks=_needs_fifo),
    ("directory", CANNOT_READ),
    ("not_utf8", NOT_UTF8),
    pytest.param("no_permission", CANNOT_READ, marks=_needs_modes),
]
FIRST = "---\nname: odd\ndescription: the first one\n---\nFirst body.\n"


def _make_odd(document, kind: str) -> None:
    if document.is_dir():
        document.rmdir()
    elif document.exists():
        document.unlink()
    if kind == "fifo":
        os.mkfifo(document)
    elif kind == "directory":
        document.mkdir()
    elif kind == "not_utf8":
        document.write_bytes(NOT_UTF8_DOC)
    elif kind == "no_permission":
        document.write_text(FIRST, encoding="utf-8")
        document.chmod(0)
    else:  # pragma: no cover - parametrisation typo
        raise AssertionError(kind)


def _identity(document) -> tuple:
    """Which file this is: nothing written over it leaves all four as they were."""

    found = os.lstat(document)
    return (found.st_mode, found.st_ino, found.st_size, found.st_mtime_ns)


@pytest.fixture
def daemon(tmp_path, request):
    """A readable Skill beside ``odd``, whose SKILL.md is ``request.param``."""

    good = tmp_path / "skills" / "good"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text(GOOD_DOC, encoding="utf-8")
    root = tmp_path / "data" / "user-skills" / "odd"
    root.mkdir(parents=True)
    document = root / "SKILL.md"
    _make_odd(document, request.param)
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
        yield config, call, document
    finally:
        if document.is_fifo():
            _release(document)
        elif document.is_file():
            document.chmod(0o600)


# ------------------------------------------------- R5-REV-6: who answers 409 ----
REWRITES = [
    ("PUT", "/skills/odd", {"description": "new", "body": "New body."}),
    ("PATCH", "/skills/odd", {"description": "new", "body": "New body."}),
    ("POST", "/skills", {"name": "odd", "description": "new", "body": "New body."}),
    (
        "POST",
        "/skills/import",
        {"name": "odd", "description": "new", "body": "New body."},
    ),
]


@pytest.mark.parametrize(("daemon", "reason"), ODD, indirect=["daemon"])
def test_reading_it_answers_409_with_the_reason(daemon, reason):
    _config, call, _document = daemon

    status, answer = call("GET", "/skills/odd")

    assert (status, answer["code"]) == (409, "skill_document_unreadable")
    assert answer["error"].startswith(reason)


@pytest.mark.parametrize(("method", "path", "body"), REWRITES)
@pytest.mark.parametrize(("daemon", "reason"), ODD, indirect=["daemon"])
def test_every_request_that_rewrites_what_it_read_answers_409_and_writes_nothing(
    daemon, reason, method, path, body
):
    _config, call, document = daemon
    before = _identity(document)

    status, answer = call(method, path, body)

    assert (status, answer["code"]) == (409, "skill_document_unreadable")
    assert answer["error"].startswith(reason)
    assert _identity(document) == before
    assert sorted(entry.name for entry in document.parent.iterdir()) == ["SKILL.md"]


@pytest.mark.parametrize("daemon", ["not_utf8"], indirect=True)
def test_an_import_of_a_whole_document_replaces_one_that_is_not_utf8(daemon):
    _config, call, document = daemon

    status, answer = call("POST", "/skills/import", {"content": FIRST})

    # It brings every field of the document, so there is nothing of the old
    # one to keep, and nothing of it is read.
    assert (status, answer["ok"]) == (200, True)
    assert "First body." in document.read_text(encoding="utf-8")
    assert call("GET", "/skills/odd")[0] == 200


@pytest.mark.parametrize(
    "daemon",
    [
        pytest.param("fifo", marks=_needs_fifo),
        "directory",
        pytest.param("no_permission", marks=_needs_modes),
    ],
    indirect=True,
)
def test_an_import_of_a_whole_document_over_what_cannot_be_packaged_fails_the_write(
    daemon,
):
    _config, call, document = daemon
    before = _identity(document)

    status, answer = call("POST", "/skills/import", {"content": FIRST})

    # The Skill's other files are kept beside the new document, and its
    # directory cannot be read as a package: a write that could not be made.
    assert (status, answer["code"]) == (500, "skill_write_failed")
    assert _identity(document) == before


@pytest.mark.parametrize(("daemon", "reason"), ODD, indirect=["daemon"])
def test_it_is_still_deleted_through_the_route(daemon, reason):
    _config, call, document = daemon

    status, answer = call("DELETE", "/skills/odd")

    assert status == 200 and "error" not in answer, answer
    assert not document.parent.exists()


# --------------------------------- R5-REV-5: the review a rollback returns ----
def _two_versions(tmp_path):
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    service = SkillCustomizationService(SkillLoader(cfg=config))
    assert service.import_document(content=FIRST)["ok"] is True
    first_id = service.history("odd")["installation"]["active_version_id"]
    assert service.create_or_update("odd", "the second", "Second.", existing=True)["ok"]
    document = service.loader.user_skills_dir() / "odd" / "SKILL.md"
    assert "Second." in document.read_text(encoding="utf-8")
    return service, first_id, document


@pytest.mark.parametrize(
    "kind", [pytest.param("fifo", marks=_needs_fifo), "not_utf8", "directory"]
)
def test_a_rollback_answers_when_the_document_turns_odd_before_its_review(
    tmp_path, monkeypatch, kind
):
    service, first_id, document = _two_versions(tmp_path)
    restore = service.versions.rollback

    def restore_then_swap(*args, **kwargs):
        result = restore(*args, **kwargs)
        assert "First body." in document.read_text(encoding="utf-8")
        _make_odd(document, kind)
        return result

    monkeypatch.setattr(service.versions, "rollback", restore_then_swap)
    try:
        rolled = _within(lambda: service.rollback("odd", first_id))
    finally:
        if document.is_fifo():
            _release(document)

    # The version was activated; what cannot be read has no review to give.
    assert rolled["ok"] is True
    assert "review" not in rolled


def test_a_rollback_still_returns_the_review_of_what_it_restored(tmp_path):
    service, first_id, document = _two_versions(tmp_path)

    rolled = service.rollback("odd", first_id)

    restored = document.read_text(encoding="utf-8")
    assert "First body." in restored
    assert rolled["review"] == service._review_from_document(restored)


# ------------------------- R5-REV-4: what GET /licensing ever handed its reader ----
@pytest.mark.parametrize(
    ("daemon", "read"),
    [
        pytest.param("fifo", False, marks=_needs_fifo),
        ("directory", False),
        ("not_utf8", True),
    ],
    indirect=["daemon"],
)
def test_the_licence_page_reads_only_a_document_that_is_a_file(daemon, read):
    config, call, document = daemon

    roots = licensing_routes._skill_roots(config)

    assert (document.parent in roots) is read
    # Either way the page answers, and lists the readable restricted Skill.
    answer = _within(
        lambda: licensing_routes.payload(get_store(config.db_path), config)
    )
    assert [row["name"] for row in answer["restricted_skills"]] == ["good"]


# -------------------- R5-REV-5: the reader of a Skill's files, which is another ----
@pytest.mark.parametrize(
    "daemon", [pytest.param("fifo", marks=_needs_fifo), "not_utf8"], indirect=True
)
def test_the_reader_of_a_skills_files_raises_and_does_not_wait(daemon):
    config, _call, _document = daemon
    loader = SkillLoader(cfg=config)
    loader.discover()

    # `host.skills.read`: any file of the Skill, by path. The Host answers a
    # raised error as that call's error; what it must not do is wait.
    with pytest.raises((OSError, ValueError)):
        _within(lambda: loader.read("odd", "SKILL.md"))
    assert _within(lambda: loader.read("good", "SKILL.md")) == GOOD_DOC
