"""G-124: a bundled meta-skill walks the agent through authoring for the user."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from openai4s.config import Config
from openai4s.sdk.host import _Skills
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.capabilities import validate_network_frontmatter_strict
from openai4s.skills_loader.loader import _parse_frontmatter

_SKILL = Path(__file__).resolve().parents[1] / "skills" / "skill-authoring" / "SKILL.md"


def test_the_meta_skill_is_bundled_featured_and_offline(tmp_path):
    loader = SkillLoader(cfg=Config(data_dir=tmp_path))
    skill = loader.get("skill-authoring")
    assert skill is not None and skill.read_only
    assert skill.title == "Skill and specialist authoring"
    assert skill.network.mode == "none"
    assert "Load when the user asks to save something as a skill" in skill.description


def _python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, flags=re.S)


def test_every_host_call_it_teaches_exists():
    text = _SKILL.read_text("utf-8")
    called = set(re.findall(r"host\.skills\.([a-z_]+)\(", text))
    assert {"edit", "publish", "read", "status"} <= called
    assert all(callable(getattr(_Skills, name, None)) for name in called)
    # Each code block is valid Python.
    for block in _python_blocks(text):
        ast.parse(block)


def test_the_example_recipe_it_writes_is_a_valid_draft():
    """The SKILL.md the recipe shows is one the authoring path accepts."""
    block = _python_blocks(_SKILL.read_text("utf-8"))[0]
    tree = ast.parse(block)
    recipe = next(
        node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and getattr(node.targets[0], "id", "") == "recipe"
    )
    meta, body = _parse_frontmatter(recipe)
    assert meta["origin"] == "draft"
    assert meta["name"] == "plate-reader-qc"
    assert validate_network_frontmatter_strict(recipe).mode == "none"
    assert body.strip()


def test_it_says_a_specialist_is_added_by_the_user():
    text = _SKILL.read_text("utf-8")
    assert "Settings → Specialists" in text
    assert "no Host call that creates a specialist" in text
