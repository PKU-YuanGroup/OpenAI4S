"""R6-LEAD-3: a read of a Skill file that is not answered binds nothing.

``skills_read`` bound the Skill's network manifest to the frame, and recorded
the load, before it asked whether the read would be answered at all. Then the
allowlist said "no such skill", or the path left the Skill's directory, or
the file was not there -- and the binding stayed, for a Skill nobody had been
given a line of. ``load_skill`` had this fixed already: a refused load leaves
no requirement behind. The read was the same mistake one synonym over.

Two things followed, both for a caller scoped away from the Skill:

* the frame carried the Skill's requirement from then on, across a restart;
* a Skill this version blocks outright answered with that refusal, which says
  the Skill exists. "Not yours" and "does not exist" are one answer everywhere
  else.

Now the file is read first, as ``load_skill`` reads the document first. What
the read raises is raised before anything is bound; admission still decides
whether the text that was read is handed over.

Offline: no kernel, no model, no network.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config
from openai4s.egress import reset_grants
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.skill_network_admission import (
    admit_cell,
    bindings_for,
    reset_bindings,
)
from openai4s.store import get_store

ENFORCED = {
    "enforced": True,
    "self_test_passed": True,
    "network_policy": "blocked",
    "backend": "seatbelt",
    "state": "enforced",
    "mode": "auto",
}
DEGRADED = {
    "enforced": False,
    "self_test_passed": False,
    "network_policy": "raw_allowed",
    "backend": "none",
}
MODES = ["host_only", "raw_required"]


@pytest.fixture(autouse=True)
def _clean_bindings_and_grants():
    reset_bindings()
    reset_grants()
    yield
    reset_bindings()
    reset_grants()


def _document(name: str, mode: str) -> str:
    domains = "      - api.openalex.org\n" if mode == "host_only" else ""
    listed = "    domains:\n" + domains if domains else "    domains: []\n"
    return (
        f"---\nname: {name}\ndescription: d\norigin: openai4s\n"
        f"capabilities:\n  network:\n    mode: {mode}\n{listed}"
        "---\n# recipe MARKER-RECIPE-3c9e\n"
    )


@pytest.fixture
def world(tmp_path):
    """Two Skills with a network manifest, one frame, and how to restart."""

    def build(mode: str):
        skills = tmp_path / "skills"
        for name in ("lit", "other"):
            (skills / name / "references").mkdir(parents=True)
            (skills / name / "SKILL.md").write_text(_document(name, mode), "utf-8")
            (skills / name / "references" / "notes.md").write_text(
                "MARKER-NOTES-71aa\n", "utf-8"
            )
        cfg = Config(data_dir=tmp_path / "data", skills_dir=skills)
        store = get_store(cfg.db_path)
        frame = store.new_frame(kind="turn", project_id="science")
        opened.append(build_dispatcher(cfg, frame_id=frame))
        return (
            opened[-1],
            frame,
            lambda: opened.append(build_dispatcher(cfg, frame_id=frame)),
        )

    opened: list = []
    yield build
    for dispatcher in opened:
        dispatcher.store.close()


def _nothing_bound(frame: str, restart) -> None:
    assert bindings_for(frame) == ()
    assert admit_cell(frame_id=frame, sandbox_status=DEGRADED).allowed
    # Nothing was committed either: a restart restores no requirement.
    reset_bindings()
    restart()
    assert bindings_for(frame) == ()


@pytest.mark.parametrize("mode", MODES)
def test_a_read_the_allowlist_refuses_binds_nothing(world, mode):
    dispatcher, frame, restart = world(mode)
    dispatcher._skill_service.set_allowed_skills(["other"])

    with dispatcher.bind_sandbox_status(ENFORCED):
        with pytest.raises(KeyError) as refused:
            dispatcher._m_skills_read({"name": "lit"})

    assert "no such skill" in str(refused.value)
    _nothing_bound(frame, restart)


@pytest.mark.parametrize("mode", MODES)
def test_not_yours_and_not_there_are_one_answer(world, mode):
    """A Skill this version blocks answered with a refusal that named it."""

    dispatcher, _frame, _restart = world(mode)
    dispatcher._skill_service.set_allowed_skills(["other"])

    answers = []
    for name in ("lit", "no-such-skill"):
        with dispatcher.bind_sandbox_status(DEGRADED):
            with pytest.raises(KeyError) as refused:
                dispatcher._m_skills_read({"name": name})
        answers.append(str(refused.value).replace(name, "<name>"))

    assert answers[0] == answers[1]


@pytest.mark.parametrize(
    ("path", "raised"),
    [
        ("../other/SKILL.md", ValueError),
        ("references/missing.md", OSError),
        ("references", OSError),
    ],
)
def test_a_read_that_fails_binds_nothing(world, path, raised):
    dispatcher, frame, restart = world("host_only")

    with dispatcher.bind_sandbox_status(ENFORCED):
        with pytest.raises(raised):
            dispatcher._m_skills_read({"name": "lit", "path": path})

    _nothing_bound(frame, restart)


@pytest.mark.parametrize("path", [None, "SKILL.md", "references/notes.md"])
def test_a_read_that_is_answered_binds_as_before(world, path):
    dispatcher, frame, restart = world("host_only")
    spec = {"name": "lit"} if path is None else {"name": "lit", "path": path}

    with dispatcher.bind_sandbox_status(ENFORCED):
        text = dispatcher._m_skills_read(spec)

    assert isinstance(text, str) and "MARKER-" in text
    assert [item.skill_id for item in bindings_for(frame)] == ["lit"]
    reset_bindings()
    restart()
    assert [item.skill_id for item in bindings_for(frame)] == ["lit"]


def test_admission_still_decides_whether_the_text_is_handed_over(world):
    """Read first is not answered first: a refused admission returns no text."""

    dispatcher, frame, restart = world("host_only")

    with dispatcher.bind_sandbox_status(DEGRADED):
        refused = dispatcher._m_skills_read({"name": "lit"})

    assert isinstance(refused, dict) and set(refused) == {"error"}, refused
    assert "MARKER-" not in str(refused)
    assert bindings_for(frame) == ()
    reset_bindings()
    restart()
    assert bindings_for(frame) == ()
