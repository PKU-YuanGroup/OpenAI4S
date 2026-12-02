"""R1-LIT-7: a PubMed record keeps the DOI PubMed holds for it.

``search_pubmed`` read the DOI only from ``elocationid`` ("doi: 10.x/y").
PubMed's ``esummary`` holds it as an article id (``articleids`` with
``idtype: "doi"``); on 2026-12-02 the recorded answers for PMID 9500320 and
PMID 13054692 (Watson and Crick, 1953) carried an empty ``elocationid`` and
the DOI only there. Those records came back with no DOI, although the
prompt sends paper searches to PubMed for records "with DOIs" (H-71) -- the
model was left to supply the DOI of a classic paper from memory.
"""

from __future__ import annotations

import json

import pytest

from openai4s.host import stage10_science as stage10_mod
from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend

_SEARCH = {
    "esearchresult": {
        "count": "3",
        "retmax": "3",
        "retstart": "0",
        "idlist": ["13054692", "9500320", "22745249"],
    }
}
#: The fields of the recorded answers that matter here.
_SUMMARY = {
    "result": {
        "uids": ["13054692", "9500320", "22745249"],
        "13054692": {
            "title": "Molecular structure of nucleic acids.",
            "source": "Nature",
            "elocationid": "",
            "articleids": [
                {"idtype": "pubmed", "idtypen": 1, "value": "13054692"},
                {"idtype": "doi", "idtypen": 3, "value": "10.1038/171737a0"},
            ],
        },
        "9500320": {
            "title": "A retracted 1998 article.",
            "source": "Lancet",
            "elocationid": "",
            "articleids": [
                {"idtype": "pubmed", "idtypen": 1, "value": "9500320"},
                {
                    "idtype": "doi",
                    "idtypen": 3,
                    "value": "10.1016/s0140-6736(97)11096-0",
                },
            ],
        },
        # A modern record has both; the answer is the same DOI.
        "22745249": {
            "title": "A programmable dual-RNA-guided DNA endonuclease.",
            "source": "Science",
            "elocationid": "doi: 10.1126/science.1225829",
            "articleids": [
                {"idtype": "pubmed", "idtypen": 1, "value": "22745249"},
                {"idtype": "doi", "idtypen": 3, "value": "10.1126/science.1225829"},
            ],
        },
    }
}


@pytest.fixture(autouse=True)
def _clear_stage10_cache():
    with stage10_mod._CACHE_LOCK:
        stage10_mod._CACHE.clear()
    yield
    with stage10_mod._CACHE_LOCK:
        stage10_mod._CACHE.clear()


def _fetch(url, fmt, timeout, max_chars):
    if "esearch" in url and "db=pubmed" in url:
        return json.dumps(_SEARCH)
    if "esummary" in url and "db=pubmed" in url:
        return json.dumps(_SUMMARY)
    raise AssertionError(url)


def test_a_doi_held_only_as_an_article_id_is_returned():
    service = ScienceConnectorService(fetch=_fetch, stage10=True)
    result = service.search("pubmed", "nucleic acid structure", limit=3)
    dois = {row["id"]: row["attributes"].get("doi") for row in result["results"]}
    assert dois == {
        "13054692": "10.1038/171737a0",
        "9500320": "10.1016/s0140-6736(97)11096-0",
        "22745249": "10.1126/science.1225829",
    }


def test_the_elocationid_still_answers_when_there_is_no_article_id():
    summary = json.loads(json.dumps(_SUMMARY))
    summary["result"]["22745249"]["articleids"] = []

    def fetch(url, fmt, timeout, max_chars):
        if "esummary" in url:
            return json.dumps(summary)
        return _fetch(url, fmt, timeout, max_chars)

    service = ScienceConnectorService(fetch=fetch, stage10=True)
    result = service.search("pubmed", "Cas9", limit=3)
    row = next(row for row in result["results"] if row["id"] == "22745249")
    assert row["attributes"]["doi"] == "10.1126/science.1225829"
