"""R1-LIT-10: ClinVar says which search terms it searched without.

ClinVar is searched through NCBI E-utilities like PubMed, and E-utilities
drop a term they do not recognise, leaving ``errorlist.phrasesnotfound`` as
the only trace (on 2026-12-02 a PubMed ``esearch`` for "CRISPR xqzvwplkt"
answered 73,291 CRISPR hits that way; R1-LIT-5). GEO and PubMed turn that
into the result's ``note`` through ``science_more.ncbi_term_notes``; ClinVar
did not, and cached the answer, so "BRCA1 c.68_69delAG xqzvwplkt" came back
as every BRCA1 variant with no word that a term had been dropped.
"""

from __future__ import annotations

import json

import pytest

from openai4s.host import stage10_science as stage10_mod
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

#: The esearch answer's shape for a dropped term (as recorded for PubMed).
_DROPPED = {
    "esearchresult": {
        "count": "2",
        "retmax": "2",
        "retstart": "0",
        "idlist": ["17661", "55407"],
        "translationset": [],
        "querytranslation": "BRCA1[All Fields]",
        "errorlist": {"phrasesnotfound": ["xqzvwplkt"], "fieldsnotfound": []},
        "warninglist": {
            "phrasesignored": [],
            "quotedphrasesnotfound": [],
            "outputmessages": ["No items found."],
        },
    }
}
_CLEAN = {
    "esearchresult": {
        "count": "2",
        "retmax": "2",
        "retstart": "0",
        "idlist": ["17661", "55407"],
        "querytranslation": "BRCA1[All Fields]",
    }
}
_SUMMARY = {
    "result": {
        "uids": ["17661", "55407"],
        "17661": {"accession": "VCV000017661", "title": "A synthetic BRCA1 variant"},
        "55407": {"accession": "VCV000055407", "title": "Another BRCA1 variant"},
    }
}


@pytest.fixture(autouse=True)
def _clear_stage10_cache():
    with stage10_mod._CACHE_LOCK:
        stage10_mod._CACHE.clear()
    yield
    with stage10_mod._CACHE_LOCK:
        stage10_mod._CACHE.clear()


class _Fetch:
    def __init__(self, search: dict) -> None:
        self.search = search
        self.calls = 0

    def __call__(self, url, fmt, timeout, max_chars):
        self.calls += 1
        if "esearch" in url and "db=clinvar" in url:
            return json.dumps(self.search)
        if "esummary" in url and "db=clinvar" in url:
            return json.dumps(_SUMMARY)
        raise AssertionError(url)


def test_a_term_clinvar_searched_without_is_named_every_time():
    fetch = _Fetch(_DROPPED)
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    for _ in range(2):  # the repeat must not lose it to the search cache
        result = service.search("clinvar", "BRCA1 xqzvwplkt", limit=2)
        assert [row["id"] for row in result["results"]] == [
            "VCV000017661",
            "VCV000055407",
        ]
        assert "ClinVar did not recognise xqzvwplkt" in result.get("note", "")


def test_a_clean_clinvar_search_has_no_note_and_is_still_cached():
    fetch = _Fetch(_CLEAN)
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    first = service.search("clinvar", "BRCA1", limit=2)
    calls = fetch.calls
    second = service.search("clinvar", "BRCA1", limit=2)
    assert "note" not in first and "note" not in second
    assert fetch.calls == calls  # served from the cache
