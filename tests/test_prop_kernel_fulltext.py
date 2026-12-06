"""Property tests for what ``host.fetch_fulltext`` / ``web_fetch_many`` says it read.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. Every
service the batch asks -- the Europe PMC search, its ``fullTextXML``, NCBI
``efetch``, ``api.biorxiv.org`` and the JATS file it names -- is a stub that
answers as a generated world says; ``fetch_documents`` and ``jats_text`` are
real.

| bug class | property | fixes |
|-----------|----------|-------|
| a row claims full text it never read, misses a body one request away, or turns a failed search into a finding about the paper | `test_a_row_is_full_text_exactly_when_a_source_served_the_body` | cf8311199, 78413ad13, ec16a922b |
"""

from __future__ import annotations

import urllib.parse

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import fulltext
from openai4s.host.literature import quote_doi

pytestmark = pytest.mark.stubbed_backend

_DOIS = (
    "10.1038/s41586-020-2012-7",
    "10.1126/science.1225829",
    "10.1101/2020.03.01.972935",
    "10.64898/2025.11.02.123456",
)
_DOCUMENT = st.sampled_from(["body", "front", "error", "empty"])
_DETAILS = st.sampled_from(["post", "none", "fail"])


def _xml(kind: str, title: str) -> str:
    front = (
        f"<front><article-meta><title-group><article-title>{title}"
        "</article-title></title-group><abstract><p>An abstract.</p></abstract>"
        "</article-meta></front>"
    )
    if kind == "front":
        # What NCBI serves when the publisher withholds the XML.
        return f"<pmc-articleset><article>{front}</article></pmc-articleset>"
    return (
        f"<article>{front}<body><sec><title>Results</title>"
        "<p>Cas9 cuts DNA.</p></sec></body></article>"
    )


@st.composite
def _worlds(draw):
    dois = draw(st.lists(st.sampled_from(_DOIS), min_size=1, max_size=3, unique=True))
    world = {"search": draw(st.sampled_from(["ok", "fail"])), "papers": {}}
    for index, doi in enumerate(dois):
        world["papers"][doi] = {
            "pmcid": f"PMC{900 + index}",
            "in_epmc": draw(st.booleans()),
            "has_pmcid": draw(st.booleans()),
            "epmc": draw(_DOCUMENT),
            "pmc": draw(_DOCUMENT),
            "biorxiv": draw(_DETAILS),
            "medrxiv": draw(_DETAILS),
            "jats": draw(_DOCUMENT),
        }
    return world


def _fetcher(world):
    papers = world["papers"]
    by_pmcid = {paper["pmcid"]: paper for paper in papers.values()}

    def document(kind):
        if kind == "error":
            raise RuntimeError("HTTP Error 500: Internal Server Error")
        if kind == "empty":
            return {"content": ""}
        return {"content": _xml(kind, "A paper")}

    def fetch(url, **_options):
        if url.startswith(f"{fulltext.EUROPEPMC_REST}/search?"):
            if world["search"] == "fail":
                raise RuntimeError("HTTP Error 503: Service Unavailable")
            results = [
                {
                    "doi": doi,
                    "title": "A paper",
                    "abstractText": "An abstract.",
                    **({"pmcid": paper["pmcid"]} if paper["has_pmcid"] else {}),
                }
                for doi, paper in papers.items()
                if paper["in_epmc"]
            ]
            return {"json": {"resultList": {"result": results}}}
        if url.startswith(f"{fulltext.EUROPEPMC_REST}/") and url.endswith(
            "/fullTextXML"
        ):
            ident = url[len(fulltext.EUROPEPMC_REST) + 1 : -len("/fullTextXML")]
            return document(by_pmcid[ident]["epmc"])
        if url.startswith(fulltext.NCBI_PMC_EFETCH):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            return document(by_pmcid["PMC" + query["id"][0]]["pmc"])
        for server in ("biorxiv", "medrxiv"):
            prefix = f"{fulltext.BIORXIV_API}/{server}/"
            if url.startswith(prefix):
                doi = next(d for d in papers if quote_doi(d) == url[len(prefix) :])
                answer = papers[doi][server]
                if answer == "fail":
                    raise RuntimeError("HTTP Error 502: Bad Gateway")
                posts = []
                if answer == "post":
                    posts = [
                        {
                            "title": "A preprint",
                            "abstract": "A preprint abstract.",
                            "jatsxml": f"https://www.biorxiv.org/jats/{quote_doi(doi)}.xml",
                        }
                    ]
                return {"json": {"collection": posts}}
        if url.startswith("https://www.biorxiv.org/jats/"):
            doi = next(
                d
                for d in papers
                if url == f"https://www.biorxiv.org/jats/{quote_doi(d)}.xml"
            )
            return document(papers[doi]["jats"])
        raise AssertionError(f"unexpected request {url}")

    return fetch


def _paper(**facts):
    base = {
        "pmcid": "PMC900",
        "in_epmc": False,
        "has_pmcid": False,
        "epmc": "error",
        "pmc": "error",
        "biorxiv": "none",
        "medrxiv": "none",
        "jats": "error",
    }
    return {**base, **facts}


@given(world=_worlds())
@example(
    world={
        "search": "ok",
        "papers": {
            "10.1126/science.1225829": _paper(
                in_epmc=True, has_pmcid=True, epmc="error", pmc="front"
            )
        },
    }
)
@example(
    world={
        "search": "ok",
        "papers": {"10.64898/2025.11.02.123456": _paper(biorxiv="post", jats="body")},
    }
)
@example(
    world={"search": "fail", "papers": {"10.1038/s41586-020-2012-7": _paper()}},
)
def test_a_row_is_full_text_exactly_when_a_source_served_the_body(world):
    """A row reads ``full_text`` only from a source that served a document
    with a body -- never a front matter, an empty answer or an error -- and it
    does whenever the paper's Europe PMC record or, for a bioRxiv/medRxiv DOI
    under either prefix, its JATS file holds one; a Europe PMC search that
    failed is reported as that failure and never as the paper being absent.

    Generalises: cf8311199, 78413ad13, ec16a922b.
    """
    papers = world["papers"]
    answer = fulltext.fetch_documents(list(papers), fetch=_fetcher(world), timeout=1.0)
    rows = {row["doi"]: row for row in answer["results"]}
    for doi, paper in papers.items():
        row = rows[doi]
        said = (doi, paper, world["search"], row)
        found = world["search"] == "ok" and paper["in_epmc"] and paper["has_pmcid"]
        epmc_body = found and "body" in (paper["epmc"], paper["pmc"])
        preprint = doi.startswith(("10.1101/", "10.64898/"))
        listed = "post" in (paper["biorxiv"], paper["medrxiv"])
        jats_body = preprint and listed and paper["jats"] == "body"
        if row["text_level"] == "full_text":
            served = {
                "europepmc": paper["epmc"],
                "pmc": paper["pmc"],
                "biorxiv": paper["jats"],
                "medrxiv": paper["jats"],
            }[row["source"]]
            assert served == "body", said
            assert row["source"] in ("europepmc", "pmc") or preprint, said
        assert (row["text_level"] == "full_text") == (epmc_body or jats_body), said
        if world["search"] == "fail":
            tried = " | ".join(row.get("tried", []))
            assert "not in Europe PMC" not in tried, said
            if row["text_level"] != "full_text" and not (preprint and listed):
                assert "503" in tried, said
