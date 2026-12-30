"""SearchApi search in openai4s.webtools: offline, with the opener stubbed."""

import io
import json
import sys
import threading
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import pytest

from openai4s import webtools

_HOST = "www.searchapi.io"
_KEY = "sa-live-secret"
_IMAGE = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg"
_GOTO = "https://www.google.com/goto?url=CAES"


def _reply(**fields):
    return json.dumps(
        {"search_metadata": {"id": "s1", "status": "Success"}, **fields}
    ).encode()


_ROWS = [
    {
        "position": 1,
        "title": "Hit A",
        "link": "https://sa-hit.example/a",
        "domain": "sa-hit.example",
        "snippet": "  " + "x" * 700,
        "favicon": _IMAGE,
        "thumbnail": _IMAGE,
    },
    {
        "title": "Redirected",
        "link": _GOTO + "1",
        "domain": "publisher.example",
        "snippet": "b",
        "favicon": _IMAGE,
    },
    {"title": "Unnamed site", "link": _GOTO + "2"},
    {"title": "no link"},
    {"title": "not http", "link": _IMAGE},
    {"title": 7, "link": "https://sa-hit.example/c", "snippet": ["not", "text"]},
    "not a row",
]


class _Resp(io.BytesIO):
    headers: dict = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def geturl(self):
        return f"https://{_HOST}/api/v1/search"


@pytest.fixture
def opener(monkeypatch):
    """The no-redirect opener on the stdlib path, stubbed; records each
    request and replays ``answers`` (bytes, an exception, or a function of the
    request) in order. A key is set; a test that needs none removes it."""
    from openai4s import egress

    monkeypatch.setenv("SEARCHAPI_API_KEY", _KEY)
    monkeypatch.setitem(sys.modules, "requests", None)
    calls = {"requests": [], "answers": []}
    monkeypatch.setattr(egress, "check_url", lambda url: None)
    monkeypatch.setattr(egress, "check_redirect_hop", lambda url, decided: None)
    monkeypatch.setattr(webtools, "_guard_url", lambda url: None)
    monkeypatch.setattr(webtools._throttle, "wait", lambda url: None)
    monkeypatch.setattr(webtools._throttle, "sleep", lambda seconds: None)

    class _Opener:
        def open(self, req, timeout=None):
            calls["requests"].append(req)
            answer = calls["answers"].pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return _Resp(answer(req) if callable(answer) else answer)

    monkeypatch.setattr(webtools, "_no_redirect_opener", lambda: _Opener())
    return calls


@pytest.fixture
def next_engine(monkeypatch):
    """The keyless chain behind SearchApi, stubbed to find nothing."""
    asked = []
    monkeypatch.setattr(
        webtools,
        "_builtin_search",
        lambda q, n, d: (asked.append(q), ([], "", None))[1],
    )
    return asked


def _refusal(code, headers=None):
    body = io.BytesIO(json.dumps({"error": f"refused {_KEY}"}).encode())
    return urllib.error.HTTPError(
        f"https://{_HOST}/", code, "refused", headers or {}, body
    )


def test_searchapi_gets_with_the_key_bound_to_its_host_and_maps_results(
    monkeypatch, opener
):
    monkeypatch.setenv("SEARCHAPI_API_KEY", f" {_KEY} ")
    opener["answers"].append(_reply(organic_results=_ROWS))
    out = webtools._searchapi_search("CRISPR base editing", 8, 5.0)
    req = opener["requests"][0]
    parts = urllib.parse.urlsplit(req.full_url)
    assert (parts.hostname, parts.path) == (_HOST, "/api/v1/search")
    assert urllib.parse.parse_qs(parts.query) == {
        "engine": ["google"],
        "q": ["CRISPR base editing"],
    }
    assert req.get_method() == "GET"
    assert req.get_header("Authorization") == f"Bearer {_KEY}"
    assert out == [
        {"title": "Hit A", "url": "https://sa-hit.example/a", "snippet": "x" * 500},
        # A redirect link stays as it came; the title names the site behind it.
        {
            "title": "Redirected (publisher.example)",
            "url": _GOTO + "1",
            "snippet": "b",
        },
        {"title": "Unnamed site", "url": _GOTO + "2", "snippet": ""},
        {
            "title": "https://sa-hit.example/c",
            "url": "https://sa-hit.example/c",
            "snippet": "",
        },
    ]
    opener["answers"].append(_reply(organic_results=_ROWS))
    assert len(webtools._searchapi_search("q", 1, 5.0)) == 1


def test_web_search_answers_from_searchapi_without_its_inline_images(opener):
    reply = _reply(organic_results=_ROWS, knowledge_graph={"image": _IMAGE})
    assert b"data:image" in reply
    opener["answers"].append(reply)
    out = webtools.web_search("CRISPR base editing", engines=("searchapi", "builtin"))
    assert out["source"] == "searchapi"
    # Two redirect links differ only in their query, so neither is a duplicate.
    assert out["count"] == 4
    assert "data:image" not in json.dumps(out)
    assert "base64" not in json.dumps(out)


