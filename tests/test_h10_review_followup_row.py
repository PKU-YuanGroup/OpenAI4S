"""H-10: the review follow-up row carries what the conversation shows.

The follow-up prompt (with `finalize_response`, `review_outcomes`, `fixed` /
`not_reproduced` / `unresolved`) was shown whole as a user bubble. The row is
stored as harness text (MEMA's origin marker) and its `review_followup` label
now lists the findings it handed back -- number, severity, title, detail --
so the conversation shows the label and the findings, never the prompt. The
rendering is checked in frontend/src/features/messages/reviewFollowup.h10.test.ts.
"""

from __future__ import annotations

import json

from openai4s.server import review_followup as followup_mod

_PROTOCOL = ("finalize_response", "review_outcomes", "not_reproduced", "unresolved")

_META = {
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
}


def test_the_label_lists_the_findings_and_no_protocol_word():
    label = followup_mod.message_label(_META)
    assert label["findings"] == 2
    assert label["items"] == [
        {
            "id": 1,
            "severity": "high",
            "title": "Reported IC50 does not match the table",
            "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
        },
        {"id": 3, "severity": "medium", "title": "n is not stated", "detail": "n"},
    ]
    shown = json.dumps(label)
    for word in _PROTOCOL:
        assert word not in shown
    # The prompt the agent reads still carries them.
    prompt = followup_mod.followup_text(_META)
    assert all(word in prompt for word in ("finalize_response", "review_outcomes"))


def test_a_stored_label_reads_back_the_same_and_bounded():
    label = followup_mod.message_label(_META)
    stored = followup_mod.stored_label(
        {"metadata": json.dumps({"review_followup": label})}
    )
    assert stored == label
    hostile = {
        "review_followup": {
            "review_step_id": "review-1",
            "findings": 2,
            "items": [
                {"id": True, "title": "bool id"},
                {"id": 0, "title": "zero"},
                "not a dict",
                {"id": 2, "severity": "urgent", "title": "x" * 500, "detail": "d"},
            ]
            + [{"id": n, "title": f"t{n}"} for n in range(3, 40)],
        }
    }
    items = followup_mod.stored_label({"metadata": hostile})["items"]
    assert items[0]["id"] == 2
    assert items[0]["severity"] == "medium"
    assert len(items[0]["title"]) == 200
    assert len(items) == 12


def test_a_row_stored_before_h10_has_no_items():
    old = {"metadata": {"review_followup": {"review_step_id": "r", "findings": 2}}}
    assert followup_mod.stored_label(old) == {
        "review_step_id": "r",
        "findings": 2,
        "items": [],
    }
