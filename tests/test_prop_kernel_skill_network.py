"""Property tests for a Skill's network requirement, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
Skills are real directories, the frame a real Store row, and the doors are
the Host's own: ``load_skill`` and ``host.skills.read`` as a Cell calls them.

| bug class | property | fixes |
|-----------|----------|-------|
| a Skill load or file read that hands nothing over still binds the Skill's network requirement to the frame | `test_a_skill_binds_its_network_requirement_only_when_it_is_handed_over` | 8833ffbb5, 07f862d07 |
"""

from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.egress import reset_grants
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.skill_network_admission import bindings_for, reset_bindings
from openai4s.store import get_store

#: A worker's measured posture: one that enforces the network policy, one
#: that does not.
_POSTURES = {
    "enforced": {
        "enforced": True,
        "self_test_passed": True,
        "network_policy": "blocked",
        "backend": "seatbelt",
        "state": "enforced",
        "mode": "auto",
    },
    "degraded": {
        "enforced": False,
        "self_test_passed": False,
        "network_policy": "raw_allowed",
        "backend": "none",
    },
}
_MARKER = "MARKER-RECIPE-3c9e"


def _document(name: str, mode: str) -> str:
    listed = (
        "    domains:\n      - api.openalex.org\n"
        if mode == "host_only"
        else "    domains: []\n"
    )
    return (
        f"---\nname: {name}\ndescription: d\norigin: openai4s\n"
        f"capabilities:\n  network:\n    mode: {mode}\n{listed}"
        f"---\n# recipe {_MARKER}\n"
    )


@pytest.fixture(scope="module")
def skills_dirs(tmp_path_factory):
    """A data directory and a Skills directory for each network mode."""

    base = tmp_path_factory.mktemp("skill-network")
    made = {}
    for mode in ("host_only", "raw_required"):
        skills = base / mode / "skills"
        for name in ("lit", "other"):
            (skills / name / "references").mkdir(parents=True)
            (skills / name / "SKILL.md").write_text(_document(name, mode), "utf-8")
            (skills / name / "references" / "notes.md").write_text(
                f"notes {_MARKER}\n", "utf-8"
            )
        made[mode] = Config(data_dir=base / mode / "data", skills_dir=skills)
    return made


def _handed_over(answer) -> bool:
    if isinstance(answer, str):
        return _MARKER in answer
    return isinstance(answer, dict) and "error" not in answer


@given(
    door=st.sampled_from(["load", "read"]),
    name=st.sampled_from(["lit", "no-such-skill"]),
    path=st.sampled_from(
        [
            None,
            "SKILL.md",
            "references/notes.md",
            "../other/SKILL.md",
            "references/missing.md",
            "references",
        ]
    ),
    allowed=st.sampled_from([None, ["other"], ["lit", "other"]]),
    mode=st.sampled_from(["host_only", "raw_required"]),
    posture=st.sampled_from(sorted(_POSTURES)),
)
@example(
    door="read",
    name="lit",
    path="references/missing.md",
    allowed=None,
    mode="host_only",
    posture="enforced",
)
@example(
    door="load",
    name="lit",
    path=None,
    allowed=None,
    mode="raw_required",
    posture="enforced",
)
@example(
    door="load",
    name="lit",
    path=None,
    allowed=None,
    mode="host_only",
    posture="degraded",
)
def test_a_skill_binds_its_network_requirement_only_when_it_is_handed_over(
    skills_dirs, door, name, path, allowed, mode, posture
):
    """A ``load_skill`` or a read of a Skill's file binds the Skill's network
    requirement to the frame -- in memory, and as a committed row a restart
    restores -- exactly when it hands the Skill's text over: a refusal by the
    allowlist or by admission, an unknown Skill, a path that leaves its
    directory or names nothing there, binds nothing.

    Generalises: 8833ffbb5, 07f862d07.
    """
    cfg = skills_dirs[mode]
    reset_bindings()
    reset_grants()
    store = get_store(cfg.db_path)
    frame = store.new_frame(kind="turn", project_id="science")
    dispatcher = build_dispatcher(cfg, frame_id=frame)
    if allowed is not None:
        dispatcher._skill_service.set_allowed_skills(allowed)
    spec = {"name": name} if path is None else {"name": name, "path": path}
    try:
        with dispatcher.bind_sandbox_status(_POSTURES[posture]):
            if door == "load":
                answer = dispatcher._m_load_skill(name)
            else:
                answer = dispatcher._m_skills_read(spec)
    except (KeyError, ValueError, OSError):
        answer = None
    handed_over = _handed_over(answer)
    expected = [name] if handed_over else []
    if (
        name == "lit"
        and allowed != ["other"]
        and mode == "host_only"
        and posture == "enforced"
        and path in (None, "SKILL.md", "references/notes.md")
    ):
        assert handed_over, f"a Skill with nothing in the way was refused: {answer}"

    assert [item.skill_id for item in bindings_for(frame)] == expected, answer
    # What was committed is what a restart restores.
    reset_bindings()
    build_dispatcher(cfg, frame_id=frame)
    assert [item.skill_id for item in bindings_for(frame)] == expected, answer
    reset_bindings()
    reset_grants()
