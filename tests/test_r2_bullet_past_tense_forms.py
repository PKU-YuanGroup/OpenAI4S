"""R2-1: a past-tense completion bullet is not refused for how it is written.

A real run's repair turn ended with the bullet "Re-ran the stats and
row-shape assertions; ..." and ``finalize_response`` refused it: "must start
with a past-tense verb". The model sent the completion again, reworded --
one whole model call for a hyphen. Of 76 plausible bullets, 17 were refused
the same way: hyphenated verbs, a verb followed by a comma, Markdown bold,
"QC'd", and irregular forms the list did not hold.
"""

from __future__ import annotations

import pytest

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.host.completion import CompletionService, validate_completion_bullets

PAST = [
    "Re-ran the stats and row-shape assertions; corrected Treated row now has exactly 4 cells",
    "Re-read the supplementary table",
    "Re-fit the mixed model without the outlier",
    "Refit the dose-response model with a Hill slope",
    "Double-checked the units",
    "Log-transformed the counts",
    "Merged, deduplicated and sorted the BAM",
    "Computed, then saved the score",
    "**Computed** the group means",
    '"Saved" groups.png',
    "QC'd the reads with fastp",
    "Underwent no filtering",
    "Shrank the fold changes with apeglm",
    "Sank low-count genes",
    "Went through the 8 papers",
    "Spoke to no external service",
    "Fed the sequences to BLAST",
]

NOT_PAST = [
    "Will re-run the analysis",
    "Re-run the analysis",
    "Re-running the analysis",
    "Cross-check the IDs",
    "Follow-up needed",
    "Upshot: the effect is real",
    "Compute, then save the score",
    "**Compute** the group means",
    "Plan: computed nothing yet",
]


@pytest.mark.parametrize("bullet", PAST)
def test_a_past_tense_bullet_passes_both_doors(bullet: str) -> None:
    assert validate_completion_bullets([bullet]) is None
    assert CompletionService().submit(
        {"output": {"rows": 3}, "completion_bullets": [bullet]}
    ) == {"status": "ok"}
    assert (
        validate_finalize_arguments({"summary": "x", "completion_bullets": [bullet]})
        is None
    )


@pytest.mark.parametrize("bullet", NOT_PAST)
def test_what_is_not_done_yet_is_still_refused(bullet: str) -> None:
    assert "past-tense verb" in (validate_completion_bullets([bullet]) or "")
    assert "past-tense verb" in (
        validate_finalize_arguments({"summary": "x", "completion_bullets": [bullet]})
        or ""
    )
