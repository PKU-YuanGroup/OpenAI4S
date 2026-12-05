"""G-120: Settings -> Skills groups rows as Featured / Imported / Mine."""

from __future__ import annotations

from openai4s.config import Config
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.frontmatter_edit import rewrite_import
from openai4s.skills_loader.loader import _parse_frontmatter

PASTED = """---
name: lit-scan
description: Scan the literature
imported_from: github:someone/elsewhere@abc
license: MIT
---

Body.
"""


def _service(tmp_path):
    bundled = tmp_path / "bundled-skills"
    root = bundled / "shipped"
    root.mkdir(parents=True)
    # A bundled Skill cannot place itself in Imported by declaring a source.
    (root / "SKILL.md").write_text(
        "---\nname: shipped\ndescription: bundled\norigin: openai4s\n"
        "imported_from: paste\n---\n\nbody\n",
        "utf-8",
    )
    config = Config(data_dir=tmp_path / "data", skills_dir=bundled)
    return SkillCustomizationService(SkillLoader(cfg=config))


def _rows(service):
    return {row["name"]: row for row in service.catalog()}


def test_the_import_records_its_own_source_and_owns_that_field():
    text = rewrite_import(PASTED, name="lit-scan", description="Scan", body="Body.")
    meta, _ = _parse_frontmatter(text)
    assert meta["imported_from"] == "paste"
    assert meta["license"] == "MIT"  # the author's other lines survive
    assert text.count("imported_from:") == 1


def test_rows_are_grouped_by_where_they_came_from(tmp_path):
    service = _service(tmp_path)
    assert service.import_document(content=PASTED)["ok"] is True
    assert service.create_or_update("my-qc", "mine", "body")["ok"] is True

    rows = _rows(service)
    assert rows["shipped"]["group"] == "featured"
    assert rows["shipped"]["importedFrom"] is None
    assert rows["lit-scan"]["group"] == "imported"
    assert rows["lit-scan"]["importedFrom"] == "paste"
    assert rows["my-qc"]["group"] == "mine"
    assert rows["my-qc"]["importedFrom"] is None


def test_editing_an_imported_skill_keeps_it_imported(tmp_path):
    service = _service(tmp_path)
    service.import_document(content=PASTED)
    result = service.create_or_update(
        "lit-scan", "Scan, fixed", "New body", existing=True
    )
    assert result["ok"] is True
    assert _rows(service)["lit-scan"]["group"] == "imported"
