"""G-134: many items are checked in one cell, not one round trip each.

One task verified its references with thirty-odd native ``web_fetch`` calls
and twenty-odd cells, one item at a time. The prompt now says to loop in one
cell, and ``host.web_fetch_many`` fetches several URLs in one call -- each as
an ordinary ``host.web_fetch``, so each keeps its permission and egress checks.
"""

from __future__ import annotations

import pytest

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.sdk.host import _Host, decode_args
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def _host(answer):
    calls: list[tuple[str, list]] = []

    def host_call(method, args):
        decoded = decode_args(args)
        calls.append((method, decoded))
        return answer(method, decoded[0])

    return _Host(host_call), calls


def test_each_url_is_one_ordinary_web_fetch_in_order():
    def answer(method, spec):
        if spec["url"].endswith("/missing"):
            raise RuntimeError("host.web_fetch error: HTTP Error 404: Not Found")
        return {"url": spec["url"], "content": "ok", "json": {"doi": spec["url"]}}

    host, calls = _host(answer)
    urls = [
        "https://api.crossref.org/works/10.1000/a",
        "https://api.crossref.org/works/missing",
        "https://api.crossref.org/works/10.1000/b",
    ]
    results = host.web_fetch_many(urls, format="json", timeout=10)

    assert [method for method, _ in calls] == ["web_fetch"] * 3
    assert [spec[0]["url"] for _, spec in calls] == urls
    assert all(spec[0]["format"] == "json" for _, spec in calls)
    assert [entry["requested_url"] for entry in results] == urls
    assert results[0]["json"] == {"doi": urls[0]}
    assert results[1] == {
        "requested_url": urls[1],
        "error": "host.web_fetch error: HTTP Error 404: Not Found",
    }
    assert results[2]["content"] == "ok"


def test_an_interrupt_or_a_lost_channel_still_stops_the_cell():
    def interrupted(method, spec):
        raise KeyboardInterrupt

    host, _ = _host(interrupted)
    with pytest.raises(KeyboardInterrupt):
        host.web_fetch_many(["https://example.test/a"])

    def closed(method, spec):
        raise RuntimeError("host channel closed during host_call")

    host, _ = _host(closed)
    with pytest.raises(RuntimeError, match="host channel closed"):
        host.web_fetch_many(["https://example.test/a", "https://example.test/b"])


def test_one_call_is_bounded():
    host, calls = _host(lambda method, spec: {"content": ""})
    too_many = [
        f"https://example.test/{i}" for i in range(_Host.WEB_FETCH_MANY_MAX + 1)
    ]
    with pytest.raises(ValueError, match="at most"):
        host.web_fetch_many(too_many)
    assert calls == []


def test_the_prompt_says_to_loop_in_one_cell():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "To check or look up MANY items" in prompt
        assert "do it in ONE python cell with a loop" in prompt
        assert "host.web_fetch_many" in prompt
        assert "Do not spend one native call or one cell per item." in prompt
    assert "`host.web_fetch_many([url, ...])`" in _GATEWAY_PROMPT_EXTRA
