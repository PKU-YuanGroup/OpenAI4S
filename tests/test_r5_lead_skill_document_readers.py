"""R5-LEAD-1: every reader of a SKILL.md refuses what discovery refuses.

R5-ROB-1 made discovery list a Skill whose ``SKILL.md`` cannot be read -- a
FIFO, a directory, bytes that are not UTF-8 -- with the reason in its gate,
where one such file used to hold every discovery forever. A listed Skill can
be asked for, and the readers behind those requests still opened the file the
ordinary way:

* ``licensing.skill_restriction`` -- the licence gate of every
  ``host.load_skill``, and the reader behind ``GET /licensing``;
* ``SkillService.load`` -- ``host.load_skill`` itself;
* ``SkillCustomizationService.get`` and the save that reads the document it
  is about to rewrite -- Settings -> Skills.

An ordinary ``open`` of a FIFO waits for a writer, so ``host.load_skill`` and
the Settings read and save waited forever; bytes that are not UTF-8 raised
out of all four; a directory made ``host.load_skill`` answer an empty recipe
with no word of why. ``GET /licensing`` hands its reader only a ``SKILL.md``
that is a file, so of these it met the bytes that are not UTF-8 and neither
the FIFO nor the directory (R5-REV-4; this note used to say a FIFO held it).

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os
import threading

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import gateway as gateway_mod
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader

GOOD_DOC = (
    "---\n"
    "name: good\n"
    "description: a working recipe\n"
    "commercial_use: restricted\n"
    "commercial_use_note: Weights are released for research only.\n"
    "---\n"
    "Use mean().\n"
)
#: Declares the same restriction, then one byte pair that is not UTF-8.
NOT_UTF8_DOC = (
    GOOD_DOC.replace("good", "odd")
    .encode("utf-8")
    .replace(b"Use mean", b"Use m\xff\xfean")
)
NOT_REGULAR = "cannot read SKILL.md: SKILL.md is not a regular file"
NOT_UTF8 = "cannot read SKILL.md: SKILL.md is not UTF-8 text (byte 0xff at offset "
#: Every reader below answers in well under a second; a hang fails the test.
WAIT_S = 10.0

_needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX FIFOs")
#: A directory is "not a regular file" where it can be opened and looked at.
#: Windows refuses the open itself, and the reason is then the system's own
#: ("Permission denied"): R5-REV-10.
DIRECTORY = NOT_REGULAR if os.name != "nt" else "cannot read SKILL.md: "
ODD = [
    pytest.param("fifo", NOT_REGULAR, marks=_needs_fifo),
    ("directory", DIRECTORY),
    ("not_utf8", NOT_UTF8),
]


def _within(fn, seconds: float = WAIT_S):
    """Run ``fn`` on a thread; a hang must fail the test, not stall it."""

    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as error:  # noqa: BLE001 - reported below
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"the reader did not answer in {seconds:g}s"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _release(fifo) -> None:
    """Hand a reader blocked in ``open`` an EOF, so a failure cannot wedge pytest."""

    for _ in range(8):
        try:
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            return


@pytest.fixture
def tree(tmp_path, request):
    """One readable Skill beside one whose SKILL.md is ``request.param``."""

    odd = request.param
    good = tmp_path / "skills" / "good"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text(GOOD_DOC, encoding="utf-8")
    root = tmp_path / "data" / "user-skills" / "odd"
    root.mkdir(parents=True)
    document = root / "SKILL.md"
    if odd == "fifo":
        os.mkfifo(document)
    elif odd == "directory":
        document.mkdir()
    elif odd == "not_utf8":
        document.write_bytes(NOT_UTF8_DOC)
    else:  # pragma: no cover - parametrisation typo
        raise AssertionError(odd)
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    try:
        yield config, good, root
    finally:
        if odd == "fifo":
            _release(document)


def _same_document(document, before) -> bool:
    """The odd file is the file it was: same kind, same bytes."""

    if document.is_file():
        return document.read_bytes() == before
    return before is None and (document.is_dir() or document.is_fifo())


def _snapshot(document):
    return document.read_bytes() if document.is_file() else None


@pytest.mark.parametrize(("tree", "reason"), ODD, indirect=["tree"])
def test_the_licence_reader_answers_and_still_lists_the_readable_skill(tree, reason):
    _config, good, root = tree

    # Unknown, not restricted: what cannot be read declares nothing.
    assert _within(lambda: licensing.skill_restriction(root)) is None
    # GET /licensing reads each Skill it is handed (those whose SKILL.md is a
    # file, R5-REV-4): the readable one is still listed.
    assert _within(lambda: licensing.restricted_skills([root, good])) == [
        {
            "name": "good",
            "digest": licensing.document_digest(GOOD_DOC),
            "note": "Weights are released for research only.",
            "license": "",
        }
    ]


@pytest.mark.parametrize(("tree", "reason"), ODD, indirect=["tree"])
def test_loading_it_says_why_and_the_readable_skill_still_loads(tree, reason):
    config, _good, _root = tree
    skills = SkillService(config)

    refused = _within(lambda: skills.load("odd"))
    # One key: the shape the kernel raises as RuntimeError (soft-fail contract).
    assert set(refused) == {"error"}
    assert refused["error"].startswith(f"cannot load skill 'odd': {reason}")

    loaded = _within(lambda: skills.load("good"))
    assert loaded["content"] == GOOD_DOC
    assert "research only" in loaded["license_notice"]


@pytest.mark.parametrize(("tree", "reason"), ODD, indirect=["tree"])
def test_settings_reads_it_as_unreadable_with_the_reason(tree, reason):
    config, _good, _root = tree
    service = SkillCustomizationService(SkillLoader(cfg=config))

    refused = _within(lambda: service.get("odd"))
    assert refused["code"] == "skill_document_unreadable"
    assert refused["error"].startswith(reason)
    assert set(refused) == {"error", "code"}
    # The status the route answers with is read from that code.
    assert gateway_mod._skill_result_status(refused) == 409

    read = _within(lambda: service.get("good"))
    assert read["body"].strip() == "Use mean()." and "error" not in read


@pytest.mark.parametrize(("tree", "reason"), ODD, indirect=["tree"])
def test_a_save_over_it_is_refused_and_writes_nothing(tree, reason):
    config, _good, root = tree
    service = SkillCustomizationService(SkillLoader(cfg=config))
    document = root / "SKILL.md"
    before = _snapshot(document)

    refused = _within(
        lambda: service.create_or_update(
            "odd", "a new description", "A new body.", existing=True
        )
    )

    # Rewriting keeps the frontmatter the form does not own; what cannot be
    # read cannot be kept, so the save says so instead of dropping it.
    assert refused["code"] == "skill_document_unreadable"
    assert refused["error"].startswith(reason)
    assert _same_document(document, before)
    assert sorted(path.name for path in root.iterdir()) == ["SKILL.md"]


@pytest.mark.parametrize(("tree", "reason"), ODD, indirect=["tree"])
def test_it_can_still_be_deleted(tree, reason):
    config, _good, root = tree
    service = SkillCustomizationService(SkillLoader(cfg=config))

    removed = _within(lambda: service.delete("odd"))

    assert "error" not in removed, removed
    assert not root.exists()
    assert "odd" not in _within(SkillLoader(cfg=config).discover)


@_needs_fifo
def test_a_document_that_turns_odd_after_discovery_does_not_hold_the_load(
    tmp_path, monkeypatch
):
    """The window between discovery and the read: answered, with the reason.

    Until R5-REV-3 the loader's copy answered here; no gate had judged it.
    """

    root = tmp_path / "data" / "user-skills" / "late"
    root.mkdir(parents=True)
    document = root / "SKILL.md"
    document.write_text(
        "---\nname: late\ndescription: turns odd later\n---\nBody of late.\n",
        encoding="utf-8",
    )
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    skills = SkillService(config)
    skills.loader.discover()
    assert skills.loader.get("late").document_error == ""

    # Discovery has run and will not run again; then the file is swapped.
    monkeypatch.setattr(skills.loader, "discover", lambda: None)
    document.unlink()
    os.mkfifo(document)
    try:
        loaded = _within(lambda: skills.load("late"))
    finally:
        _release(document)

    assert "content" not in loaded, loaded
    assert loaded["error"] == f"cannot load skill 'late': {NOT_REGULAR}"
