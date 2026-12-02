"""H-15: after a review follow-up, one light re-check; review rounds are capped.

A follow-up turn was never reviewed: it could rewrite the answer's conclusion
and add files, and nothing looked at the change. Now the follow-up gets one
light re-check that asks only whether the findings it was given are closed
(the agent's reported outcome rides along), with fewer reader steps; and a user
turn causes at most ``MAX_REVIEW_ROUNDS`` review calls, so a re-check's own
findings are shown, not handed back for a third pass. The end-to-end order
(review, follow-up, re-check, no third turn) is in test_g103_review_followup.
"""

from __future__ import annotations

from openai4s import review as review_mod
from openai4s.server import gateway as gateway_mod
from openai4s.server import review_followup as followup_mod
from openai4s.server import reviews as reviews_mod
from tests.test_h07_reviewer_tools import ScriptedModel, _answer, _cfg, _session

_GIVEN = {
    "review_step_id": "review-1",
    "findings": [
        {
            "id": 1,
            "severity": "high",
            "title": "Reported IC50 does not match the table",
            "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
            "evidence": "ic50.csv:4",
        },
        {"id": 3, "severity": "medium", "title": "n is not stated", "detail": "n"},
    ],
    "language": "en",
    "round": 1,
}

_CORRECTED = {
    "output": {
        "summary": "Corrected",
        "review_outcomes": [
            {"finding": 1, "outcome": "fixed", "note": "report v2 says 32 uM"}
        ],
    }
}


def test_a_completed_follow_up_asks_for_one_recheck_of_what_it_was_given():
    recheck = followup_mod.recheck_request(_GIVEN, _CORRECTED, "completed")
    assert [f["id"] for f in recheck] == [1, 3]
    assert recheck[0]["outcome"] == "fixed"
    assert recheck[0]["note"] == "report v2 says 32 uM"
    assert recheck[0]["evidence"] == "ic50.csv:4"
    # A finding the agent did not answer goes to the re-check as unresolved.
    assert recheck[1]["outcome"] == "unresolved"
    # A follow-up that did not complete is not re-checked.
    assert followup_mod.recheck_request(_GIVEN, _CORRECTED, "failed") is None
    # Nor one whose user turn has spent its review rounds.
    spent = {**_GIVEN, "round": followup_mod.MAX_REVIEW_ROUNDS}
    assert followup_mod.recheck_request(spent, _CORRECTED, "completed") is None


def test_a_recheck_round_hands_nothing_back(tmp_path):
    _hub, runner, fid, _st = _session(tmp_path)
    review = {
        "verdict": "issues",
        "issues": [dict(f) for f in _GIVEN["findings"]],
        "step_id": "review-2",
    }
    first = runner.review_followups.plan(
        runner.store, fid, review, "Fit the IC50 curves", is_followup_turn=False
    )
    assert first is not None and first["round"] == 1
    last = runner.review_followups.plan(
        runner.store,
        fid,
        review,
        "Fit the IC50 curves",
        is_followup_turn=False,
        review_round=followup_mod.MAX_REVIEW_ROUNDS,
    )
    assert last is None
    assert followup_mod.MAX_REVIEW_ROUNDS == 2


def _evidence() -> dict:
    return {
        "user_request": "Fit the IC50 curves",
        "final_answer": "Corrected: IC50 is 32 uM; saved report v2.",
        "execution": [],
        "recheck": followup_mod.recheck_request(_GIVEN, _CORRECTED, "completed"),
    }


def test_the_recheck_asks_only_about_the_handed_back_findings():
    still_open = (
        '{"verdict":"issues","summary":"1 open","issues":['
        '{"finding":3,"kind":"wrong","severity":"medium","title":"n is not stated",'
        '"detail":"still no n","evidence":"report v2 has no n"},'
        '{"finding":7,"kind":"wrong","severity":"high","title":"a new problem",'
        '"detail":"not asked","evidence":"x"},'
        '{"kind":"unverified","severity":"low","title":"unnumbered",'
        '"detail":"kept","evidence":"y"}]}'
    )
    model = ScriptedModel([_answer(still_open)])
    result = review_mod.review_evidence(_evidence(), _cfg(), chat_call=model)

    [(messages, kwargs)] = model.requests
    assert callable(kwargs["on_delta"])  # streamed like every review call
    assert messages[0]["content"] == review_mod.RECHECK_SYSTEM_PROMPT
    user = messages[1]["content"]
    assert user.startswith("Re-check these findings after the agent's correction:")
    assert '"recheck_findings"' in user
    assert '"reported_outcome": "fixed"' in user
    assert "report v2 says 32 uM" in user

    assert result["recheck_of"] == [1, 3]
    # A finding it was not given is dropped; an unnumbered one is kept.
    assert [i.get("finding") for i in result["issues"]] == [3, None]
    assert result["verdict"] == "issues"


def test_a_recheck_that_finds_every_finding_closed_passes():
    model = ScriptedModel(
        [
            _answer(
                '{"verdict":"issues","summary":"x","issues":[{"finding":9,'
                '"title":"other","detail":"not one of them","evidence":"z"}]}'
            )
        ]
    )
    result = review_mod.review_evidence(_evidence(), _cfg(), chat_call=model)
    assert result["verdict"] == "pass"
    assert result["issues"] == []
    assert result["summary"] == "Re-check: 2 findings closed"


def test_an_ordinary_review_is_unchanged():
    model = ScriptedModel([_answer()])
    evidence = _evidence()
    del evidence["recheck"]
    result = review_mod.review_evidence(evidence, _cfg(), chat_call=model)
    assert model.requests[0][0][0]["content"] == review_mod.REVIEWER_SYSTEM_PROMPT
    assert "recheck_findings" not in model.requests[0][0][1]["content"]
    assert "recheck_of" not in result


def test_the_session_recheck_is_light_and_labelled(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI4S_REVIEW_MAX_STEPS", "8")
    hub, runner, fid, st = _session(tmp_path)
    model = ScriptedModel([_answer()])
    seen: list[dict] = []

    def review(evidence, cfg):
        seen.append(evidence)
        return review_mod.review_evidence(evidence, cfg, chat_call=model)

    monkeypatch.setattr(gateway_mod, "review_evidence", review)
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Fit the IC50 curves",
        assistant_text="Corrected: IC50 is 32 uM.",
        artifact_versions_before={},
        cell_count_before=1,
        recheck=followup_mod.recheck_request(_GIVEN, _CORRECTED, "completed"),
    )
    assert result is not None and result["verdict"] == "pass"
    assert result["recheck_of"] == [1, 3]
    # Fewer reader steps than the full review's eight.
    assert seen[0]["reader"].max_steps == reviews_mod.RECHECK_MAX_STEPS == 3
    system = model.requests[0][0][0]["content"]
    assert system.startswith(review_mod.RECHECK_SYSTEM_PROMPT)
    assert "at most 3 tool steps" in system
    [step] = [
        s for s in runner.store.list_steps(fid) if s.get("step_id") == result["step_id"]
    ]
    assert step["input"]["mode"] == "recheck"
    # Without a re-check the same session gets the full review and budget.
    model.replies.append(_answer())
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Fit the IC50 curves",
        assistant_text="IC50 is 32 uM.",
        artifact_versions_before={},
        cell_count_before=1,
    )
    assert seen[1]["reader"].max_steps == 8
    assert "recheck" not in seen[1]
