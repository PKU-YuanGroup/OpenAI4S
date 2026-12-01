"""G-96: an optional contact email, sent only to scholarly APIs that ask for one.

NCBI E-utilities (``email`` + ``tool``), Crossref and OpenAlex (``mailto``)
and Europe PMC REST (``email``) get it, added on the wire only. Every other
destination -- a look-alike host, a child host, another path, plain HTTP --
gets nothing, and the address never reaches the transcript: not in the final
URL the agent sees, not in a failure's message.
"""

from __future__ import annotations

import io
import sys

import pytest

from openai4s import egress, network_prefs, webtools
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.store import get_store

EMAIL = "pi.lab@example.org"


@pytest.fixture
def store(tmp_path):
    st = get_store(Config(data_dir=tmp_path).db_path)
    egress.attach_settings_store(st)
    yield st
    egress.attach_settings_store(None)


@pytest.mark.parametrize(
    "url, added",
    [
        (
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=gds&term=x",
            {"email": EMAIL, "tool": "openai4s"},
        ),
        ("https://api.crossref.org/works?query=crispr", {"mailto": EMAIL}),
        ("https://api.openalex.org/works?search=crispr", {"mailto": EMAIL}),
        (
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=x",
            {"email": EMAIL},
        ),
        ("https://API.CROSSREF.ORG:443/works", {"mailto": EMAIL}),
    ],
)
def test_each_scholarly_api_gets_the_address_its_own_way(url, added):
    import urllib.parse

    wired = network_prefs.with_contact(url, EMAIL)
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(wired).query))
    for name, value in added.items():
        assert query[name] == value
    assert network_prefs.strip_contact(wired, EMAIL) == network_prefs.strip_contact(
        url, EMAIL
    )
    assert EMAIL not in network_prefs.strip_contact(wired, EMAIL)


@pytest.mark.parametrize(
    "url",
    [
        # look-alike and child hosts
        "https://api.crossref.org.evil.example/works",
        "https://evilapi.crossref.org/works",
        "https://x.api.openalex.org/works",
        "https://eutils.ncbi.nlm.nih.gov.attacker.example/entrez/eutils/esearch.fcgi",
        "https://ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        # the right host, another path
        "https://eutils.ncbi.nlm.nih.gov/other",
        "https://www.ebi.ac.uk/ena/browser/api/xml/x",
        # not HTTPS, another port, credentials
        "http://api.crossref.org/works",
        "https://api.crossref.org:8443/works",
        "https://user@api.crossref.org/works",
        # everything else
        "https://example.org/?mailto=",
        "https://pubmed.ncbi.nlm.nih.gov/123/",
        "not a url",
    ],
)
def test_nothing_else_ever_gets_it(url):
    assert network_prefs.with_contact(url, EMAIL) == url


def test_a_parameter_the_caller_set_stands_and_no_email_means_no_change():
    own = "https://api.crossref.org/works?mailto=someone@else.example"
    assert network_prefs.with_contact(own, EMAIL) == own
    url = "https://api.openalex.org/works"
    assert network_prefs.with_contact(url, "") == url


@pytest.mark.parametrize(
    "value",
    ["not-an-email", "a@b", "a b@example.org", "a@example..org", "x" * 300, 5],
)
def test_an_address_that_is_not_one_is_refused(value):
    with pytest.raises(network_prefs.NetworkPrefError) as refused:
        network_prefs.validate_email(value)
    assert refused.value.code == "invalid_contact_email"


def test_the_stored_address_is_read_and_a_bad_one_ignored(store):
    assert network_prefs.contact_email() == ""
    network_prefs.update(store, {"contact_email": f"  {EMAIL} "})
    assert network_prefs.contact_email() == EMAIL
    store.set_setting(network_prefs.CONTACT_EMAIL, "junk")
    assert network_prefs.contact_email() == ""


class _Response(io.BytesIO):
    def __init__(self, url: str, body: bytes = b'{"ok": true}'):
        super().__init__(body)
        self._url = url
        self.headers = {"Content-Type": "application/json"}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def wire(monkeypatch):
    """The URL each request went out with, through the stdlib branch."""

    monkeypatch.setitem(sys.modules, "requests", None)
    monkeypatch.setattr(egress, "check_url", lambda url: None)
    monkeypatch.setattr(webtools, "_guard_url", lambda url: None)
    sent: list[str] = []
    failure: list[BaseException] = []

    class _Opener:
        def open(self, req, timeout=None):
            sent.append(req.full_url)
            if failure:
                raise failure[0]
            return _Response(req.full_url)

    monkeypatch.setattr(webtools, "_no_redirect_opener", lambda: _Opener())
    return sent, failure


@pytest.mark.stubbed_backend
def test_web_fetch_sends_it_on_the_wire_and_hands_back_a_clean_url(store, wire):
    sent, _failure = wire
    network_prefs.update(store, {"contact_email": EMAIL})
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=gds&term=x"
    result = webtools.web_fetch(url, fmt="json")
    assert "email=pi.lab%40example.org" in sent[0] and "tool=openai4s" in sent[0]
    assert EMAIL not in result["url"] and "pi.lab%40" not in result["url"]
    assert "db=gds" in result["url"]

    webtools.web_fetch("https://example.org/data.json", fmt="json")
    assert sent[1] == "https://example.org/data.json"


@pytest.mark.stubbed_backend
def test_a_failure_message_never_quotes_it(store, wire):
    sent, failure = wire
    network_prefs.update(store, {"contact_email": EMAIL})
    failure.append(
        RuntimeError(
            "Max retries exceeded with url: /works?query=x&mailto=pi.lab%40example.org "
            f"({EMAIL})"
        )
    )
    with pytest.raises(RuntimeError) as raised:
        webtools.web_fetch("https://api.crossref.org/works?query=x", fmt="json")
    assert "mailto=pi.lab%40example.org" in sent[0]
    message = str(raised.value)
    assert EMAIL not in message and "pi.lab%40example.org" not in message
    assert "<contact email>" in message


@pytest.mark.stubbed_backend
def test_without_an_address_nothing_is_added(store, wire):
    sent, _failure = wire
    url = "https://api.openalex.org/works?search=x"
    webtools.web_fetch(url, fmt="json")
    assert sent == [url]


def _handler(tmp_path):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    return runner, object.__new__(gateway_mod.make_handler(config, hub, runner))


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def test_the_route_saves_it_and_says_where_it_goes(tmp_path):
    runner, handler = _handler(tmp_path)
    code, body = _call(handler, "GET", "/network/settings")
    assert body["contact"] == {
        "email": "",
        "recipients": [
            "eutils.ncbi.nlm.nih.gov",
            "api.crossref.org",
            "api.openalex.org",
            "www.ebi.ac.uk",
        ],
    }
    code, body = _call(
        handler, "PUT", "/network/settings", body={"contact_email": EMAIL}
    )
    assert code == 200 and body["contact"]["email"] == EMAIL
    with pytest.raises(GatewayError) as refused:
        _call(handler, "PUT", "/network/settings", body={"contact_email": "nope"})
    assert refused.value.code == 400
    assert refused.value.error_code == "invalid_contact_email"
    assert runner.store.get_setting(network_prefs.CONTACT_EMAIL) == EMAIL
