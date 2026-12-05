"""R7-LEAD-1: a Skill whose document cannot be read is not listed as ready.

R5-ROB-1 keeps a Skill whose ``SKILL.md`` cannot be read in the catalogue --
bytes that are no UTF-8 text, a directory where the file should be, a Skill
directory the daemon may not enter (R6-LEAD-5) -- with an empty recipe, and
``load_skill`` answers with the reason and no recipe.

The catalogue row said the opposite. ``readiness`` is worked out from what a
document declares, and a document that cannot be read declares nothing:
``state: "ready"``, ``ready: true``, no reason. Settings -> Skills drew the
Skill among the usable ones, with an empty description and its switch on;
why it would not load was shown only once the row was opened.
``host.skills.list()`` told a Cell the same.

Now such a row carries ``document_unreadable`` in ``readiness.blocked_on``
and is not ready, in the loader's catalogue (what ``host.skills.list()``
returns) and in ``GET /skills/catalog``. Settings -> Skills puts it with the
Skills this machine cannot run and says why.

Offline: nothing here is loaded into a kernel or dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader.capabilities import (
    compose_readiness,
    declared_capability,
    unknown_capability,
)

FINE = "---\nname: fine\ndescription: a readable one\n---\nFine body.\n"
ODD = "---\nname: odd\ndescription: behind a closed door\n---\nOdd body.\n"
BLOCK = "document_unreadable"

_NOT_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)


@pytest.fixture(
    params=[
        "not-utf8",
        "a-directory",
        pytest.param("closed-directory", marks=_NOT_ROOT),
    ]
)
def catalogue(tmp_path, request):
    """A readable Skill beside one whose document cannot be read."""

    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    config.ensure_dirs()
    user = tmp_path / "data" / "user-skills"
    (user / "fine").mkdir(parents=True)
    (user / "fine" / "SKILL.md").write_text(FINE, encoding="utf-8")
    odd = user / "odd"
    odd.mkdir()
    if request.param == "not-utf8":
        (odd / "SKILL.md").write_bytes(b"---\nname: odd\n---\n\xff\xfe\x00body\n")
    elif request.param == "a-directory":
        (odd / "SKILL.md").mkdir()
    else:
        (odd / "SKILL.md").write_text(ODD, encoding="utf-8")
        odd.chmod(0)
    try:
        yield SkillLoader(cfg=config)
    finally:
        odd.chmod(0o755)


def _row(rows: list[dict], name: str) -> dict:
    (row,) = [row for row in rows if row.get("name") == name]
    return row


def test_the_loader_says_the_skill_is_not_ready_and_why(catalogue):
    rows = catalogue.catalog(include_disabled=True)

    odd = _row(rows, "odd")
    assert odd["ready"] is False
    assert odd["readiness"]["ready"] is False
    assert odd["readiness"]["state"] == "needs_setup"
    assert odd["readiness"]["blocked_on"] == [BLOCK]
    # It is the Skill load_skill refuses, and for the reason it gives.
    assert catalogue.get("odd").sidecar_gate()["ok"] is False


def test_the_settings_catalogue_says_the_same(catalogue):
    rows = SkillCustomizationService(catalogue).catalog()

    odd = _row(rows, "odd")
    assert odd["ready"] is False
    assert odd["readiness"]["state"] == "needs_setup"
    assert odd["readiness"]["blocked_on"] == [BLOCK]


def test_a_skill_that_can_be_read_is_as_ready_as_it_was(catalogue):
    for rows in (
        catalogue.catalog(include_disabled=True),
        SkillCustomizationService(catalogue).catalog(),
    ):
        fine = _row(rows, "fine")
        assert fine["ready"] is True
        assert fine["readiness"]["state"] == "ready"
        assert fine["readiness"]["blocked_on"] == []


def test_readiness_names_the_document_beside_what_else_blocks():
    plain = compose_readiness([], unknown_capability())
    assert plain["ready"] is True and plain["blocked_on"] == []
    # Nothing to say is nothing said: the answer without a reason is the old one.
    assert compose_readiness([], unknown_capability(), document_error="") == plain

    unread = compose_readiness(
        [], unknown_capability(), document_error="cannot read SKILL.md: no"
    )
    assert unread == {
        **plain,
        "state": "needs_setup",
        "blocked_on": [BLOCK],
        "ready": False,
    }

    raw = declared_capability("raw_required", [], source="frontmatter")
    both = compose_readiness([], raw, document_error="cannot read SKILL.md: no")
    assert both["blocked_on"] == [BLOCK, "raw_network"]
    assert both["ready"] is False
