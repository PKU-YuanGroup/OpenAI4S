"""H-69: a JSON answer read through the native ``web_fetch`` is narrowed.

Eighteen Crossref reads in one literature task each came back as ~20,000
characters of raw JSON (``max_chars`` default, no field selection), over
300,000 characters for a few fields per DOI. A JSON answer now shows its
structure and first items, and ``fields`` returns exactly the paths asked for.
"""

from __future__ import annotations

import json

import pytest

from openai4s import webtools
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import CROSSREF_BATCH, CROSSREF_WORK

pytestmark = pytest.mark.stubbed_backend


class _Runtime:
    """Serves one recorded body through the real ``webtools.web_fetch``."""

    def __init__(self, monkeypatch, payload: dict) -> None:
        self.body = json.dumps(payload).encode()
        monkeypatch.setattr(
            webtools,
            "_http_get",
            lambda url, **_kw: (self.body, url, "application/json"),
        )

    def fetch_web(self, url: str, **options):
        return webtools.web_fetch(url, **options)


def _observe(runtime, arguments: dict) -> tuple[dict, str]:
    tool = get_tool("web_fetch")
    assert tool is not None
    assert tool.validation_error(arguments) is None
    result = tool.execute(runtime, arguments)
    return result, format_tool_result(tool, result)


def test_a_large_json_answer_shows_its_structure_not_20000_raw_chars(monkeypatch):
    runtime = _Runtime(monkeypatch, CROSSREF_WORK)
    assert len(runtime.body) > 10_000

    result, text = _observe(
        runtime,
        {"url": "https://api.crossref.org/works/10.1016/S0140-6736(97)11096-0"},
    )

    # The whole parsed value is still there for a cell; the model reads less.
    assert result["json"] == CROSSREF_WORK
    assert len(text) < 6_000
    assert '"updated-by"' in text and '"container-title"' in text
    assert "more of 26 items" in text  # the reference list, sampled
    assert "fields=" in text  # says how to get the values


def test_fields_return_exactly_the_paths_asked_for(monkeypatch):
    runtime = _Runtime(monkeypatch, CROSSREF_BATCH)
    result, text = _observe(
        runtime,
        {
            "url": "https://api.crossref.org/works?filter=doi:x",
            "fields": [
                "message.items[].DOI",
                "message.items[].container-title[0]",
                "message.items[0].updated-by",
                "message.nope",
            ],
        },
    )

    fields = result["fields"]
    assert fields["message.items[].DOI"] == [
        "10.1038/nature14539",
        "10.1016/s0140-6736(10)60175-4",
        "10.1016/s0140-6736(97)11096-0",
    ]
    assert fields["message.items[].container-title[0]"] == [
        "Nature",
        "The Lancet",
        "The Lancet",
    ]
    # An item without the key is None, not a failed call.
    assert "error" in fields["message.nope"]
    assert "items" in fields["message.nope"]["error"]  # names what exists
    assert "10.1016/s0140-6736(10)60175-4" in text
    assert len(text) < 2_000


def test_paging_or_a_text_view_keeps_the_raw_body(monkeypatch):
    runtime = _Runtime(monkeypatch, CROSSREF_WORK)
    result, text = _observe(
        runtime,
        {"url": "https://api.crossref.org/works/x", "format": "text"},
    )
    assert "outline" not in result and "fields" not in result
    assert text.startswith('[Tool: web_fetch]\n{"status": "ok"')


def test_a_small_json_answer_is_shown_whole(monkeypatch):
    runtime = _Runtime(monkeypatch, {"status": "ok", "count": 3})
    result, text = _observe(runtime, {"url": "https://api.example.test/count"})
    assert "outline" not in result
    assert '"count": 3' in text
