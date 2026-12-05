"""R2-4: loading a Skill says how its kernel.py helpers are called.

A real-model run loaded `figure-style`, was told only that helpers exist and
how to import them, and then guessed: `fs.focal_palette(2)` (TypeError), a
whole Cell on `inspect.signature`, and `palette[label]` on what is a list
(TypeError). The load now carries each public helper's signature, read from
the source and never by importing it, and the model-facing note lists them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.host.skills import SkillService
from openai4s.skills_loader.loader import Skill
from openai4s.tools.skills import LoadSkillTool, load_notes

SIDECAR = '''
"""A sidecar."""
from dataclasses import dataclass

__all__ = ["scale", "Fit", "Point", "fetch"]

LIMIT = 3


def scale(values, factor: float = 2.0, *, clip=None) -> list[float]:
    """Multiply every value by ``factor``.

    A second paragraph the listing leaves out.
    """
    return [v * factor for v in values]


def _private(x):
    """Not listed: a leading underscore."""
    return x


def hidden(x):
    """Not listed: outside ``__all__``."""
    return x


async def fetch(url, *args, **kwargs):
    return url


class Fit:
    """A fitted line."""

    def __init__(self, slope, intercept=0.0):
        self.slope = slope
        self.intercept = intercept


@dataclass
class Point:
    """A point."""

    x: float
    y: float = 0.0
'''


def _skill(tmp_path: Path, sidecar: str | None) -> Skill:
    root = tmp_path / "demo-skill"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: demo-skill\n---\nUse the helpers.\n")
    if sidecar is not None:
        (root / "kernel.py").write_text(sidecar)
    return Skill(
        name="demo-skill",
        root=root,
        doc="Use the helpers.",
        has_kernel=sidecar is not None,
    )


def test_public_helpers_are_listed_as_written(tmp_path):
    lines = _skill(tmp_path, SIDECAR).helper_signatures()

    assert lines == [
        "scale(values, factor: float=2.0, *, clip=None) -> list[float]"
        " -- Multiply every value by ``factor``.",
        "fetch(url, *args, **kwargs)",
        "Fit(slope, intercept=0.0) -- A fitted line.",
        "Point(x: float, y: float = 0.0) -- A point.",
    ]


def test_without_all_every_public_top_level_callable_is_listed(tmp_path):
    lines = _skill(
        tmp_path, SIDECAR.replace('__all__ = ["scale", "Fit", "Point", "fetch"]', "")
    ).helper_signatures()

    names = [line.split("(", 1)[0] for line in lines]
    assert names == ["scale", "hidden", "fetch", "Fit", "Point"]


@pytest.mark.parametrize("sidecar", [None, "def broken(:\n    pass\n"])
def test_no_sidecar_or_one_that_does_not_parse_lists_nothing(tmp_path, sidecar):
    assert _skill(tmp_path, sidecar).helper_signatures() == []


def test_a_sidecar_is_read_not_imported(tmp_path):
    marker = tmp_path / "ran"
    sidecar = (
        "import pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "def helper(a, b=1):\n    return a\n"
    )

    assert _skill(tmp_path, sidecar).helper_signatures() == ["helper(a, b=1)"]
    assert not marker.exists()


def test_a_long_signature_is_cut_and_says_so(tmp_path):
    arguments = ", ".join(f"argument_number_{i}=None" for i in range(40))
    sidecar = f"def wide({arguments}):\n    return 1\n"

    (line,) = _skill(tmp_path, sidecar).helper_signatures()

    assert line.startswith("wide(argument_number_0=None, ")
    assert len(line) <= 240 and line.endswith(" …")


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


def test_the_load_result_and_its_note_carry_the_signatures(tmp_path):
    result = _service(_skill(tmp_path, SIDECAR)).load("demo-skill")

    assert result["helpers"][0].startswith("scale(values, factor: float=2.0")
    (note,) = [line for line in load_notes(result) if line.startswith("[helpers]")]
    assert "scale(values, factor: float=2.0, *, clip=None) -> list[float]" in note
    assert "Fit(slope, intercept=0.0)" in note
    # What the model reads: the note first, the recipe after it.
    observation = LoadSkillTool().render_observation(result)
    assert observation.index("scale(values") < observation.index("Use the helpers.")


def test_a_skill_without_helpers_says_nothing_about_them(tmp_path):
    result = _service(_skill(tmp_path, None)).load("demo-skill")

    assert "helpers" not in result and "import" not in result
    assert load_notes(result) == []


def test_the_note_lists_a_bounded_number_and_says_how_many_more(tmp_path):
    sidecar = "".join(f"def helper_{i}(x):\n    return x\n\n" for i in range(55))
    result = _service(_skill(tmp_path, sidecar)).load("demo-skill")

    assert len(result["helpers"]) == 55
    (note,) = [line for line in load_notes(result) if line.startswith("[helpers]")]
    assert "helper_39(x)" in note and "helper_40(x)" not in note
    assert "15 more" in note and "read_skill_file" in note


def test_every_bundled_sidecar_lists_helpers_and_the_load_still_fits():
    from openai4s.skills_loader.loader import SkillLoader

    loader = SkillLoader()
    loader.discover()
    with_sidecar = [s for s in loader.skills().values() if s.has_kernel]
    assert len(with_sidecar) >= 20
    tool = LoadSkillTool()
    for skill in with_sidecar:
        lines = skill.helper_signatures()
        assert lines, skill.name
        result = _service(skill).load(skill.name)
        observation = tool.render_observation(result)
        # The whole recipe must still reach the model after the note.
        assert len(observation) <= tool.output_limit, skill.name


def test_figure_style_says_what_focal_palette_takes_and_returns():
    from openai4s.skills_loader.loader import SkillLoader

    loader = SkillLoader()
    loader.discover()
    skill = loader.skills()["figure-style"]
    (line,) = [
        line for line in skill.helper_signatures() if line.startswith("focal_palette(")
    ]

    assert line.startswith("focal_palette(labels, focal, focal_color, other='muted'")
    assert "list" in line and "label order" in line


def test_the_prompt_names_the_keys_a_load_really_returns():
    """A real-model run sliced the result as text (`skill[:3000]`, KeyError):
    the prompt named the call and not what it returns."""
    from openai4s.agent.loop import SYSTEM_PROMPT
    from openai4s.skills_loader.loader import SkillLoader

    (line,) = [
        line for line in SYSTEM_PROMPT.splitlines() if "host.load_skill(name)" in line
    ]
    assert "-> dict" in line
    loader = SkillLoader()
    loader.discover()
    result = _service(loader.skills()["figure-style"]).load("figure-style")
    for key in ("content", "import", "helpers"):
        assert f'["{key}"]' in line and key in result
