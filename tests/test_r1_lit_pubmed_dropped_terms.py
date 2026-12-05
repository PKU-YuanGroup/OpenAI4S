"""R1-LIT-5: PubMed says which search terms it searched without.

NCBI E-utilities drop a term they do not recognise and answer as if nothing
was dropped: on 2026-12-02 ``esearch`` (db=pubmed) for "CRISPR xqzvwplkt"
answered 73,291 CRISPR hits, with ``errorlist.phrasesnotfound:
["xqzvwplkt"]`` as the only trace. H-58 made GEO name such terms in the
result's ``note``; PubMed -- the source the prompt now sends paper searches
to first (H-71) -- dropped them silently, so a search narrowed by a term
NCBI does not know came back as if it had been narrowed.
"""

from __future__ import annotations

import json

import pytest

from openai4s.host import stage10_science as stage10_mod
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

#: The shape of the recorded answer (translation strings shortened).
_DROPPED = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {
        "count": "73291",
        "retmax": "1",
        "retstart": "0",
        "idlist": ["43123041"],
        "translationset": [{"from": "CRISPR", "to": '"crispr"[All Fields]'}],
        "querytranslation": '"crispr"[All Fields]',
        "errorlist": {"phrasesnotfound": ["xqzvwplkt"], "fieldsnotfound": []},
    },
}
_CLEAN = {
    "esearchresult": {
        "count": "1",
        "retmax": "1",
        "retstart": "0",
        "idlist": ["43123041"],
        "querytranslation": '"crispr"[All Fields]',
    }
}
_SUMMARY = {
    "result": {
        "uids": ["43123041"],
        "43123041": {"title": "A synthetic CRISPR paper.", "source": "J Test"},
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
        if "esearch" in url and "db=pubmed" in url:
            return json.dumps(self.search)
        if "esummary" in url and "db=pubmed" in url:
            return json.dumps(_SUMMARY)
        raise AssertionError(url)


def test_a_term_pubmed_searched_without_is_named_every_time():
    fetch = _Fetch(_DROPPED)
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    for _ in range(2):  # the repeat must not lose it to the search cache
        result = service.search("pubmed", "CRISPR xqzvwplkt", limit=1)
        assert result["results"][0]["id"] == "43123041"
        assert "xqzvwplkt" in result.get("note", "")
        assert "PubMed" in result["note"]


def test_a_clean_pubmed_search_has_no_note_and_is_still_cached():
    fetch = _Fetch(_CLEAN)
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    first = service.search("pubmed", "CRISPR", limit=1)
    calls = fetch.calls
    second = service.search("pubmed", "CRISPR", limit=1)
    assert "note" not in first and "note" not in second
    assert fetch.calls == calls  # served from the cache
