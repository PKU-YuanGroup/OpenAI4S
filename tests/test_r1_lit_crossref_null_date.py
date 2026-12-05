"""R1-LIT-8: a Crossref date with a null month or day does not fail the batch.

Crossref writes a date part it does not know as null
(``"date-parts": [[2021, null]]``). ``literature._date`` formatted every
part with ``int(part)``, so one such date -- a work's ``issued``/
``published`` or the date of a retraction in ``updated-by`` -- raised
TypeError and ``verify_dois`` answered "verify_dois: int() argument must
be ... not 'NoneType'" for the whole list of up to 100 DOIs, and
``science_search`` on Crossref failed the same way.
"""

from __future__ import annotations

import json

import pytest

from openai4s.host.literature import _date, status_cell, verify_dois
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

_DOI = "10.1000/r1lit.null.date"


def _work(**extra):
    return {
        "DOI": _DOI,
        "title": ["A synthetic work"],
        "type": "journal-article",
        "issued": {"date-parts": [[2021, None]]},
        "published": {"date-parts": [[2021, None]]},
        **extra,
    }


@pytest.mark.parametrize(
    "parts, expected",
    [
        ([[2021, None]], "2021"),
        ([[2021, 3, None]], "2021-03"),
        ([[2021, 3, 9]], "2021-03-09"),
        ([[None]], ""),
        ([[]], ""),
    ],
)
def test_a_date_stops_at_its_first_unknown_part(parts, expected):
    assert _date({"date-parts": parts}) == expected


def test_verify_dois_reads_a_work_whose_month_is_unknown():
    retraction = {
        "type": "retraction",
        "DOI": "10.1000/r1lit.notice",
        "source": "retraction-watch",
        "updated": {"date-parts": [[2022, None]]},
    }

    def fetch(url, **options):
        return {
            "url": url,
            "json": {"message": {"items": [_work(**{"updated-by": [retraction]})]}},
        }

    result = verify_dois([_DOI], fetch=fetch)
    assert "error" not in result
    row = result["results"][0]
    assert row["registered"] is True
    assert row["year"] == 2021
    assert row["retraction"] == "retracted"
    assert status_cell(row) == "retracted (retraction 2022)"


def test_science_search_reads_a_work_whose_month_is_unknown():
    retraction = {
        "type": "retraction",
        "DOI": "10.1000/x",
        "updated": {"date-parts": [[2022, None]]},
    }

    def fetch(url, fmt, timeout, max_chars):
        return json.dumps({"message": _work(**{"updated-by": [retraction]})})

    result = ScienceConnectorService(fetch=fetch).search("crossref", _DOI, limit=1)
    record = result["results"][0]
    assert record["attributes"]["year"] == 2021
    assert record["attributes"]["retraction"] == "retracted"
