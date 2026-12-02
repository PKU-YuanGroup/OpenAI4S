"""G-122: a Skill shows a readable name; its id stays the key."""

from __future__ import annotations

import pytest

from openai4s.config import Config
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.display_names import declared_title, derived_name


@pytest.mark.parametrize(
    ("skill_id", "shown"),
    [
        ("admet_genetic", "ADMET genetic"),
        ("audit-dataset", "Audit dataset"),
        ("did-analysis", "DiD analysis"),
        ("is-research-design", "IS research design"),
        ("alphafold2", "AlphaFold2"),
        ("plan-ml-experiment", "Plan ML experiment"),
        ("scvi-tools", "scVI tools"),
        ("MyCustom-skill", "MyCustom skill"),
    ],
)
def test_a_name_is_made_from_the_id(skill_id, shown):
    assert derived_name(skill_id) == shown


def test_a_declared_title_is_one_reasonable_line():
    assert declared_title({"title": "  Literature   Review "}) == "Literature Review"
    assert declared_title({"display_name": "AlphaFold 2"}) == "AlphaFold 2"
    assert declared_title({"title": "x" * 200}) == ""
    assert declared_title({}) == ""


def _service(tmp_path):
    bundled = tmp_path / "bundled-skills"
    for directory, frontmatter in (
        ("titled", "name: titled\ntitle: Literature Review\n"),
        ("did-analysis", "name: did-analysis\n"),
    ):
        root = bundled / directory
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(
            f"---\n{frontmatter}description: a skill\norigin: openai4s\n---\n\nbody\n",
            "utf-8",
        )
    config = Config(data_dir=tmp_path / "data", skills_dir=bundled)
    return SkillCustomizationService(SkillLoader(cfg=config))


def test_the_catalog_carries_the_display_name_and_keeps_the_id(tmp_path):
    rows = {row["name"]: row for row in _service(tmp_path).catalog()}
    assert rows["titled"]["displayName"] == "Literature Review"
    assert rows["did-analysis"]["displayName"] == "DiD analysis"
    # The id is still the key every other field and route uses.
    assert set(rows) == {"titled", "did-analysis"}


def test_the_bundled_catalog_reads_as_names(tmp_path):
    loader = SkillLoader(cfg=Config(data_dir=tmp_path / "data"))
    rows = {
        row["name"]: row
        for row in SkillCustomizationService(loader).catalog()
        if not row.get("collection")
    }
    assert rows["admet_genetic"]["displayName"] == "ADMET genetic"
    assert rows["alphafold2"]["displayName"] == "AlphaFold2"
    # No curated row shows its raw id any more where the id has separators.
    assert not [
        name
        for name, row in rows.items()
        if row["displayName"] == name and ("_" in name or "-" in name)
    ]
