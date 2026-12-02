"""H-68 / H-72: several papers read in one native call, one row each.

A literature task read abstracts only: the publishers were outside the
allowlist, ``web_fetch`` reads one URL at a time, and the G-134
``host.web_fetch_many`` existed only inside the kernel and was never called.
``web_fetch_many`` is now a native tool: ``dois`` finds each paper's
open-access text (Europe PMC, then the same PMC article from NCBI, then the
bioRxiv / medRxiv JATS, else the abstract) and ``find`` counts and quotes the
compared terms per paper; ``urls`` reads pages through ``web_fetch`` itself.

Europe PMC's search answer and the bioRxiv details are the 2026-12-02
recordings; the article bodies are synthetic JATS (not real article text).
"""

from __future__ import annotations

import copy

import pytest

from openai4s import egress
from openai4s.host.fulltext import jats_text
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import (
    BIORXIV_DETAILS,
    BIORXIV_NOT_FOUND,
    EUROPEPMC_SEARCH,
)

pytestmark = pytest.mark.stubbed_backend

_PMC_PAPER = "10.1038/s41586-020-2012-7"
_PREPRINT = "10.1101/2020.03.22.002386"
_PAYWALLED = "10.1038/nature14539"
_MADE_UP = "10.9999/made.up.doi.12345"

_JATS = """<?xml version="1.0"?>
<!DOCTYPE {root} PUBLIC "-//NLM//DTD JATS//EN" "JATS-archivearticle1.dtd">
{open}<article><front><article-meta>
<title-group><article-title>{title}</article-title></title-group>
<abstract><p>A synthetic abstract for the test.</p></abstract>
</article-meta></front><body>
<sec><title>Introduction</title><p>Background text.</p></sec>
<sec sec-type="methods"><title>Methods</title>
<sec><title>Sequencing</title><p>{methods}</p></sec>
</sec>
<sec><title>Results</title><p>{results}</p></sec>
</body><back><ref-list><ref>Not part of the text.</ref></ref-list></back></article>{close}
"""


def _jats(title: str, methods: str, results: str, *, wrapped: bool = False) -> str:
    return _JATS.format(
        root="pmc-articleset" if wrapped else "article",
        open="<pmc-articleset>" if wrapped else "",
        close="</pmc-articleset>" if wrapped else "",
        title=title,
        methods=methods,
        results=results,
    )


def _search_answer() -> dict:
    data = copy.deepcopy(EUROPEPMC_SEARCH)
    for record in data["resultList"]["result"]:
        if record.get("doi") == _PAYWALLED:
            record["abstractText"] = (
                "A synthetic <i>abstract</i> about neural networks."
            )
    return data


class _Runtime:
    """The Host ports a native tool gets: the guarded fetch and call_host."""

    def __init__(self) -> None:
        self.fetched: list[str] = []
        self.host_calls: list[tuple[str, dict]] = []

    def fetch_web(self, url: str, **options):
        self.fetched.append(url)
        rest = "https://www.ebi.ac.uk/europepmc/webservices/rest"
        if url.startswith(rest + "/search?"):
            return {"url": url, "json": _search_answer()}
        if url == rest + "/PMC7095418/fullTextXML":
            # Recorded on 2026-12-02: Europe PMC's full-text endpoint answered
            # HTTP 500 for this article for most of the day.
            raise RuntimeError("HTTP Error 500: Internal Server Error")
        if url.startswith(rest + "/PPR"):
            return {"error": "HTTP Error 404: Not Found"}
        if url.startswith("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch"):
            assert "db=pmc" in url and "id=7095418" in url
            body = _jats(
                "Outbreak paper",
                "We used metagenomic sequencing and phylogenetic analysis.",
                "The phylogenetic tree places the virus near bat viruses.",
                wrapped=True,
            )
            return {"url": url, "content": body}
        if url == "https://api.biorxiv.org/details/biorxiv/10.1101/2020.03.22.002386":
            return {"url": url, "json": copy.deepcopy(BIORXIV_DETAILS)}
        if url.startswith("https://api.biorxiv.org/details/"):
            return {"url": url, "json": copy.deepcopy(BIORXIV_NOT_FOUND)}
        if url.startswith("https://www.biorxiv.org/content/"):
            body = _jats(
                "Interaction map",
                "Affinity purification mass spectrometry identified interactions.",
                "We found 332 interactions; no phylogenetic work was done.",
            )
            return {"url": url, "content": body}
        raise AssertionError(f"unexpected request {url}")

    def call_host(self, method: str, spec: dict):
        self.host_calls.append((method, spec))
        if "fail" in spec["url"]:
            return {"error": "network access to 'fail.test' was not approved"}
        return {
            "url": spec["url"],
            "content": "# Methods review\n\nWe compared random forest and SVM; "
            "random forest won.",
            "content_type": "text/html",
        }


def _run(runtime, arguments):
    tool = get_tool("web_fetch_many")
    assert tool is not None
    assert tool.validation_error(arguments) is None
    result = tool.execute(runtime, arguments)
    return result, format_tool_result(tool, result)


