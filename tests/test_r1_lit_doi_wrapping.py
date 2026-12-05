"""R1-LIT-6: a DOI copied with its wrapping is not called invented.

``verify_dois`` normalized a DOI by removing a doi.org prefix, decoding
percent-encoding and stripping a trailing ``.``, ``,`` or ``;``. A DOI
copied out of prose -- "(doi: 10.1038/nature14539)." -- kept its closing
bracket, and one copied out of HTML kept its entities (``&lt;`` in a SICI
DOI). Crossref holds neither spelling (checked on 2026-12-02: the filter
``doi:10.1038/nature14539)`` matches nothing), doi.org answers 404, and the
row said "NO -- doi.org has no such DOI: a typo or an invented DOI" for a
real paper: the check meant to catch fabricated references flagged a
genuine one.
"""

from __future__ import annotations

import json
import urllib.parse

import pytest

from openai4s.host.literature import normalize_doi, verify_dois
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

_REAL = "10.1038/nature14539"
_SICI = "10.1002/(SICI)1097-4636(199702)34:2<211::AID-JBM10>3.0.CO;2-L"


def _fetch(url: str, **options):
    """Crossref and doi.org as they answer: an exact DOI or nothing."""

    known = {_REAL.lower(), _SICI.lower()}
    if options.get("method") == "HEAD":
        doi = urllib.parse.unquote(url.removeprefix("https://doi.org/"))
        status = 302 if doi.lower() in known else 404
        return {"url": url, "status": status, "location": "", "exists": status < 400}
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    asked = [part.removeprefix("doi:") for part in query["filter"][0].split(",")]
    items = [
        {"DOI": doi.lower(), "title": ["A registered work"], "type": "journal-article"}
        for doi in asked
        if doi.lower() in known
    ]
    return {"url": url, "json": {"message": {"items": items}}}


@pytest.mark.parametrize(
    "given, expected",
    [
        ("10.1038/nature14539)", _REAL),
        ("10.1038/nature14539).", _REAL),
        ("10.1038/nature14539]", _REAL),
        ('10.1038/nature14539"', _REAL),
        ("10.1002/(SICI)1097-4636(199702)34:2&lt;211::AID-JBM10&gt;3.0.CO;2-L", _SICI),
        # A balanced bracket is part of the DOI and stays.
        ("10.1016/S0140-6736(97)11096-0", "10.1016/S0140-6736(97)11096-0"),
        (_SICI, _SICI),
    ],
)
def test_the_wrapping_is_removed_and_the_doi_kept(given, expected):
    assert normalize_doi(given) == expected


def test_science_search_looks_a_wrapped_doi_up_exactly():
    asked: list[str] = []

    def fetch(url, fmt, timeout, max_chars):
        asked.append(url)
        return json.dumps(
            {"message": {"DOI": _REAL, "title": ["Deep learning"], "type": "x"}}
        )

    service = ScienceConnectorService(fetch=fetch)
    result = service.search("crossref", "10.1038/nature14539).", limit=1)
    # The record itself, never a relevance search for the wrapped string.
    assert asked == [f"https://api.crossref.org/works/{_REAL}"]
    assert result["results"][0]["id"] == _REAL


def test_a_wrapped_real_doi_is_checked_as_the_real_doi():
    result = verify_dois(
        [
            "10.1038/nature14539).",
            "10.1002/(SICI)1097-4636(199702)34:2&lt;211::AID-JBM10&gt;3.0.CO;2-L",
        ],
        fetch=_fetch,
    )
    assert result["not_registered"] == 0
    assert [row["registered"] for row in result["results"]] == [True, True]
    assert [row["verified_by"] for row in result["results"]] == [
        "crossref",
        "crossref",
    ]
