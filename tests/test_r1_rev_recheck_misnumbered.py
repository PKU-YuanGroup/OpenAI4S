"""R1-REV-4: a re-check that names a finding by the wrong number does not close it.

H-15's re-check keeps only issues whose ``finding`` number is one it was
given, so a new problem the Reviewer raises is not handed back. The numbers
are the original review's positions, so they skip (here 1 and 3); a Reviewer
that called the second one "finding 2" while copying its title had its
"still open" dropped, and the card said "Re-check: 2 findings closed".
An unknown number whose title is exactly one given finding's title is now
that finding; a new problem is still dropped.
"""

from __future__ import annotations

from openai4s import review as review_mod
from tests.test_h07_reviewer_tools import ScriptedModel, _answer, _cfg
from tests.test_h15_review_recheck import _evidence


def _recheck(issues: str) -> dict:
    model = ScriptedModel(
        [_answer('{"verdict":"issues","summary":"open","issues":[' + issues + "]}")]
    )
    return review_mod.review_evidence(_evidence(), _cfg(), chat_call=model)


def test_a_still_open_finding_under_the_wrong_number_stays_open():
    result = _recheck(
        '{"finding":2,"kind":"wrong","severity":"medium","title":"N is not  stated",'
        '"detail":"report v2 still gives no n","evidence":"report v2 has no n"}'
    )
    assert result["recheck_of"] == [1, 3]
    assert result["verdict"] == "issues"
    assert [i["finding"] for i in result["issues"]] == [3]
    assert "closed" not in result["summary"]


def test_a_new_problem_under_an_unknown_number_is_still_dropped():
    result = _recheck(
        '{"finding":2,"kind":"wrong","severity":"high","title":"a new problem",'
        '"detail":"not asked","evidence":"x"}'
    )
    assert result["verdict"] == "pass"
    assert result["summary"] == "Re-check: 2 findings closed"
