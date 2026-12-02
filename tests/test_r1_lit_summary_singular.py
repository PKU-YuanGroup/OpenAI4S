"""R1-LIT-20: one DOI or one document reads in the singular in the summary.

The first line of a one-DOI ``verify_dois`` table read "1 DOIs: 1
registered, ...", and a one-page ``web_fetch_many`` table "1 documents: 0
full text, 0 abstract only, 1 web pages, ...". The step titles (R1-LIT-14)
and the host's ``note`` were already singular; the table the model reads
was not.
"""

from __future__ import annotations

import copy

import pytest

from openai4s.host.literature import verify_dois
from openai4s.tools.literature import VerifyDoisTool
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import CROSSREF_BATCH

pytestmark = pytest.mark.stubbed_backend

_LECUN = "10.1038/nature14539"
_WAKEFIELD = "10.1016/s0140-6736(97)11096-0"


def _fetch(url: str, **options):
    if url.startswith("https://api.crossref.org/works?filter="):
        return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
    raise AssertionError(f"unexpected request {url}")


@pytest.mark.parametrize(
    ("dois", "start"),
    [([_LECUN], "1 DOI: 1 registered"), ([_LECUN, _WAKEFIELD], "2 DOIs: 2 ")],
)
def test_the_verify_dois_summary_counts_in_the_right_number(dois, start):
    table = VerifyDoisTool().render_observation(verify_dois(dois, fetch=_fetch))
    assert table.splitlines()[0].startswith(start)


class _Runtime:
    def call_host(self, method: str, spec: dict):
        assert method == "web_fetch"
        return {"url": spec["url"], "content": "# A page\n\nSome text."}


@pytest.mark.parametrize(
    ("urls", "start"),
    [
        (
            ["https://example.org/a"],
            "1 document: 0 full text, 0 abstract only, 1 web page, ",
        ),
        (["https://example.org/a", "https://example.org/b"], "2 documents: "),
    ],
)
def test_the_web_fetch_many_summary_counts_in_the_right_number(urls, start):
    tool = get_tool("web_fetch_many")
    assert tool is not None
    table = format_tool_result(tool, tool.execute(_Runtime(), {"urls": urls}))
    assert f"\n{start}" in table
