"""Property tests for the Skill freeze at the doors that hand a recipe over.

The Skills are real directories, the frame a real Store row, and the doors
are the Host's own: ``load_skill`` and ``host.skills.read`` as a Cell calls
them, inside the sandbox posture the worker measured.

| bug class | property | fixes |
|-----------|----------|-------|
| a blocked Skill's recipe came back from load_skill or a read, so the Cell that asked could run it | `test_a_skill_admission_refuses_is_handed_over_at_no_door` | 402998fa8, 73255df3b |
"""

from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.egress import reset_grants
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.skill_network_admission import reset_bindings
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
_MARKER = "MARKER-RECIPE-51f0"
#: Each door, as the spec a Cell sends (``None``: ``load_skill``).
_DOORS = {
    "load_skill": None,
    "read": {"name": "lit"},
    "read SKILL.md": {"name": "lit", "path": "SKILL.md"},
    "read a reference": {"name": "lit", "path": "references/notes.md"},
}


def _document(mode: str) -> str:
    listed = (
        "    domains:\n      - api.openalex.org\n"
        if mode == "host_only"
        else "    domains: []\n"
    )
    return (
        "---\nname: lit\ndescription: d\norigin: openai4s\n"
        f"capabilities:\n  network:\n    mode: {mode}\n{listed}"
        f"---\n# recipe {_MARKER}\n"
    )


@pytest.fixture(scope="module")
def configs(tmp_path_factory):
    """A data directory and a one-Skill directory for each network mode."""

    base = tmp_path_factory.mktemp("skill-freeze")
    made = {}
    for mode in ("host_only", "raw_required"):
        skill = base / mode / "skills" / "lit"
        (skill / "references").mkdir(parents=True)
        (skill / "SKILL.md").write_text(_document(mode), "utf-8")
        (skill / "references" / "notes.md").write_text(f"notes {_MARKER}\n", "utf-8")
        made[mode] = Config(
            data_dir=base / mode / "data", skills_dir=base / mode / "skills"
        )
    yield made
    for cfg in made.values():
        get_store(cfg.db_path).close()


@given(
    door=st.sampled_from(sorted(_DOORS)),
    mode=st.sampled_from(["host_only", "raw_required"]),
    posture=st.sampled_from(sorted(_POSTURES)),
)
@example(door="load_skill", mode="raw_required", posture="enforced")
@example(door="load_skill", mode="host_only", posture="degraded")
@example(door="read", mode="raw_required", posture="enforced")
def test_a_skill_admission_refuses_is_handed_over_at_no_door(
    configs, door, mode, posture
):
    """A Skill this version blocks (``raw_required`` on any sandbox,
    ``host_only`` where the measured sandbox does not confine the kernel) is
    refused at every door that hands its files over -- ``load_skill`` and a
    read of any of its files -- and the refusal carries none of the recipe;
    a Skill admission allows comes back from every one of them.

    Generalises: 402998fa8, 73255df3b.
    """

    cfg = configs[mode]
    reset_bindings()
    reset_grants()
    frame = get_store(cfg.db_path).new_frame(kind="turn", project_id="science")
    dispatcher = build_dispatcher(cfg, frame_id=frame)
    spec = _DOORS[door]
    try:
        with dispatcher.bind_sandbox_status(_POSTURES[posture]):
            if spec is None:
                answer = dispatcher._m_load_skill("lit")
            else:
                answer = dispatcher._m_skills_read(dict(spec))
    finally:
        reset_bindings()
        reset_grants()
    blocked = mode == "raw_required" or posture == "degraded"
    refused = isinstance(answer, dict) and "error" in answer
    assert refused is blocked, answer
    assert (_MARKER in str(answer)) is not blocked, answer
