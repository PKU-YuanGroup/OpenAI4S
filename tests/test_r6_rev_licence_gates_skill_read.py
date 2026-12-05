"""R6-REV-2: a Skill refused for its licence is not read out one file at a time.

``host.load_skill`` refuses a Skill marked ``commercial_use: restricted``
under a commercial use intent until someone confirms a licence for it.
``host.skills.read`` handed the same Skill's ``SKILL.md`` back whole -- the
path defaults to it -- and so did the ``read_skill_file`` tool, which is the
same host method. Every other file in the Skill's directory came back too.
The licence gate stood on one of the two readers of a Skill; the network
admission was already on both.

Now a read is refused in the words the load is refused in, whatever the
path, until the licence is confirmed. Under a commercial intent a Skill
whose ``SKILL.md`` cannot be read has none of its files read out either:
what it declares cannot be known.

What this does not cover: a kernel's import of the Skill's ``kernel.py``
sidecar, which ``tests/test_skill_licence_kernel_import.py`` covers.

Offline: nothing here starts a kernel or dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.skill_network_admission import bindings_for, reset_bindings
from openai4s.store import get_store
from openai4s.tools import execute_tool_call
from tests.test_r5_lead_skill_document_readers import _needs_fifo, _release, _within

RECIPE = "Load the weights with MARKER-RECIPE-51c2 and predict."
RESTRICTED = (
    "---\n"
    "name: weights-nc\n"
    "description: research-only weights\n"
    "commercial_use: restricted\n"
    "commercial_use_note: Weights are released for research only.\n"
    "---\n" + RECIPE + "\n"
)
FILES = {
    "SKILL.md": RESTRICTED,
    "kernel.py": "def predict():\n    return 'MARKER-SIDECAR-7d10'\n",
    "references/terms.md": "# Terms\n\nMARKER-TERMS-0a44: research use only.\n",
}
#: The default path is the recipe itself.
PATHS = [None, "SKILL.md", "kernel.py", "references/terms.md"]
#: What a confirmation of this Skill names beside its name.
DIGEST = licensing.document_digest(RESTRICTED)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "data" / "user-skills" / "weights-nc"
    for relative, text in FILES.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    plain = tmp_path / "data" / "user-skills" / "plain-notes"
    plain.mkdir()
    (plain / "SKILL.md").write_text(
        "---\nname: plain-notes\ndescription: notes\n---\nMARKER-PLAIN-88e1\n",
        encoding="utf-8",
    )
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    return config, get_store(config.db_path), root


def _spec(path: str | None) -> dict:
    return (
        {"name": "weights-nc"} if path is None else {"name": "weights-nc", "path": path}
    )


@pytest.mark.parametrize("path", PATHS)
def test_a_skill_refused_for_its_licence_has_no_file_read_out(workspace, path):
    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")
    skills = SkillService(config)

    with pytest.raises(PermissionError) as refused:
        skills.read(_spec(path))

    # The words the load is refused in: one thing to tell the user.
    assert str(refused.value) == skills.load("weights-nc")["error"]
    assert "Settings -> Licensing" in str(refused.value)


@pytest.mark.parametrize("path", PATHS)
def test_a_confirmed_licence_reads_each_file(workspace, path):
    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")
    licensing.set_confirmed(store, "weights-nc", DIGEST, True)

    assert SkillService(config).read(_spec(path)) == FILES[path or "SKILL.md"]


@pytest.mark.parametrize("intent", ["", "non_commercial"])
@pytest.mark.parametrize("path", PATHS)
def test_without_a_commercial_intent_the_files_are_read_as_before(
    workspace, intent, path
):
    config, store, _root = workspace
    if intent:
        licensing.set_use_intent(store, intent)

    assert SkillService(config).read(_spec(path)) == FILES[path or "SKILL.md"]


def test_an_unrestricted_skill_is_read_under_a_commercial_intent(workspace):
    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")

    assert "MARKER-PLAIN-88e1" in SkillService(config).read({"name": "plain-notes"})


def test_withdrawing_the_confirmation_refuses_the_read_again(workspace):
    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")
    skills = SkillService(config)
    licensing.set_confirmed(store, "weights-nc", DIGEST, True)
    assert skills.read({"name": "weights-nc"}) == RESTRICTED

    licensing.set_confirmed(store, "weights-nc", DIGEST, False)

    with pytest.raises(PermissionError):
        skills.read({"name": "weights-nc"})


@pytest.mark.parametrize(
    "odd", ["directory", "not_utf8", pytest.param("fifo", marks=_needs_fifo)]
)
def test_a_document_that_cannot_be_read_keeps_the_other_files_in(workspace, odd):
    """Under a commercial intent, what the Skill declares is not known."""

    config, store, root = workspace
    document = root / "SKILL.md"
    document.unlink()
    if odd == "directory":
        document.mkdir()
    elif odd == "fifo":
        os.mkfifo(document)
    else:
        document.write_bytes(RESTRICTED.encode("utf-8") + b"\xff\xfe")
    skills = SkillService(config)
    sidecar = {"name": "weights-nc", "path": "kernel.py"}
    try:
        # No intent recorded: as before, the other files are read.
        assert "MARKER-SIDECAR-7d10" in _within(lambda: skills.read(sidecar))

        licensing.set_use_intent(store, "commercial")
        for path in ("kernel.py", "references/terms.md"):
            with pytest.raises(PermissionError) as refused:
                _within(lambda: skills.read({"name": "weights-nc", "path": path}))
            assert "cannot read SKILL.md" in str(refused.value)
            assert "licence" in str(refused.value)

        # A confirmation names a document; one that cannot be read cannot be
        # named, and the confirmation of the readable one does not cover it.
        licensing.set_confirmed(store, "weights-nc", DIGEST, True)
        with pytest.raises(PermissionError, match="cannot read SKILL.md"):
            _within(lambda: skills.read(sidecar))
    finally:
        if odd == "fifo":
            _release(document)


@pytest.mark.parametrize(
    "odd", ["directory", "not_utf8", pytest.param("fifo", marks=_needs_fifo)]
)
def test_a_document_that_cannot_be_read_refuses_nothing_under_a_non_commercial_intent(
    workspace, odd
):
    """Only a commercial intent turns an unreadable document into a refusal.

    The intent recorded as ``non_commercial`` is not "no intent" to the
    store, and the refusal for an unreadable document says "the use intent
    is commercial": under this one, every file is read as before.
    """

    config, store, root = workspace
    document = root / "SKILL.md"
    document.unlink()
    if odd == "directory":
        document.mkdir()
    elif odd == "fifo":
        os.mkfifo(document)
    else:
        document.write_bytes(RESTRICTED.encode("utf-8") + b"\xff\xfe")
    licensing.set_use_intent(store, "non_commercial")
    skills = SkillService(config)
    try:
        for path in ("kernel.py", "references/terms.md"):
            spec = {"name": "weights-nc", "path": path}
            assert _within(lambda: skills.read(spec)) == FILES[path]
    finally:
        if odd == "fifo":
            _release(document)


def test_the_tool_plane_is_refused_the_recipe_too(workspace):
    """``read_skill_file`` is the same host method, with no cell and no kernel."""

    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")
    dispatcher = build_dispatcher(config)
    catalog = dispatcher.tool_catalog()

    for arguments in (
        {"name": "weights-nc"},
        {"name": "weights-nc", "path": "kernel.py"},
        {"name": "weights-nc", "path": "references/terms.md"},
    ):
        text, ok = execute_tool_call(
            dispatcher, {"name": "read_skill_file", "arguments": arguments}, catalog
        )
        assert ok is False, arguments
        assert "Settings -> Licensing" in text
        assert "MARKER-" not in text

    licensing.set_confirmed(store, "weights-nc", DIGEST, True)
    text, ok = execute_tool_call(
        dispatcher,
        {"name": "read_skill_file", "arguments": {"name": "weights-nc"}},
        catalog,
    )
    assert ok is True and "MARKER-RECIPE-51c2" in text


def test_a_cell_is_refused_the_recipe_too(workspace):
    """``host.skills.read`` from a Cell reaches the dispatcher as ``skills_read``."""

    config, store, _root = workspace
    licensing.set_use_intent(store, "commercial")
    dispatcher = build_dispatcher(config)

    with pytest.raises(PermissionError, match="Settings -> Licensing"):
        dispatcher("skills_read", [{"name": "weights-nc"}])


def test_a_read_refused_for_its_licence_binds_nothing(tmp_path):
    """The refusal comes before the binding: no requirement, no recorded load."""

    reset_bindings()
    skills = tmp_path / "skills"
    (skills / "weights-nc").mkdir(parents=True)
    bundled = (
        "---\nname: weights-nc\ndescription: d\norigin: openai4s\n"
        "commercial_use: restricted\n"
        "capabilities:\n  network:\n    mode: host_only\n"
        "    domains:\n      - api.openalex.org\n"
        "---\n" + RECIPE + "\n"
    )
    (skills / "weights-nc" / "SKILL.md").write_text(bundled, "utf-8")
    config = Config(data_dir=tmp_path / "data", skills_dir=skills)
    store = get_store(config.db_path)
    licensing.set_use_intent(store, "commercial")
    frame = store.new_frame(kind="turn", project_id="science")
    dispatcher = build_dispatcher(config, frame_id=frame)
    enforced = {
        "enforced": True,
        "self_test_passed": True,
        "network_policy": "blocked",
        "backend": "seatbelt",
        "state": "enforced",
        "mode": "auto",
    }
    try:
        with dispatcher.bind_sandbox_status(enforced):
            with pytest.raises(PermissionError, match="Settings -> Licensing"):
                dispatcher._m_skills_read({"name": "weights-nc"})
            assert bindings_for(frame) == ()

            # Confirmed, the same read is answered and bound like any other.
            licensing.set_confirmed(
                store, "weights-nc", licensing.document_digest(bundled), True
            )
            assert RECIPE in dispatcher._m_skills_read({"name": "weights-nc"})
            assert [item.skill_id for item in bindings_for(frame)] == ["weights-nc"]
    finally:
        reset_bindings()
        dispatcher.store.close()
