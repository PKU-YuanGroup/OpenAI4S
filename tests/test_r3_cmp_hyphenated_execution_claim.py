"""R3-CMP-4: "Re-ran" is the execution claim "Reran" is.

A turn that executed no Cell and no tool cannot claim it ran something:
``finalize_response`` refuses a bullet starting with an execution verb
("Reran the stats"), so a review follow-up whose re-runs were all answered
from the record (H-9: nothing ran) cannot say it re-ran them. R2-1 then
accepted the hyphenated spelling as a past tense ("Re-ran" -- the bullet of
the very repair turn it came from), but the claim check compares the bullet's
first word with its verb list as written, and "re-ran" is not on it. So the
same false claim passed when hyphenated: before R2-1 the tense rule refused
it, after R2-1 nothing did.
"""

from __future__ import annotations

import json

import pytest

from openai4s.agent.actions import FinalizeAction, NativeToolCall
from openai4s.agent.finalize import (
    execute_finalize_action,
    reconcile_completion_claims,
)

_NOTHING_RAN = {"cells": 0, "tool_calls": 0}


def _finalize(bullet: str, evidence: dict):
    arguments = {"summary": "No number changed.", "completion_bullets": [bullet]}
    call = NativeToolCall(
        id="call-1",
        wire_id="wire-call-1",
        name="finalize_response",
        ordinal=0,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
        parse_error=None,
        provider_meta={"provider": "test"},
    )
    return execute_finalize_action(FinalizeAction(call), evidence=evidence)


@pytest.mark.parametrize(
    "bullet",
    ["Re-ran the stats", "Re‑ran the stats", "Re-built the index", "Re-wrote it"],
)
def test_a_hyphenated_execution_verb_is_refused_when_nothing_ran(bullet):
    error = reconcile_completion_claims({"completion_bullets": [bullet]}, _NOTHING_RAN)
    assert error is not None and "claim executed work" in error

    outcome = _finalize(bullet, _NOTHING_RAN)
    assert outcome.completion is None
    assert "not backed by this run's ledger" in outcome.history_messages[0]["content"]


def test_the_same_bullet_is_accepted_once_something_ran():
    outcome = _finalize("Re-ran the stats", {"cells": 1, "tool_calls": 0})

    assert outcome.completion is not None


def test_a_hyphenated_word_that_is_no_execution_verb_is_not_flagged():
    assert (
        reconcile_completion_claims(
            {"completion_bullets": ["Cross-checked the table"]}, _NOTHING_RAN
        )
        is None
    )
