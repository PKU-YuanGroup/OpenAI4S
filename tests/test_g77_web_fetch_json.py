"""G-77: ``web_fetch`` no longer pretty-prints JSON and then cuts it.

The body was loaded, re-indented and only then cut at ``max_chars`` (20,000 by
default), so a mid-size API answer came back as the start of a document that
no longer parsed. One task met a KeyError (the structure was unknown) and then
a JSONDecodeError (the text was cut) -- two wasted cells.
"""

from __future__ import annotations

import json

import pytest

from openai4s import webtools
from openai4s.tools.registry import get_tool


def _serve(monkeypatch, body: bytes, ctype: str = "application/json") -> None:
    monkeypatch.setattr(
        webtools, "_http_get", lambda url, **_kw: (body, url, ctype), raising=True
    )


def _records(count: int) -> dict:
    return {
        "results": [
            {"doi": f"10.1000/x{i}", "title": "A title " * 4, "year": 2000 + i % 25}
            for i in range(count)
        ]
    }


@pytest.mark.stubbed_backend
def test_a_json_body_comes_back_parsed_whole_and_the_text_is_not_reindented(
    monkeypatch,
):
    payload = _records(400)
    body = json.dumps(payload, separators=(",", ":")).encode()
    assert len(body) > 20_000
    _serve(monkeypatch, body)

    result = webtools.web_fetch("https://api.example.test/works", fmt="json")

    assert result["json"] == payload
    assert "json_error" not in result
    # The text view is the body as sent, cut at max_chars, and says so.
    assert result["content"] == body.decode()[:20_000]
    assert "\n  " not in result["content"]
    assert result["truncated"] is True
    assert result["total_chars"] == len(body)
    assert result["next_offset"] == 20_000
    assert "offset=20000" in result["note"]
    assert "already parsed under `json`" in result["note"]


@pytest.mark.stubbed_backend
def test_a_json_content_type_is_parsed_without_asking(monkeypatch):
    _serve(monkeypatch, b'{"count": 3}', ctype="application/json; charset=utf-8")
    result = webtools.web_fetch("https://api.example.test/count")
    assert result["json"] == {"count": 3}
    assert result["content"] == '{"count": 3}'


@pytest.mark.stubbed_backend
def test_an_oversized_or_invalid_body_says_why_it_was_not_parsed(monkeypatch):
    big = b'{"x": "' + b"a" * (webtools.MAX_JSON_BYTES + 1) + b'"}'
    _serve(monkeypatch, big)
    over = webtools.web_fetch("https://api.example.test/big", fmt="json")
    assert "json" not in over
    assert f"{webtools.MAX_JSON_BYTES:,}-byte limit" in over["json_error"]
    assert "offset=" in over["json_error"]
    assert "web_download" in over["json_error"]

    _serve(monkeypatch, b'{"cut": [1, 2')
    bad = webtools.web_fetch("https://api.example.test/bad", fmt="json")
    assert "json" not in bad
    assert bad["json_error"].startswith("the body is not valid JSON")
    assert bad["content"] == '{"cut": [1, 2'


@pytest.mark.stubbed_backend
def test_html_keeps_its_window_and_gets_no_json_key(monkeypatch):
    _serve(monkeypatch, b"<html><body><p>Hello</p></body></html>", "text/html")
    result = webtools.web_fetch("https://example.test/page")
    assert "json" not in result and "json_error" not in result
    assert "Hello" in result["content"]


def test_the_native_tool_shows_why_a_body_was_not_parsed():
    tool = get_tool("web_fetch")
    assert tool is not None
    rendered = tool.render_observation(
        {
            "url": "https://api.example.test/bad",
            "content_type": "application/json",
            "content": '{"cut": [1, 2',
            "truncated": False,
            "total_chars": 13,
            "json_error": "the body is not valid JSON (Expecting ',')",
        }
    )
    assert rendered is not None
    assert "[json_error] the body is not valid JSON" in rendered


def test_the_native_tool_points_a_cut_json_page_at_the_parsed_value():
    tool = get_tool("web_fetch")
    assert tool is not None
    content = "x" * (tool.output_limit + 500)
    rendered = tool.render_observation(
        {
            "url": "https://api.example.test/works",
            "content_type": "application/json",
            "content": content,
            "truncated": True,
            "total_chars": len(content) * 3,
            "next_offset": len(content),
            "json": {"results": []},
            "raw_bytes": len(content) * 3,
        }
    )
    assert rendered is not None
    assert 'already parsed under result["json"]' in rendered
    assert len(rendered) <= tool.output_limit
