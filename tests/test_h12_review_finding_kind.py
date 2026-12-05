"""H-12: a review finding says whether the answer is wrong or unverified.

"No execution evidence visible" was reported as HIGH and handed back as a
follow-up that spent 10 minutes and 19 steps to change one word. Each finding
now carries ``kind``: ``wrong`` (the evidence shows the answer is wrong) or
``unverified`` (the reviewer could not check it). Only ``wrong`` is handed back;
an ``unverified`` finding is never HIGH and shows "could not verify" on the card.
"""

from __future__ import annotations

from openai4s import review as review_mod
from openai4s.server import review_followup as followup_mod


def _normalized(*issues):
    return review_mod.normalize_review({"verdict": "issues", "issues": list(issues)})


def test_kind_is_kept_and_unverified_is_never_high():
    result = _normalized(
        {"kind": "wrong", "severity": "high", "title": "IC50", "detail": "3.2 vs 32"},
        {
            "kind": "unverified",
            "severity": "high",
            "title": "Timing",
            "detail": "The 6.04 s timing has no evidence",
        },
    )
    first, second = result["issues"]
    assert (first["kind"], first["severity"]) == ("wrong", "high")
    assert (second["kind"], second["severity"]) == ("unverified", "medium")


def test_a_finding_without_kind_is_read_from_its_own_words():
    assert review_mod.finding_kind({"detail": "No execution evidence is shown"}) == (
        "unverified"
    )
    assert review_mod.finding_kind({"detail": "Could not verify the plot"}) == (
        "unverified"
    )
    assert review_mod.finding_kind({"detail": "无法核实该数值"}) == "unverified"
    assert review_mod.finding_kind({"detail": "Reported 3.2 but the table has 32"}) == (
        "wrong"
    )
    assert review_mod.finding_kind({"kind": "WRONG", "detail": "no evidence"}) == (
        "wrong"
    )


def test_only_wrong_findings_are_handed_back():
    review = _normalized(
        {"kind": "wrong", "severity": "medium", "title": "n", "detail": "n=2 not 3"},
        {"kind": "unverified", "severity": "high", "title": "t", "detail": "no trace"},
        {"severity": "high", "title": "x", "detail": "cannot be verified from the log"},
    )
    found = followup_mod.qualifying_findings(review, "low")
    assert [f["id"] for f in found] == [1]


def test_the_prompt_asks_for_kind_and_keeps_missing_evidence_off_high():
    prompt = review_mod.REVIEWER_SYSTEM_PROMPT
    assert '"kind": "wrong" | "unverified"' in prompt
    assert 'an "unverified" finding is never high' in prompt