def test_searchapi_without_a_key_sends_nothing(monkeypatch, opener):
    monkeypatch.delenv("SEARCHAPI_API_KEY")
    assert webtools._searchapi_search("q", 5, 5.0) == []
    out = webtools.web_search("q", engines=("searchapi",))
    assert out["count"] == 0
    assert opener["requests"] == []
    assert "(none reached)" in out["note"]


@pytest.mark.parametrize(
    "reply",
    [
        _reply(error="Google didn't return any results."),
        _reply(organic_results=[]),
        _reply(),
    ],
)
def test_a_search_that_finds_nothing_is_not_a_failure(opener, next_engine, reply):
    opener["answers"].append(reply)
    out = webtools.web_search("q", engines=("searchapi", "builtin"))
    assert next_engine == ["q"]
    assert out["count"] == 0
    assert "Failed" not in out["note"]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (_refusal(401), "HTTP 401: API key rejected"),
        (_refusal(429, {"Retry-After": "60"}), "HTTP 429: rate limited"),
        (_refusal(500), "HTTP 500"),
        (TimeoutError("timed out"), "timed out"),
        (b"<html>", "a reply that is not JSON"),
        (b"[]", "the search failed"),
        (b'{"organic_results": []}', "the search failed"),
        (_reply(error=f"quoted {_KEY}", organic_results=_ROWS), "the search failed"),
        (
            json.dumps(
                {
                    "search_metadata": {"status": "Error"},
                    "error": "Google didn't return any results.",
                }
            ).encode(),
            "the search failed",
        ),
        (_reply(organic_results={"a": 1}), "no results list"),
        (_reply(organic_results=[{"title": "no link"}]), "no usable result"),
    ],
)
def test_a_failure_is_named_in_the_note_and_the_next_engine_runs(
    opener, next_engine, answer, said
):
    opener["answers"].append(answer)
    out = webtools.web_search("q", engines=("searchapi", "builtin"))
    assert next_engine == ["q"]
    assert out["note"].count("SearchApi: ") == 1
    assert said in out["note"].split("SearchApi: ", 1)[1]
    assert _KEY not in out["note"]


def test_a_redirect_is_not_followed(opener, next_engine):
    opener["answers"].append(_refusal(302, {"Location": "https://elsewhere.example/"}))
    out = webtools.web_search("q", engines=("searchapi", "builtin"))
    assert len(opener["requests"]) == 1
    assert "SearchApi: too many redirects" in out["note"]


@pytest.mark.parametrize("bad", ["sa-0123\nABCDEF", "sa-0123 ABCDEF", "sa-0123éABCDEF"])
def test_a_key_that_cannot_be_a_header_sends_nothing(
    monkeypatch, opener, next_engine, bad
):
    monkeypatch.setenv("SEARCHAPI_API_KEY", bad)
    out = webtools.web_search("q", engines=("searchapi", "builtin"))
    assert "SearchApi: SEARCHAPI_API_KEY contains" in out["note"]
    assert "sa-0123" not in out["note"] and "ABCDEF" not in out["note"]
    assert opener["requests"] == []


def test_two_searches_at_once_keep_their_own_results(opener):
    both_in_flight = threading.Barrier(2, timeout=5)

    def answer(req):
        both_in_flight.wait()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["q"][0]
        assert req.get_header("Authorization") == f"Bearer {_KEY}"
        return _reply(
            organic_results=[
                {"title": query, "link": f"https://sa-hit.example/{query}"}
            ]
        )

    opener["answers"] += [answer, answer]
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(
            lambda q: webtools.web_search(q, engines=("searchapi",)), ["one", "two"]
        )
    assert [r["title"] for r in first["results"]] == ["one"]
    assert [r["title"] for r in second["results"]] == ["two"]


def test_searchapi_is_an_exact_egress_host_and_opt_in(monkeypatch):
    from openai4s import egress

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    assert egress.domain_allowed(_HOST)
    assert not egress.domain_allowed("child." + _HOST)
    assert not egress.domain_allowed("searchapi.io")
    assert "searchapi" not in webtools.SEARCH_ENGINES
    assert "searchapi" in webtools.AVAILABLE_SEARCH_ENGINES
    assert webtools._engine_hosts("searchapi") == (_HOST,)
    monkeypatch.delenv("SEARCHAPI_API_KEY", raising=False)
    assert webtools._engines_within(("searchapi",), (_HOST,))[0] == []
    monkeypatch.setenv("SEARCHAPI_API_KEY", _KEY)
    assert webtools._engines_within(("searchapi",), (_HOST,)) == (
        ["searchapi"],
        ["searchapi"],
    )
