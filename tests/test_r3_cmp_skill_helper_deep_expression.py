"""R3-CMP-6: one deeply nested helper default does not stop a Skill loading.

R2-4 made every Skill load list its kernel.py helpers by unparsing their
arguments. ``ast.unparse`` recurses once per level of an expression, so a
sidecar that compiles -- and passes ``sidecar_gate`` -- but has a long
operator chain in a default or an annotation raised RecursionError out of
``SkillService.load``: the recipe was not returned at all, where before R2-4
it loaded. Such a helper is now listed by name, the others as written.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.host.skills import SkillService
from openai4s.skills_loader.loader import Skill

LONG_SUM = "+".join(["1"] * 500)
LONG_UNION = " | ".join(["int"] * 500)

SIDECARS = {
    "default": f"def total(x={LONG_SUM}):\n    return x\n",
    "return annotation": f"def total() -> {LONG_UNION}:\n    return 1\n",
    "class field": f"class total:\n    x: {LONG_UNION}\n",
    "__init__ default": (
        f"class total:\n    def __init__(self, x={LONG_SUM}):\n        self.x = x\n"
    ),
}

FOLLOWING = (
    "\n\ndef mean(values: list[float]) -> float:\n"
    '    """The arithmetic mean."""\n'
    "    return sum(values) / len(values)\n"
)


def _skill(tmp_path: Path, sidecar: str) -> Skill:
    root = tmp_path / "demo-skill"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: demo-skill\n---\nUse the helpers.\n")
    (root / "kernel.py").write_text(sidecar)
    return Skill(name="demo-skill", root=root, doc="Use the helpers.", has_kernel=True)


class _Loader:
    def __init__(self, skill):
        self._skill = skill

    def discover(self):
        return None

    def resolve(self, name, permits=None):
        return self._skill


def _service(skill) -> SkillService:
    service = SkillService.__new__(SkillService)
    service.loader = _Loader(skill)
    service._permits = lambda name: True
    service._licence_gate = lambda skill, text: None
    return service


@pytest.mark.parametrize("where", sorted(SIDECARS))
def test_the_skill_still_loads_and_the_other_helpers_are_listed(tmp_path, where):
    skill = _skill(tmp_path, SIDECARS[where] + FOLLOWING)
    # The sidecar is valid Python: the gate that reports a broken one passes.
    assert skill.sidecar_gate() == {"ok": True, "error": None}

    result = _service(skill).load("demo-skill")

    assert "Use the helpers." in result["content"]
    assert result["helpers"] == [
        "total(...)",
        "mean(values: list[float]) -> float -- The arithmetic mean.",
    ]


def test_a_sidecar_too_deep_to_read_lists_nothing_and_still_loads(tmp_path):
    # R3-CMP-8: 200,000 terms, which no supported interpreter compiles. Twenty
    # thousand are too deep for 3.11 to 3.13 only; 3.10 and 3.14 read them and
    # list `total(...)`, so the case failed on two of the four CI rows.
    sidecar = "def total(x=" + "+".join(["1"] * 200_000) + "):\n    return x\n"
    skill = _skill(tmp_path, sidecar)

    result = _service(skill).load("demo-skill")

    assert "Use the helpers." in result["content"]
    assert "helpers" not in result
