"""R1-LIT-13: a paper reinstated after its retraction is not called retracted.

Crossref's ``updated-by`` lists every update of a work, Retraction Watch's
included, and Retraction Watch records a reversed retraction as a
"Reinstatement". ``retraction_status`` knew no ``reinstatement`` update: it
kept the earlier retraction as the work's status and left the
reinstatement out of the "Retraction / correction" column, so a paper
reinstated in 2012 read "retracted (retraction 2010)" -- a scientist told to
drop a citable paper, with the record that says otherwise hidden.

The payloads are written by hand in Crossref's ``updated-by`` shape (the
recorded Wakefield record in ``tests/literature_recorded.py``); no
reinstated work was among the answers recorded on 2026-12-02.
"""

from __future__ import annotations

import pytest

from openai4s.host.literature import retraction_status, status_cell, verify_dois

pytestmark = pytest.mark.stubbed_backend

_DOI = "10.1000/r1lit.reinstated"


def _update(kind: str, doi: str, parts: list) -> dict:
    return {
        "DOI": doi,
        "type": kind,
        "label": kind.capitalize(),
        "source": "retraction-watch",
        "updated": {"date-parts": [parts]},
    }


def _work(*updates: dict, title: str = "A synthetic work") -> dict:
    return {
        "DOI": _DOI,
        "title": [title],
        "type": "journal-article",
        "issued": {"date-parts": [[2009, 5]]},
        "updated-by": list(updates),
    }


def test_a_reinstatement_after_the_retraction_is_the_status():
    work = _work(
        _update("retraction", "10.1000/notice.r", [2010, 2, 6]),
        _update("reinstatement", "10.1000/notice.i", [2012, 7, 1]),
    )
    status, updates = retraction_status(work)
    assert status == "reinstated"
    assert [u["type"] for u in updates] == ["retraction", "reinstatement"]

    def fetch(url, **options):
        return {"url": url, "json": {"message": {"items": [work]}}}

    result = verify_dois([_DOI], fetch=fetch)
    row = result["results"][0]
    assert row["retraction"] == "reinstated"
    assert result["retracted"] == 0
    assert status_cell(row) == "reinstated (retraction 2010; reinstatement 2012)"


def test_a_retraction_after_the_reinstatement_still_stands():
    work = _work(
        _update("retraction", "10.1000/notice.r1", [2010, 2, 6]),
        _update("reinstatement", "10.1000/notice.i", [2012, 7, 1]),
        _update("retraction", "10.1000/notice.r2", [2015, 1, 9]),
    )
    status, _ = retraction_status(work)
    assert status == "retracted"


def test_without_a_reinstatement_nothing_changes():
    status, _ = retraction_status(
        _work(_update("retraction", "10.1000/notice.r", [2010, 2, 6]))
    )
    assert status == "retracted"
    # A RETRACTED title alone still counts.
    status, _ = retraction_status(_work(title="RETRACTED: A synthetic work"))
    assert status == "retracted"
