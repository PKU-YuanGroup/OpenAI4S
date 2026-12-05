"""R2-6: a DOI check says the retraction status was read, and what it found.

A real-model run (the literature task of the sixteen-task evaluation) checked
five DOIs with ``verify_dois``; none was retracted or corrected. The step
card listed each as "registered · 2019 · Science · Zuo" -- word for word the
line of a DOI whose status was never read -- and the Reviewer, which reads
the step card and not the tool's table, raised "the retraction check has no
evidence" against an answer that said, correctly, that all five were clean.

A clean row now says so and an unread one says that; the result carries one
sentence with the totals; and the step output leads with that sentence, so
the bounded copy the Reviewer is given keeps it whatever the rows' length.
"""

from __future__ import annotations

import json

import pytest

from openai4s import host_dispatch
from openai4s import review as review_mod
from openai4s.host.literature import CARD_ROWS, verify_dois
from openai4s.tools.registry import get_tool
from tests.test_h70_verify_dois import _MADE_UP, _WAKEFIELD, _Recorded

pytestmark = pytest.mark.stubbed_backend

_CLEAN = "10.1038/nature14539"
#: Registered at doi.org, not a record in the Crossref recording: its
#: retraction status cannot be read.
_UNREAD = "10.1101/2020.03.22.002386"


def _check(dois):
    result = get_tool("verify_dois").execute(_Recorded(), {"dois": dois})
    output, summary = host_dispatch._step_end("verify_dois", "search", result, True)
    return result, output, summary


def test_a_clean_row_says_no_retraction_or_correction_is_on_record():
    result, output, _summary = _check([_CLEAN])

    line = result["results"][0]["snippet"]
    assert line.startswith("registered · 2015 · Nature")
    assert line.endswith("· no retraction or correction on record")
    assert output["results"][0]["snippet"] == line


def test_a_row_whose_status_was_not_read_says_that_and_not_that_it_is_clean():
    result, _output, _summary = _check([_UNREAD])

    row = result["results"][0]
    assert row["registered"] is True and row["retraction"] == "unknown"
    assert row["snippet"].endswith("· retraction status not read")
    assert "no retraction" not in row["snippet"]


def test_a_retracted_row_is_worded_as_before():
    result, _output, _summary = _check([_WAKEFIELD])

    assert result["results"][0]["snippet"].endswith("· retracted")


def test_the_result_says_in_one_sentence_what_was_read_and_found():
    clean, _output, _summary = _check([_CLEAN])
    assert clean["note"] == (
        "1 DOI checked: 1 registered, 0 not registered. Retraction and "
        "correction status read for 1 of 1 registered: none retracted, "
        "withdrawn, corrected or under an expression of concern."
    )

    mixed, _output, _summary = _check(
        [_WAKEFIELD, _CLEAN, _MADE_UP, _UNREAD, "not a doi"]
    )
    assert mixed["note"] == (
        "5 DOIs checked: 3 registered, 1 not registered, 1 could not be "
        "checked. Retraction and correction status read for 2 of 3 registered "
        "(the rest are not Crossref records, or Crossref could not be read): "
        "1 retracted or withdrawn."
    )


def test_nothing_registered_claims_nothing_about_retractions():
    result, _output, _summary = _check([_MADE_UP])

    assert result["note"] == "1 DOI checked: 0 registered, 1 not registered."


def test_a_cell_calling_the_host_gets_the_same_sentence():
    def fetch(url, **options):
        return _Recorded().fetch_web(url, **options)

    assert verify_dois([_CLEAN], fetch=fetch)["note"].startswith("1 DOI checked: 1 ")


def test_a_reference_that_does_not_match_is_said_as_what_differs_and_counted():
    def fetch(url, **options):
        return _Recorded().fetch_web(url, **options)

    result = verify_dois(
        [{"doi": _CLEAN, "title": "Deep learning in neural networks: an overview"}],
        fetch=fetch,
    )

    line = result["results"][0]["snippet"]
    assert line.startswith("MISMATCH with the reference (title differs) · 2015")
    assert result["note"].endswith(" 1 does not match the reference given.")


def test_a_row_that_needs_a_look_is_on_the_card_wherever_it_was_in_the_list():
    # Twenty-three DOIs: the unregistered one is twelfth, the retracted last.
    dois = [_CLEAN] * 11 + [_MADE_UP] + [_CLEAN] * 10 + [_WAKEFIELD]
    result, output, summary = _check(dois)

    shown = [row["url"].lower() for row in output["results"]]
    assert shown[0] == "https://doi.org/" + _MADE_UP
    assert shown[1] == "https://doi.org/" + _WAKEFIELD.lower()
    assert len(shown) == CARD_ROWS == 20 and summary.startswith("23 results")
    # The result a Cell and the model read keeps the order asked.
    asked = [row["doi"].lower() for row in result["results"]]
    assert asked.index(_MADE_UP) == 11 and asked[-1] == _WAKEFIELD.lower()


def test_the_step_output_leads_with_the_sentence_so_a_bounded_copy_keeps_it():
    # Eight rows with long titles: more than the Reviewer's copy of one
    # step's output holds.
    dois = [_WAKEFIELD, _CLEAN] * 4
    result, output, summary = _check(dois)

    assert list(output)[0] == "note" and output["note"] == result["note"]
    assert len(output["results"]) == 8
    packet = json.loads(
        review_mod._bounded_packet(
            {
                "user_request": "check these references",
                "final_answer": "Four are retracted.",
                "changed_artifacts": [],
                "execution": [],
                "tool_evidence": [
                    {
                        "kind": "search",
                        "title": "Checking 8 DOIs",
                        "status": "completed",
                        "summary": summary,
                        "input": {"dois": dois},
                        "output": output,
                    }
                ],
            }
        )
    )
    (step,) = packet["tool_evidence"]
    assert "Retraction and correction status read for 8 of 8 registered" in (
        step["output"]
    )
    assert "4 retracted or withdrawn" in step["output"]


def test_another_search_step_with_a_note_leads_with_it_too():
    result = {
        "results": [{"title": "t", "url": "https://example.org", "snippet": "s"}],
        "note": "NCBI searched without: frobnicate",
        "source": "pubmed",
    }
    output, _summary = host_dispatch._step_end("science_search", "search", result, True)

    assert list(output)[0] == "note"
    assert output == {
        "note": "NCBI searched without: frobnicate",
        "source": "pubmed",
        "results": result["results"],
    }
