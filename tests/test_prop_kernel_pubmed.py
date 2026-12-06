"""Property tests for what a PubMed search asks and what it hands back.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. NCBI's
``esearch`` and ``esummary`` are a stub answering from a generated set of
records; ``ScienceConnectorService.search`` is real, cache included.

| bug class | property | fixes |
|-----------|----------|-------|
| a PubMed search dropped the DOI PubMed holds, or the year range it was asked for | `test_a_pubmed_search_asks_for_the_range_given_and_keeps_each_records_doi` | a0e77bb3e, da750743e |
"""

from __future__ import annotations

import json
import urllib.parse

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import stage10_science
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

_DOIS = ("10.1038/171737a0", "10.1016/s0140-6736(97)11096-0", "10.1126/science.1225829")
_YEARS = st.sampled_from([None, 1953, 2019, 2023])
#: A range in order: an inverted one is refused before anything is asked.
_RANGES = st.tuples(_YEARS, _YEARS).map(
    lambda pair: tuple(sorted(pair)) if None not in pair else pair
)


@st.composite
def _records(draw):
    count = draw(st.integers(1, 4))
    records = {}
    for index in range(count):
        doi = draw(st.sampled_from(_DOIS))
        held = draw(st.sampled_from(["both", "article_id", "elocation", "none"]))
        article_ids = [{"idtype": "pubmed", "value": str(1000 + index)}]
        if draw(st.booleans()):
            article_ids.append({"idtype": "pmc", "value": f"PMC{index}"})
        if held in ("both", "article_id"):
            article_ids.insert(
                draw(st.integers(0, len(article_ids))), {"idtype": "doi", "value": doi}
            )
        records[str(1000 + index)] = {
            "doi": doi if held != "none" else None,
            "summary": {
                "title": f"Paper {index}.",
                "source": "J Test",
                "elocationid": f"doi: {doi}" if held in ("both", "elocation") else "",
                "articleids": article_ids,
            },
        }
    return records


def _fetcher(records, searches):
    def fetch(url, fmt, timeout, max_chars):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "esearch" in url and query.get("db") == "pubmed":
            searches.append(query)
            ids = list(records)
            return json.dumps(
                {
                    "esearchresult": {
                        "count": str(len(ids)),
                        "retmax": str(len(ids)),
                        "retstart": "0",
                        "idlist": ids,
                    }
                }
            )
        if "esummary" in url and query.get("db") == "pubmed":
            return json.dumps(
                {
                    "result": {
                        "uids": list(records),
                        **{pmid: rec["summary"] for pmid, rec in records.items()},
                    }
                }
            )
        raise AssertionError(url)

    return fetch


@given(
    records=_records(),
    ranges=st.lists(_RANGES, min_size=1, max_size=3),
)
@example(
    records={
        "13054692": {
            "doi": "10.1038/171737a0",
            "summary": {
                "title": "Molecular structure of nucleic acids.",
                "source": "Nature",
                "elocationid": "",
                "articleids": [
                    {"idtype": "pubmed", "value": "13054692"},
                    {"idtype": "doi", "value": "10.1038/171737a0"},
                ],
            },
        }
    },
    ranges=[(2019, None), (2023, None)],
)
def test_a_pubmed_search_asks_for_the_range_given_and_keeps_each_records_doi(
    records, ranges
):
    """Every PubMed search asks ``esearch`` for exactly the publication years
    it was given -- one bound leaving the other open, none adding nothing --
    a different range is never answered from another's cache, and every record
    comes back with the DOI PubMed holds for it, as an article id or in its
    ``elocationid``.

    Generalises: a0e77bb3e, da750743e.
    """
    with stage10_science._CACHE_LOCK:
        stage10_science._CACHE.clear()
    searches: list[dict] = []
    service = ScienceConnectorService(fetch=_fetcher(records, searches), stage10=True)
    asked: list[tuple] = []
    for year_from, year_to in ranges:
        filters = {
            key: value
            for key, value in (("year_from", year_from), ("year_to", year_to))
            if value is not None
        }
        result = service.search("pubmed", "nucleic acid", limit=4, filters=filters)
        window = (
            None
            if year_from is None and year_to is None
            else (str(year_from or 1000), str(year_to or 3000))
        )
        if window not in asked:
            sent = searches[-1]
            if window is None:
                assert not {"datetype", "mindate", "maxdate"} & set(sent), sent
            else:
                assert (sent["datetype"], sent["mindate"], sent["maxdate"]) == (
                    "pdat",
                    *window,
                ), (window, sent)
            asked.append(window)
        assert len(searches) == len(asked), (asked, searches)
        dois = {row["id"]: row["attributes"].get("doi") for row in result["results"]}
        assert dois == {pmid: rec["doi"] for pmid, rec in records.items()}, (
            dois,
            records,
        )
