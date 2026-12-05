"""H-66: a request that names a skill must load it or say why not.

A literature task loaded no skill at all: the G-123 suggestion was an aside at
the end of the model's copy of the message, and the model went straight to web
searches. A skill whose hyphenated name the request spells out ("literature
review", "figure style") is now a strong match, and the line asks the model to
load it before any other action or to say in one sentence why it does not
fit. A weaker match stays an aside, and a skill already loaded in the session
is not suggested again. Measured on the bundled corpus.
"""

from __future__ import annotations

from openai4s.prompts import SKILL_SUGGESTION_PREFIX, skill_suggestion
from openai4s.skills_loader import SkillLoader

_MUST = "before any other action, load it with `load_skill`, or say in one sentence"


def test_a_request_naming_the_literature_skill_must_answer_it():
    loader = SkillLoader()
    for request in (
        "Do a literature review of deep learning methods for protein structure "
        "prediction, with a table of the key papers and their DOIs",
        "做一个文献综述：单细胞 RNA-seq 批次校正方法比较，列出关键论文和 DOI",
    ):
        found = skill_suggestion(loader, request)
        assert found.required == ("literature-review",), request
        assert found.note.startswith(SKILL_SUGGESTION_PREFIX)
        assert "This request names `literature-review`: " + _MUST in found.note


def test_a_request_naming_the_figure_style_skill_must_answer_it():
    found = skill_suggestion(
        SkillLoader(),
        "Make a publication-quality figure of the dose-response curves in "
        "Nature style",
    )
    assert "figure-style" in found.required
    assert "`figure-style`" in found.note and "before any other action" in found.note


def test_a_weaker_match_stays_an_aside():
    found = skill_suggestion(
        SkillLoader(),
        "Find the seminal papers on transformer models and summarize them",
    )
    assert "literature-review" in found.names
    assert found.required == ()
    assert "before any other action" not in found.note


def test_a_skill_loaded_earlier_in_the_session_is_not_suggested_again():
    request = (
        "Do a literature review of deep learning methods for protein structure "
        "prediction"
    )
    found = skill_suggestion(SkillLoader(), request, loaded={"literature-review"})
    assert "literature-review" not in found.names
    assert "literature-review" not in found.note
    assert found.required == ()
