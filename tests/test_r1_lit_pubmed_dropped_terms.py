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
from openai4s.host.science import ScienceConnectorError, ScienceConnectorService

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


#: More dropped terms than one note holds, and one the search ignored.
_LONG_TERMS = [f"unknownterm{index}" + "x" * 80 for index in range(8)]


class _ShortOfOne(_Fetch):
    """Three hits, the middle one without its details until ``repair``."""

    def __init__(self, lists: dict) -> None:
        super().__init__(
            {"esearchresult": {"count": "9", "idlist": ["1", "2", "3"], **lists}}
        )
        self.rows = {"1": {"title": "One"}, "3": {"title": "Three"}}

    def repair(self) -> None:
        self.rows["2"] = {"title": "Two"}

    def __call__(self, url, fmt, timeout, max_chars):
        if "esummary" in url:
            self.calls += 1
            return json.dumps({"result": {"uids": ["1", "2", "3"], **self.rows}})
        return super().__call__(url, fmt, timeout, max_chars)


@pytest.mark.parametrize(
    ("lists", "warnings"),
    [
        (
            {"errorlist": {"phrasesnotfound": ["xqzvwplkt"]}},
            ["PubMed did not recognise xqzvwplkt and searched without it"],
        ),
        (
            {
                "errorlist": {"phrasesnotfound": _LONG_TERMS},
                "warninglist": {"phrasesignored": ["the"]},
            },
            ["PubMed did not recognise unknownterm0", "PubMed ignored the"],
        ),
    ],
    ids=["one short warning", "a warning too long to keep whole"],
)
def test_a_missing_paper_and_a_dropped_term_are_both_said_the_count_first(
    lists, warnings
):
    """Neither note stands in for the other, and a reader that keeps only the
    beginning of a long note still learns how many papers are missing."""
    fetch = _ShortOfOne(lists)
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    for _ in range(2):  # neither note is lost to the search cache
        result = service.search("pubmed", "CRISPR xqzvwplkt", limit=3)
        assert [row["id"] for row in result["results"]] == ["1", "3"]
        note = result["note"]
        assert note.startswith(
            "3 PubMed records requested for this page, 2 returned, 1 missing: "
        )
        # Ahead of every warning, how to ask again included.
        said = [note.index("and cursor '0'; "), *map(note.index, warnings)]
        assert said == sorted(said)
    assert fetch.calls == 4

    # The paper turns up: only the dropped terms are left to say.
    fetch.repair()
    result = service.search("pubmed", "CRISPR xqzvwplkt", limit=3)
    assert [row["id"] for row in result["results"]] == ["1", "2", "3"]
    assert result["note"].startswith(warnings[0])
    assert "missing" not in result["note"]


def test_a_page_with_no_details_is_an_error_even_when_a_term_was_dropped():
    """Naming the dropped term does not make an answer of a failed page."""
    fetch = _ShortOfOne({"errorlist": {"phrasesnotfound": ["xqzvwplkt"]}})
    fetch.rows = {}
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    with pytest.raises(ScienceConnectorError, match="3 records requested, 0 returned"):
        service.search("pubmed", "CRISPR xqzvwplkt", limit=3)

    # Asked again once the details are there, it answers and names the term.
    fetch.rows = {pmid: {"title": "A paper"} for pmid in ("1", "2", "3")}
    result = service.search("pubmed", "CRISPR xqzvwplkt", limit=3)
    assert result["count"] == 3
    assert (
        result["note"] == "PubMed did not recognise xqzvwplkt and searched without it"
    )


@pytest.mark.parametrize(
    ("lists", "note", "searches"),
    [
        # Nothing was found, so no term was "searched without".
        ({"errorlist": {"phrasesnotfound": ["xqzvwplkt"]}}, None, 1),
        ({"warninglist": {"phrasesignored": ["the"]}}, "PubMed ignored the", 2),
    ],
    ids=["a term not found", "an ignored term"],
)
def test_a_search_that_matched_nothing_answers_as_it_did(lists, note, searches):
    """An empty hit list is an empty answer: no paper is missing from it, and
    only an answer without a note is kept for the next minute."""
    fetch = _Fetch({"esearchresult": {"count": "0", "idlist": [], **lists}})
    service = ScienceConnectorService(fetch=fetch, stage10=True)
    for _ in range(2):
        result = service.search("pubmed", "the xqzvwplkt", limit=3)
        assert (result["count"], result["results"]) == (0, [])
        assert result["next_cursor"] is None
        assert result.get("note") == note
    assert fetch.calls == searches
