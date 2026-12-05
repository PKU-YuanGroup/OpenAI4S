"""H-71: the prompt says where papers come from.

A literature task found its candidates with thirteen general web searches
(blogs and reposts) and filled the DOIs in from memory: one 404, two wrong.
`science_search` has `pubmed` and `openalex` and was never called; the prompt
mentioned it only in passing, and the Web workflow's SEARCH step told the
model to call `host.web_search`. One line now says it: papers from
`science_search` first, web search only to fill gaps, DOIs from records. The
system prompt, the SEARCH step and a literature Skill's suggestion carry it.
"""

from __future__ import annotations

from openai4s.prompts import LITERATURE_SOURCES_LINE, skill_suggestion_note
from openai4s.skills_loader import SkillLoader


def test_the_system_prompt_and_the_search_step_carry_the_line():
    from openai4s.agent.loop import SYSTEM_PROMPT
    from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA

    assert "`science_search` first" in LITERATURE_SOURCES_LINE
    assert "`web_search` only fills gaps" in LITERATURE_SOURCES_LINE
    assert LITERATURE_SOURCES_LINE in SYSTEM_PROMPT
    assert LITERATURE_SOURCES_LINE in _GATEWAY_PROMPT_EXTRA
    # The SEARCH step names the line before it tells the model to search.
    step = _GATEWAY_PROMPT_EXTRA.split("1. SEARCH", 1)[1].split("\n2. ", 1)[0]
    assert LITERATURE_SOURCES_LINE in step


def test_a_literature_suggestion_carries_the_line_and_others_do_not():
    loader = SkillLoader()  # the bundled corpus

    literature = skill_suggestion_note(
        loader,
        "Write a literature review on CRISPR base editing off-target detection "
        "methods and verify the DOIs",
    )
    assert "literature-review (" in literature
    assert LITERATURE_SOURCES_LINE in literature
    assert literature.endswith("]") and "\n" not in literature

    figure = skill_suggestion_note(
        loader,
        "Make a publication-quality figure of the dose-response curves in "
        "Nature style",
    )
    assert figure  # a suggestion, but not a literature one
    assert LITERATURE_SOURCES_LINE not in figure
