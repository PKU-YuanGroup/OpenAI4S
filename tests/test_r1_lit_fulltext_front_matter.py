"""R1-LIT-1: a PMC article NCBI serves as front matter only is not full text.

For an article whose publisher does not allow the XML to be downloaded,
NCBI ``efetch`` (db=pmc) answers HTTP 200 with the ``<front>`` (title,
abstract) and no ``<body>``, and an XML comment saying so; Europe PMC's
``fullTextXML`` answered HTTP 500 for the same article (both seen for
PMC6286148 on 2026-12-02). ``jats_text`` turned that into the text
``"# <title>"``, so ``web_fetch_many`` reported the paper as ``full_text``
(80 characters) and every ``find`` term as occurring 0 times in it: a
"this paper never mentions Cas9" answer for the Cas9 paper. The shapes below
are those answers; the title and abstract are synthetic.
"""

from __future__ import annotations

import pytest

from openai4s.host.fulltext import fetch_documents, jats_text

pytestmark = pytest.mark.stubbed_backend

_DOI = "10.1126/science.0000001"

#: NCBI efetch's answer for a PMC article the publisher withholds.
_FRONT_ONLY = (
    '<?xml version="1.0"  ?><!DOCTYPE pmc-articleset PUBLIC "-//NLM//DTD '
    'ARTICLE SET 2.0//EN" "https://dtd.nlm.nih.gov/ncbi/pmc/articleset/'
    'nlm-articleset-2.0.dtd"><pmc-articleset><article article-type='
    '"research-article" xml:lang="en" dtd-version="1.4"><!--The publisher of '
    "this article does not allow downloading of the full text in XML form.-->"
    "<front><article-meta><title-group><article-title>A synthetic "
    "endonuclease paper</article-title></title-group><abstract><p>Synthetic "
    "abstract: the nuclease Cas9 cuts DNA.</p></abstract></article-meta>"
    "</front></article></pmc-articleset>"
)

#: Europe PMC's core search record for the same article (fields as sent).
_RECORD = {
    "id": "22745249",
    "source": "MED",
    "pmid": "22745249",
    "pmcid": "PMC6286148",
    "fullTextIdList": {"fullTextId": ["PMC6286148"]},
    "doi": _DOI,
    "title": "A synthetic endonuclease paper.",
    "pubYear": "2012",
    "journalInfo": {"journal": {"title": "Science (New York, N.Y.)"}},
    "isOpenAccess": "N",
    "inEPMC": "Y",
    "inPMC": "Y",
    "abstractText": "Synthetic abstract: the nuclease Cas9 cuts DNA.",
}


def _fetch(url: str, **_options):
    if "/europepmc/webservices/rest/search?" in url:
        return {"url": url, "json": {"resultList": {"result": [dict(_RECORD)]}}}
    if url.endswith("/PMC6286148/fullTextXML"):
        raise RuntimeError("HTTP Error 500: Internal Server Error")
    if "efetch.fcgi" in url and "id=6286148" in url:
        return {"url": url, "content": _FRONT_ONLY}
    raise AssertionError(f"unexpected request {url}")


def test_front_matter_alone_is_not_parsed_as_an_article_text():
    parsed = jats_text(_FRONT_ONLY)
    assert "text" not in parsed
    assert "no body text" in parsed["error"]


def test_a_withheld_pmc_article_is_read_as_its_abstract_not_full_text():
    result = fetch_documents([_DOI], fetch=_fetch, find=["Cas9"])
    row = result["results"][0]
    assert row["text_level"] == "abstract"
    assert result["full_text"] == 0 and result["abstract_only"] == 1
    assert any("no body text" in step for step in row["tried"])
    # The term is counted in the abstract that was read, not 0 in a title.
    assert row["matches"]["Cas9"]["count"] == 1
