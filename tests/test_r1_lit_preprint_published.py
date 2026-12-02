"""R1-LIT-14: a preprint that has been published says so, next to its own DOI.

The bioRxiv preprint 10.1101/2020.03.22.002386 (the SARS-CoV-2 interaction
map) was published as 10.1038/s41586-020-2286-9; bioRxiv's details record
that (``published``, recorded on 2026-12-02) and Crossref records it as the
preprint's ``relation.is-preprint-of``. Neither reached the model:

* ``verify_dois`` asked Crossref with a ``select`` that left ``relation``
  out, so the row said only "registered · 2020 · ... " for the preprint;
* ``web_fetch_many`` put bioRxiv's ``published`` on the row
  (``published_doi``) but its table -- what the model reads -- never showed
  it.

A literature table then cites the preprint where the peer-reviewed paper
exists. The rows keep the preprint's own DOI and name both, instead of
switching one for the other.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import urllib.parse
from pathlib import Path

import pytest

from openai4s.host.literature import verify_dois
from openai4s.host.science import ScienceConnectorService
from openai4s.tools.literature import VerifyDoisTool
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import BIORXIV_DETAILS

pytestmark = pytest.mark.stubbed_backend

_PREPRINT = "10.1101/2020.03.22.002386"
_JOURNAL = "10.1038/s41586-020-2286-9"
_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"

#: The preprint's Crossref record, in Crossref's shape (``relation`` as in
#: the recorded ``has-review`` of 10.1038/nature14539).
_CROSSREF_PREPRINT = {
    "DOI": _PREPRINT,
    "type": "posted-content",
    "subtype": "preprint",
    "title": [
        "A SARS-CoV-2-Human Protein-Protein Interaction Map Reveals Drug "
        "Targets and Potential Drug-Repurposing"
    ],
    "author": [{"given": "David E.", "family": "Gordon", "sequence": "first"}],
    "publisher": "openRxiv",
    "institution": [{"name": "bioRxiv"}],
    "issued": {"date-parts": [[2020, 3, 22]]},
    "published": {"date-parts": [[2020, 3, 22]]},
    "relation": {
        "is-preprint-of": [{"id-type": "doi", "id": _JOURNAL, "asserted-by": "subject"}]
    },
}


def _crossref(url: str, **options):
    """Crossref's filter API, answering only the fields ``select`` names."""

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    fields = query["select"][0].split(",")
    item = {k: v for k, v in _CROSSREF_PREPRINT.items() if k in fields}
    return {"url": url, "json": {"message": {"items": [item]}}}


def test_verify_dois_names_the_journal_version_and_keeps_the_preprint():
    result = verify_dois([_PREPRINT], fetch=_crossref)
    row = result["results"][0]
    assert row["doi"] == _PREPRINT
    assert row["type"] == "posted-content"
    assert row["published_doi"] == _JOURNAL
    assert f"preprint, published as {_JOURNAL}" in row["snippet"]

    table = VerifyDoisTool().render_observation(result)
    assert f"preprint {_PREPRINT}, published as {_JOURNAL}" in table


def test_science_search_names_the_journal_version_of_a_preprint_record():
    def fetch(url, fmt, timeout, max_chars):
        assert url == f"https://api.crossref.org/works/{_PREPRINT}"
        return json.dumps({"message": _CROSSREF_PREPRINT})

    result = ScienceConnectorService(fetch=fetch).search("crossref", _PREPRINT, limit=1)
    record = result["results"][0]
    assert record["id"] == _PREPRINT
    assert record["attributes"]["published_doi"] == _JOURNAL
    assert f"published as {_JOURNAL}" in record["snippet"]


def test_the_skill_passes_the_journal_version_on():
    spec = importlib.util.spec_from_file_location("lr_r1_lit_14", _KERNEL)
    assert spec is not None and spec.loader is not None
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)

    class _Host:
        def verify_dois(self, dois):
            return verify_dois(dois, fetch=_crossref)

    lr.lr_sdk = lambda: _Host()
    assert lr.verify_dois([_PREPRINT])[_PREPRINT]["published_doi"] == _JOURNAL


class _Runtime:
    def fetch_web(self, url: str, **options):
        if url.startswith("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"):
            return {"url": url, "json": {"resultList": {"result": []}}}
        if url == f"https://api.biorxiv.org/details/biorxiv/{_PREPRINT}":
            return {"url": url, "json": copy.deepcopy(BIORXIV_DETAILS)}
        if url.startswith("https://www.biorxiv.org/content/"):
            return {"error": "HTTP Error 403: Forbidden"}
        raise AssertionError(f"unexpected request {url}")


def test_web_fetch_many_shows_the_journal_version_it_found():
    tool = get_tool("web_fetch_many")
    assert tool is not None
    result = tool.execute(_Runtime(), {"dois": [_PREPRINT]})
    row = result["results"][0]
    assert row["doi"] == _PREPRINT and row["published_doi"] == _JOURNAL

    text = format_tool_result(tool, result)
    assert f"preprint {_PREPRINT}, published as {_JOURNAL}" in text
