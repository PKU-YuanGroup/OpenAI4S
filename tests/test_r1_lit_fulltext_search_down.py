"""R1-LIT-3: a failed Europe PMC search is not "not in Europe PMC".

``web_fetch_many`` (and ``host.fetch_fulltext``) map every DOI to its
Europe PMC record with one search. When that search failed (Europe PMC
answered HTTP 500/503 for hours on 2026-12-02), every row that is not a
preprint said "tried not in Europe PMC (no open-access copy found)" -- a
finding about the paper -- and the error itself sat in ``search_error``,
which the model's table never showed.
"""

from __future__ import annotations

import pytest

from openai4s.host.fulltext import fetch_documents
from openai4s.tools.registry import format_tool_result, get_tool

pytestmark = pytest.mark.stubbed_backend

_DOI = "10.1038/s41586-020-2012-7"


def _fetch(url: str, **_options):
    if "/europepmc/webservices/rest/search?" in url:
        raise RuntimeError("HTTP Error 503: Service Unavailable")
    raise AssertionError(f"unexpected request {url}")


def test_a_failed_search_is_said_not_read_as_an_absent_paper():
    result = fetch_documents([_DOI], fetch=_fetch)
    row = result["results"][0]
    assert row["text_level"] == "none"
    assert not any("not in Europe PMC" in step for step in row["tried"])
    assert any("503" in step for step in row["tried"])

    tool = get_tool("web_fetch_many")
    assert tool is not None
    text = format_tool_result(tool, result)
    assert "not in Europe PMC" not in text
    assert "Europe PMC search: RuntimeError: HTTP Error 503" in text
