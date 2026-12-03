"""R5-ROB-3: a planner reply with a fenced block too deep to decode still yields its plan.

``_try_json`` caught ``ValueError`` and ``TypeError``. ``json.loads`` raises
``RecursionError`` for an array nested past what it follows, so one such
fenced block raised out of ``extract_plan_json``: the gateway's caller catches
``Exception``, so the turn lost its plan (and logged a traceback) even when the
same reply listed the steps in prose or carried a valid plan block further on.

Depth: ``json.loads`` gives up at about 1,000 levels on 3.10/3.11, under
20,000 on 3.12/3.13 and under 1,000,000 on 3.14; 1,500,000 is past all five.
"""

from __future__ import annotations

from openai4s.server.plans import extract_plan_json, normalize_plan

DEPTH = 1_500_000
DEEP = "[" * DEPTH + "]" * DEPTH
PROSE = "Plan:\n1. Load the counts\n2. Fit the model\n"


def test_a_deep_fenced_block_is_not_a_plan_and_the_prose_still_is():
    reply = PROSE + "```json\n" + DEEP + "\n```\n"

    assert extract_plan_json(reply) is None
    plan = normalize_plan(None, PROSE, "fit a model")
    assert [step["title"] for step in plan["steps"]] == [
        "Load the counts",
        "Fit the model",
    ]


def test_a_valid_plan_block_after_a_deep_one_is_found():
    plan = '{"title": "Fit", "steps": [{"title": "Load"}, {"title": "Fit"}]}'
    reply = (
        "```json\n" + DEEP + "\n```\n"
        "```text\n" + DEEP + "\n```\n"
        "```json\n" + plan + "\n```\n"
    )

    value = extract_plan_json(reply)
    assert value == {"title": "Fit", "steps": [{"title": "Load"}, {"title": "Fit"}]}


def test_a_deep_bare_object_is_not_a_plan():
    reply = 'Here it is: {"steps": ' + DEEP + "}"

    assert extract_plan_json(reply) is None
