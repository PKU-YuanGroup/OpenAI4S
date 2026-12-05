"""R2-7: a PubMed search takes ``year_from`` / ``year_to``.

The prompt sends paper searches to PubMed first (H-71), the tool's schema
offers ``year_from`` and ``year_to`` for every database, and Crossref,
OpenAlex, Europe PMC, bioRxiv and GEO take them. PubMed alone refused with
"PubMed does not support filter(s): year_from, year_to". In a real-model
run of a literature task ("papers since 2019") the model asked PubMed with a
year range four times in a row before trying another source.

PubMed's ``esearch`` restricts by publication date with ``datetype=pdat``
and ``mindate`` / ``maxdate``: the same parameters GEO's search has sent
since H-58.
"""

from __future__ import annotations

import json
import urllib.parse

import pytest

from openai4s.host import stage10_science as stage10_mod
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

_SEARCH = {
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
    def __init__(self) -> None:
        self.searches: list[dict[str, str]] = []

    def __call__(self, url, fmt, timeout, max_chars):
        if "esearch" in url and "db=pubmed" in url:
            query = urllib.parse.urlsplit(url).query
            self.searches.append(dict(urllib.parse.parse_qsl(query)))
            return json.dumps(_SEARCH)
        if "esummary" in url and "db=pubmed" in url:
            return json.dumps(_SUMMARY)
        raise AssertionError(url)


def _search(filters):
    fetch = _Fetch()
    service = ScienceConnectorService(fetch=fetch)
    result = service.search("pubmed", "CRISPR base editing", limit=1, filters=filters)
    return result, fetch.searches


def test_a_year_range_is_sent_as_the_publication_date():
    result, searches = _search({"year_from": 2019, "year_to": 2021})

    assert [row["title"] for row in result["results"]] == ["A synthetic CRISPR paper."]
    (sent,) = searches
    assert sent["term"] == "CRISPR base editing"
    assert (sent["datetype"], sent["mindate"], sent["maxdate"]) == (
        "pdat",
        "2019",
        "2021",
    )


@pytest.mark.parametrize(
    ("filters", "window"),
    [
        ({"year_from": 2019}, ("2019", "3000")),
        ({"year_to": 2010}, ("1000", "2010")),
    ],
)
def test_one_bound_leaves_the_other_open(filters, window):
    _result, (sent,) = _search(filters)

    assert (sent["mindate"], sent["maxdate"]) == window


def test_without_a_year_the_request_is_what_it_was():
    _result, (sent,) = _search({})

    assert not {"datetype", "mindate", "maxdate"} & set(sent)


def test_two_ranges_are_two_searches_not_one_cached_answer():
    fetch = _Fetch()
    service = ScienceConnectorService(fetch=fetch)
    service.search("pubmed", "CRISPR", limit=1, filters={"year_from": 2019})
    service.search("pubmed", "CRISPR", limit=1, filters={"year_from": 2023})

    assert [sent["mindate"] for sent in fetch.searches] == ["2019", "2023"]


def test_the_database_list_says_pubmed_takes_the_years():
    pubmed = next(
        row
        for row in ScienceConnectorService(fetch=_Fetch()).list_databases()["databases"]
        if row["id"] == "pubmed"
    )

    assert {"year_from", "year_to"} <= set(pubmed["filters"])


def test_a_filter_pubmed_does_not_take_is_still_refused_by_name():
    with pytest.raises(Exception, match="does not support filter"):
        _search({"work_type": "journal-article"})
