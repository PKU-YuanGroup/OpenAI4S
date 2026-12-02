"""R1-LIT-15: a full text that was cut says where, of how much, in the text.

``web_fetch_many`` / ``host.fetch_fulltext`` cut a paper's text in places
the model could not see:

* with ``summary=false`` the text is cut at ``max_chars`` (20,000 by
  default); the row said only ``text_truncated: True``, and the table showed
  the 20,000 characters with no mark at the end -- a 60,000-character paper
  read as if it stopped a third of the way in;
* ``find`` counted over the first 400,000 characters only
  (``MAX_TEXT_CHARS``), and said nothing: a term further on counted 0, the
  "the paper does not mention X" this tool exists to prevent;
* a page read through ``urls`` arrives cut by ``web_fetch``; the row kept the
  page's total under ``truncated_at`` and the table showed nothing;
* the literature skill's ``fetch_publisher_fulltext`` returned a cut
  publisher text as ``ok`` with no flag.

Each cut now carries ``truncated: True``, ``total_chars`` and
``returned_chars``, and the returned text ends with one sentence saying it
was cut. The article texts are synthetic.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from openai4s.host import fulltext
from openai4s.tools.registry import format_tool_result, get_tool

pytestmark = pytest.mark.stubbed_backend

_DOI = "10.1000/r1lit.long.paper"
_PMCID = "PMC1000001"
_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"


def _jats(paragraphs: list[str]) -> str:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        "<article><front><article-meta><title-group><article-title>A long "
        "synthetic paper</article-title></title-group></article-meta></front>"
        f"<body><sec><title>Results</title>{body}</sec></body></article>"
    )


class _Runtime:
    def __init__(self, xml: str = "", page: dict | None = None) -> None:
        self.xml = xml
        self.page = page or {}

    def fetch_web(self, url: str, **options):
        rest = "https://www.ebi.ac.uk/europepmc/webservices/rest"
        if url.startswith(rest + "/search?"):
            record = {"doi": _DOI, "pmcid": _PMCID, "title": "A long paper."}
            return {"url": url, "json": {"resultList": {"result": [record]}}}
        if url == f"{rest}/{_PMCID}/fullTextXML":
            return {"url": url, "content": self.xml}
        raise AssertionError(f"unexpected request {url}")

    def call_host(self, method: str, spec: dict):
        assert method == "web_fetch"
        return dict(self.page, url=spec["url"])


def _run(runtime, arguments):
    tool = get_tool("web_fetch_many")
    assert tool is not None
    result = tool.execute(runtime, arguments)
    return result, format_tool_result(tool, result)


def _summary(table: str) -> str:
    """The table's summary line ("1 documents: ...")."""

    return next(line for line in table.splitlines() if " documents: " in line)


def test_a_text_cut_at_max_chars_says_so_in_the_row_and_the_text():
    xml = _jats(["Plain sentence number %d of the paper." % i for i in range(1600)])
    result, table = _run(_Runtime(xml), {"dois": [_DOI], "summary": False})
    row = result["results"][0]
    assert row["text_level"] == "full_text"
    total = row["total_chars"]
    assert total > 50_000 and row["chars"] == total
    assert row["truncated"] is True and row["returned_chars"] == 20_000
    assert row["text"].startswith("# A long synthetic paper")
    assert row["text"].rstrip().endswith("]")
    assert f"cut here: 20,000 of {total:,} characters" in row["text"]
    assert f"text cut at 20,000 of {total:,} chars" in table
    assert "1 text(s) cut" in _summary(table)


def test_find_counts_over_the_whole_text():
    filler = ["x" * 999] * 450  # ~450,000 characters before the term
    xml = _jats([*filler, "Here, at last, the authors used phylogenetic analysis."])
    result, _table = _run(_Runtime(xml), {"dois": [_DOI], "find": ["phylogenetic"]})
    row = result["results"][0]
    assert row["chars"] > fulltext.MAX_TEXT_CHARS
    assert row["matches"]["phylogenetic"]["count"] == 1


def test_a_page_cut_by_web_fetch_says_so():
    page = {
        "content": "# A long page\n\n" + "y" * 399_985,
        "truncated": True,
        "total_chars": 1_234_567,
        "content_type": "text/html",
    }
    result, table = _run(
        _Runtime(page=page),
        {"urls": ["https://example.org/paper"], "summary": False, "max_chars": 1000},
    )
    row = result["results"][0]
    assert row["truncated"] is True
    assert row["total_chars"] == 1_234_567
    assert row["returned_chars"] == 1000
    assert "truncated_at" not in row
    assert "cut here: 1,000 of 1,234,567 characters" in row["text"]
    assert "text cut at 1,000 of 1,234,567 chars" in table


def test_an_uncut_text_has_no_flag():
    xml = _jats(["A short paper."])
    result, table = _run(_Runtime(xml), {"dois": [_DOI], "summary": False})
    row = result["results"][0]
    assert "truncated" not in row and "returned_chars" not in row
    assert "cut here" not in row["text"]
    assert "cut" not in _summary(table)


def test_the_skill_says_a_publisher_text_was_cut():
    spec = importlib.util.spec_from_file_location("lr_r1_lit_15", _KERNEL)
    assert spec is not None and spec.loader is not None
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)

    class _Host:
        def web_fetch(self, url, **options):
            return {
                "url": url,
                "content": "Full text " * 100,
                "truncated": True,
                "total_chars": 5_000_000,
                "content_type": "text/plain",
            }

    lr.lr_sdk = lambda: _Host()
    answer = lr.fetch_publisher_fulltext("10.1016/j.example.2020.01.001")
    assert answer["ok"] is True
    assert answer["truncated"] is True
    assert answer["total_chars"] == 5_000_000
    assert answer["returned_chars"] == 1000
    assert "cut here: 1,000 of 5,000,000 characters" in answer["text"]