def test_dois_get_the_open_access_full_text_one_row_each():
    runtime = _Runtime()
    result, text = _run(
        runtime,
        {
            "dois": [_PMC_PAPER, _PREPRINT, _PAYWALLED, _MADE_UP, "not a doi"],
            "find": ["phylogenetic", "mass spectrometry"],
        },
    )

    searches = [u for u in runtime.fetched if "/search?" in u]
    assert len(searches) == 1  # one Europe PMC search for the whole list
    assert runtime.host_calls == []

    pmc, preprint, paywalled, made_up, junk = result["results"]
    assert pmc["text_level"] == "full_text" and pmc["source"] == "pmc"
    assert pmc["sections"] == ["Introduction", "Methods", "Results"]
    assert pmc["matches"]["phylogenetic"]["count"] == 2
    assert pmc["journal"] == "Nature" and pmc["pmcid"] == "PMC7095418"
    assert preprint["text_level"] == "full_text" and preprint["source"] == "biorxiv"
    assert preprint["matches"]["mass spectrometry"]["count"] == 1
    assert preprint["published_doi"] == "10.1038/s41586-020-2286-9"
    assert paywalled["text_level"] == "abstract"
    assert paywalled["excerpt"] == "A synthetic abstract about neural networks."
    assert made_up["text_level"] == "none" and made_up["ok"] is False
    assert "no open-access copy" in " ".join(made_up["tried"])
    assert junk["ok"] is False and "not a DOI" in junk["error"]
    assert result["full_text"] == 2 and result["abstract_only"] == 1
    assert "text" not in pmc  # summary rows by default

    # The model reads one table plus short quotes, not five bodies.
    assert "| # | document | text | source |" in text
    assert "| phylogenetic | mass spectrometry |" in text
    assert "[1] phylogenetic: …" in text
    assert len(text) < 6_000


def test_a_preprint_under_the_openrxiv_prefix_gets_its_full_text_too():
    """bioRxiv and medRxiv register new preprints under 10.64898 (recorded on
    2026-12-02 in ``science_more_recorded.py``); Europe PMC had no full text
    for this one, so the JATS file the server's own API names is the copy."""
    new_doi = "10.64898/2026.10.28.762453"

    class _Recent(_Runtime):
        def fetch_web(self, url: str, **options):
            if url == f"https://api.biorxiv.org/details/medrxiv/{new_doi}":
                self.fetched.append(url)
                details = copy.deepcopy(BIORXIV_DETAILS)
                details["collection"][-1].update(doi=new_doi, date="2026-10-28")
                return {"url": url, "json": details}
            return super().fetch_web(url, **options)

    runtime = _Recent()
    result, _text = _run(runtime, {"dois": [new_doi, _PREPRINT]})

    recent, older = result["results"]
    assert recent["text_level"] == "full_text" and recent["source"] == "medrxiv"
    assert recent["year"] == "2026"
    assert recent["sections"] == ["Introduction", "Methods", "Results"]
    assert older["text_level"] == "full_text" and older["source"] == "biorxiv"
    # Both servers were asked about it, bioRxiv first (it had no such post).
    assert [u for u in runtime.fetched if u.endswith(new_doi)] == [
        f"https://api.biorxiv.org/details/biorxiv/{new_doi}",
        f"https://api.biorxiv.org/details/medrxiv/{new_doi}",
    ]


def test_summary_false_returns_the_texts():
    result, text = _run(_Runtime(), {"dois": [_PMC_PAPER], "summary": False})
    (row,) = result["results"]
    assert row["text"].startswith("# Outbreak paper\n## Introduction")
    assert "### Sequencing" in row["text"]
    assert "Not part of the text" not in row["text"]
    assert "We used metagenomic sequencing" in text


def test_urls_go_through_web_fetch_one_at_a_time():
    runtime = _Runtime()
    result, text = _run(
        runtime,
        {"urls": ["https://a.test/review", "https://fail.test/x"], "find": ["SVM"]},
    )
    assert runtime.fetched == []  # no direct fetch: each URL is a web_fetch call
    assert [m for m, _ in runtime.host_calls] == ["web_fetch", "web_fetch"]
    page, failed = result["results"]
    assert page["title"] == "Methods review" and page["matches"]["SVM"]["count"] == 1
    assert failed["ok"] is False and "not approved" in failed["error"]
    assert "fail.test" in text


def test_a_literature_host_the_user_switched_off_is_not_reached(monkeypatch):
    monkeypatch.setattr(egress, "egress_mode", lambda: "ask")
    monkeypatch.setattr(egress, "domain_in_allowlist", lambda host: False)
    runtime = _Runtime()
    result, _text = _run(runtime, {"dois": [_PMC_PAPER]})
    assert runtime.fetched == []
    (row,) = result["results"]
    assert row["text_level"] == "none"
    assert "Settings -> Network" in row["search_error"]


def test_the_tool_is_native_and_the_sdk_reaches_it():
    tool = get_tool("web_fetch_many")
    assert tool is not None and tool.requires_approval is False
    assert tool.validation_error({}) is not None  # dois or urls
    assert tool.validation_error({"dois": [_PMC_PAPER] * 21}) is not None

    from openai4s.sdk.host import _Host, decode_args

    sent: list[tuple[str, list]] = []

    def host_call(method, args):
        sent.append((method, decode_args(args)))
        return {"results": []}

    _Host(host_call).fetch_fulltext([_PMC_PAPER], find=["Methods"])
    assert sent == [
        (
            "web_fetch_many",
            [
                {
                    "dois": [_PMC_PAPER],
                    "find": ["Methods"],
                    "summary": False,
                    "max_chars": 200_000,
                    "timeout": 30,
                }
            ],
        )
    ]


def test_jats_with_its_own_entities_is_refused():
    xml = '<!DOCTYPE article [<!ENTITY a "aaaa">]><article><body>&a;</body></article>'
    assert "refused" in jats_text(xml)["error"]


def test_the_shared_prompt_sends_paper_reading_to_web_fetch_many():
    from openai4s.agent.loop import SYSTEM_PROMPT

    assert "native `web_fetch_many` ONCE with their `dois`" in SYSTEM_PROMPT
