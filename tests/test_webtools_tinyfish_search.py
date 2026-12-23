"""TinyFish search in openai4s.webtools: offline, with the opener stubbed."""

import io
import json
import sys
import urllib.error
import urllib.parse

import pytest

from openai4s import webtools

_HOST = "api.search.tinyfish.ai"
_JSON = json.dumps(
    {
        "query": "q",
        "results": [
            {
                "title": "Hit A",
                "url": "https://tf-hit.example/a",
                "snippet": "  " + "x" * 700,
            },
            {"title": "", "url": "https://tf-hit.example/b", "snippet": "b"},
            {"title": "no url"},
            {"title": "not http", "url": "javascript:alert(1)"},
            {"title": 7, "url": "https://tf-hit.example/c", "snippet": ["not", "text"]},
            "not a row",
        ],
    }
)


class _Resp(io.BytesIO):
    headers: dict = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def geturl(self):
        return "https://api.search.tinyfish.ai/"


@pytest.fixture
def opener(monkeypatch):
    """The no-redirect opener on the stdlib path, stubbed; records each
    request and replays ``answers`` (bytes, or an exception) in order."""
    from openai4s import egress

    monkeypatch.setitem(sys.modules, "requests", None)
    calls = {"requests": [], "answers": []}
    monkeypatch.setattr(egress, "check_url", lambda url: None)
    monkeypatch.setattr(egress, "check_redirect_hop", lambda url, decided: None)
    monkeypatch.setattr(webtools, "_guard_url", lambda url: None)

    class _Opener:
        def open(self, req, timeout=None):
            calls["requests"].append(req)
            answer = calls["answers"].pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return _Resp(answer)

    monkeypatch.setattr(webtools, "_no_redirect_opener", lambda: _Opener())
    return calls


def _refusal(code, headers=None):
    return urllib.error.HTTPError(
        f"https://{_HOST}/", code, "refused", headers or {}, io.BytesIO(b"{}")
    )


def _builtin_finds_nothing(monkeypatch):
    monkeypatch.setattr(webtools, "_builtin_search", lambda *_args: ([], "", None))


def test_tinyfish_gets_with_the_key_bound_to_its_host_and_maps_results(
    monkeypatch, opener
):
    monkeypatch.setenv("TINYFISH_API_KEY", " tf-test ")
    opener["answers"].append(_JSON.encode())
    out = webtools._tinyfish_search("CRISPR base editing", 5, 5.0)
    req = opener["requests"][0]
    parts = urllib.parse.urlsplit(req.full_url)
    assert parts.hostname == _HOST
    assert urllib.parse.parse_qs(parts.query) == {"query": ["CRISPR base editing"]}
    assert req.get_method() == "GET"
    assert req.get_header("X-api-key") == "tf-test"
    assert req.get_header("X-tf-client-name") == "OpenAI4S"
    assert out == [
        {"title": "Hit A", "url": "https://tf-hit.example/a", "snippet": "x" * 500},
        {
            "title": "https://tf-hit.example/b",
            "url": "https://tf-hit.example/b",
            "snippet": "b",
        },
        {
            "title": "https://tf-hit.example/c",
            "url": "https://tf-hit.example/c",
            "snippet": "",
        },
    ]
    opener["answers"].append(_JSON.encode())
    assert len(webtools._tinyfish_search("q", 1, 5.0)) == 1


def test_tinyfish_without_a_key_sends_nothing(monkeypatch, opener):
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    assert webtools._tinyfish_search("q", 5, 5.0) == []
    out = webtools.web_search("q", engines=("tinyfish",))
    assert out["count"] == 0
    assert opener["requests"] == []
    assert "(none reached)" in out["note"]


def test_web_search_answers_from_tinyfish_when_it_is_first(monkeypatch, opener):
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-test")
    opener["answers"].append(_JSON.encode())
    out = webtools.web_search("CRISPR base editing", engines=("tinyfish", "builtin"))
    assert out["source"] == "tinyfish"
    assert out["count"] == 3


@pytest.mark.parametrize(
    ("code", "said"),
    [(401, "API key rejected"), (402, "no credits left"), (403, "request refused")],
)
def test_a_refusal_is_named_in_the_note_and_the_next_engine_runs(
    monkeypatch, opener, code, said
):
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-live-secret")
    opener["answers"].append(_refusal(code))
    tried = []
    monkeypatch.setattr(
        webtools,
        "_builtin_search",
        lambda q, n, d: (tried.append(q), ([], "", None))[1],
    )
    out = webtools.web_search("q", engines=("tinyfish", "builtin"))
    assert tried == ["q"]
    assert f"TinyFish: HTTP {code}: {said}" in out["note"]
    assert "tf-live-secret" not in out["note"]


def test_a_redirect_is_not_followed(monkeypatch, opener):
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-live-secret")
    opener["answers"].append(_refusal(302, {"Location": "https://elsewhere.example/"}))
    _builtin_finds_nothing(monkeypatch)
    out = webtools.web_search("q", engines=("tinyfish", "builtin"))
    assert len(opener["requests"]) == 1
    assert "TinyFish: too many redirects" in out["note"]


def test_a_key_with_a_line_break_or_a_long_query_sends_nothing(monkeypatch, opener):
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-live-0123\nABCDEF")
    _builtin_finds_nothing(monkeypatch)
    out = webtools.web_search("q", engines=("tinyfish", "builtin"))
    assert "TinyFish: TINYFISH_API_KEY contains a line break" in out["note"]
    assert "tf-live-0123" not in out["note"] and "ABCDEF" not in out["note"]
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-test")
    out = webtools.web_search("x" * 2001, engines=("tinyfish", "builtin"))
    assert "TinyFish: query longer than 2000 characters" in out["note"]
    assert opener["requests"] == []


def test_a_reply_without_results_is_a_failure(monkeypatch, opener):
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-test")
    opener["answers"].append(b'{"error": {"code": "x", "message": "y"}}')
    with pytest.raises(ValueError, match="no results list"):
        webtools._tinyfish_search("q", 5, 5.0)


def test_tinyfish_is_an_exact_egress_host_and_opt_in(monkeypatch):
    from openai4s import egress

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    assert egress.domain_allowed(_HOST)
    assert not egress.domain_allowed("child." + _HOST)
    assert not egress.domain_allowed("tinyfish.ai")
    assert "tinyfish" not in webtools.SEARCH_ENGINES
    assert "tinyfish" in webtools.AVAILABLE_SEARCH_ENGINES
    assert webtools._engine_hosts("tinyfish") == (_HOST,)
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    assert webtools._engines_within(("tinyfish",), (_HOST,))[0] == []
    monkeypatch.setenv("TINYFISH_API_KEY", "tf-test")
    assert webtools._engines_within(("tinyfish",), (_HOST,)) == (
        ["tinyfish"],
        ["tinyfish"],
    )
