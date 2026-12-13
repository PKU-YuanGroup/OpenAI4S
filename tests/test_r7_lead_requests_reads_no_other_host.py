"""R7-LEAD-5: ``requests`` carries a hop only where every client reads one host.

With the address check opted out (``OPENAI4S_ALLOW_PRIVATE_FETCH=1``) and
``requests`` installed, a hop went out through ``requests``. The network
rules, the approval card and the key a host has saved read the URL the way
urllib dials it; ``requests`` reads it its own way (``requests`` 2.34.2 with
urllib3 2.8.0):

* ``http://good.example\\.evil.example/`` -- urllib3 ends the authority at
  the backslash and dials ``good.example``. The rules were asked about
  ``good.example\\.evil.example``, which a rule for ``*.evil.example``
  answers.
* ``http://fa<sharp s>.example/`` -- ``requests`` encodes the name
  by IDNA 2008 and dials ``xn--fa-hia.example``; the rules read the
  standard library's ``fass.example``, a different registration.
* an escape in the host that is not a letter or a digit stays in the name
  ``requests`` resolves.

Older than this branch. Now ``requests`` is handed a URL only when its
authority is a name or a bracketed address in ASCII with a port in digits;
anything else goes through urllib, which dials the host that was checked.

R9-IDN-1: a first URL whose host is such a name is now written in ASCII, as
the rules read it, before any client is handed it, so the second case no
longer arises there (``test_r9_idn_a_fetch_dials_the_name_the_rules_read``).
It still does for a redirect, whose ``Location`` is not rewritten.

Offline: ``requests`` is a stub, and nothing is resolved or dialled.
"""

from __future__ import annotations

import io
import socket
import sys
import types
import urllib.error

import pytest

from openai4s import egress, webtools

SHARP_S = chr(0xDF)


@pytest.fixture
def opted_out(monkeypatch):
    """The address check opted out, ``requests`` installed, no network."""

    handed: list[tuple[str, dict]] = []
    dialled: list[str] = []

    class Response:
        is_redirect = False
        status_code = 200
        headers = {"Content-Type": "text/plain"}

        def __init__(self, url):
            self.url = url
            self.raw = io.BytesIO(b"from-requests")

        def raise_for_status(self):
            return None

        def close(self):
            return None

    def request(_method, url, **kwargs):
        handed.append((url, dict(kwargs.get("headers") or {})))
        return Response(url)

    def dial(address, *_args, **_kwargs):
        dialled.append(str(address[0]))
        raise ConnectionRefusedError("test: nothing is dialled")

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(request=request))
    monkeypatch.setattr(socket, "create_connection", dial)
    return handed, dialled


@pytest.mark.parametrize(
    "url",
    [
        "http://inner.example/x",
        "HTTP://inner.example/x",
        "https://Inner.Example:8443/x?y=1#z",
        "http://inner.example:/x",
        "http://127.0.0.1:11434/api/tags",
        "http://[::1]:8080/x",
        "http://my_host.example",
        "http://xn--bcher-kva.example/",
    ],
)
def test_a_plain_url_is_carried_by_requests_as_before(opted_out, url):
    handed, dialled = opted_out

    body, _final, _content_type = webtools._http_get(url, timeout=5)

    assert body == b"from-requests"
    assert [sent for sent, _headers in handed] == [url]
    assert dialled == []


@pytest.mark.parametrize(
    "url",
    [
        # An escape `requests` keeps in the name it resolves.
        "http://inner.example%3A8443/x",
        "http://inn%65r.example/x",
        "http://inner%2Eexample/x",
        "http://inner.example:8%30/x",
        "http://[fe80::1%25eth0]:8080/x",
        # Characters only one of the parsers gives a meaning.
        "http://inner.example~/x",
        "http://inner.example!/x",
    ],
)
def test_a_url_clients_read_differently_goes_through_urllib(opted_out, url):
    handed, dialled = opted_out

    with pytest.raises(urllib.error.URLError):
        webtools._http_get(url, timeout=5)

    assert handed == []
    # urllib was about to dial the host the rules were asked about.
    assert dialled == [webtools._dialled_host(url)]
    assert egress.reads_as(url, dialled[0])


@pytest.mark.parametrize(
    "url",
    ["http://good.example\\.evil.example/x", "http://good.example\\evil.example/x"],
)
def test_a_url_with_a_backslash_in_its_authority_is_not_requested(opted_out, url):
    """urllib3 (and every WHATWG client) ends the authority at the backslash
    and dials ``good.example``; urllib and the rules read the whole name.
    Such a URL is now refused before any client is handed it."""

    handed, dialled = opted_out

    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(url, timeout=5)

    assert handed == [] and dialled == []


def _redirecting(monkeypatch, handed, location):
    """``requests`` answering its first call with a redirect to ``location``."""

    class Redirect:
        is_redirect = True
        status_code = 302
        headers = {"Location": location}

        def close(self):
            return None

    class Final:
        is_redirect = False
        status_code = 200
        headers = {"Content-Type": "text/plain"}

        def __init__(self, url):
            self.url = url
            self.raw = io.BytesIO(b"from-requests")

        def raise_for_status(self):
            return None

        def close(self):
            return None

    def request(_method, url, **kwargs):
        handed.append((url, dict(kwargs.get("headers") or {})))
        return Redirect() if len(handed) == 1 else Final(url)

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(request=request))


@pytest.mark.parametrize(
    "location",
    [
        "http://inner.example%3A8443/y",
        "http://inn%65r.example/y",
        "http://[fe80::1%25eth0]:8080/y",
        "http://inner.example~/y",
    ],
)
def test_a_redirect_to_such_a_url_goes_through_urllib_too(
    opted_out, monkeypatch, location
):
    """R8-REV-6: each hop is judged, not the URL the fetch began with.

    The first URL is one every client reads alike and ``requests`` carries
    it. With the first URL asked about again at the second hop, ``requests``
    was handed the redirect's target as well, and no test failed.
    """

    handed, dialled = opted_out
    first = "http://inner.example/x"
    _redirecting(monkeypatch, handed, location)

    with pytest.raises(urllib.error.URLError):
        webtools._http_get(first, timeout=5)

    assert [sent for sent, _headers in handed] == [first]
    target = webtools._redirect_target(first, location)
    assert dialled == [webtools._dialled_host(target)]
    assert egress.reads_as(target, dialled[0])


@pytest.mark.parametrize(
    "location",
    ["http://good.example\\.evil.example/y", "//good.example\\.evil.example/y"],
)
def test_a_redirect_to_a_url_with_a_backslash_is_not_followed(
    opted_out, monkeypatch, location
):
    handed, dialled = opted_out
    first = "http://inner.example/x"
    _redirecting(monkeypatch, handed, location)

    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(first, timeout=5)

    assert [sent for sent, _headers in handed] == [first]
    assert dialled == []


def test_a_redirect_to_a_plain_url_stays_with_requests(opted_out, monkeypatch):
    handed, dialled = opted_out
    first = "http://inner.example/x"
    _redirecting(monkeypatch, handed, "http://other.example:8080/y?z=1")

    body, final, _content_type = webtools._http_get(first, timeout=5)

    assert body == b"from-requests"
    assert [sent for sent, _headers in handed] == [
        first,
        "http://other.example:8080/y?z=1",
    ]
    assert final == "http://other.example:8080/y?z=1" and dialled == []


def test_a_redirect_to_a_name_in_raw_utf_8_is_handed_on_as_the_rules_read_it(
    opted_out, monkeypatch
):
    """R9-IDN-2: such a target went through urllib, because ``requests``
    spells a sharp s by IDNA 2008 and the rules read ``fass``. It is written
    as the rules read it now (``_redirect_target``), as a first URL is since
    R9-IDN-1, and then there is one name to read.
    """

    handed, dialled = opted_out
    first = "http://inner.example/x"
    # As an HTTP client hands the header's bytes back.
    location = "http://fa" + SHARP_S.encode("utf-8").decode("latin-1") + ".example/y"
    _redirecting(monkeypatch, handed, location)

    body, final, _content_type = webtools._http_get(first, timeout=5)

    assert body == b"from-requests"
    assert [sent for sent, _headers in handed] == [first, "http://fass.example/y"]
    assert final == "http://fass.example/y" and dialled == []


def test_what_follows_the_authority_does_not_decide(opted_out):
    """A backslash or an escape in the path is no reason to change client.

    R10-REV-6: the backslash is handed on as its escape, which is how
    ``requests`` sent it when it was handed the URL as typed.
    """

    handed, _dialled = opted_out
    url = "http://inner.example/a\\b%2Fc?d=%40e"

    webtools._http_get(url, timeout=5)

    assert [sent for sent, _headers in handed] == [
        "http://inner.example/a%5Cb%2Fc?d=%40e"
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example\\@api.saved.example/x",
        "https://evil.example%5C@api.saved.example/x",
        "https://api.saved.example@evil.example/x",
    ],
)
def test_a_saved_key_goes_to_no_host_another_parser_reads(opted_out, url):
    """``_hop_headers`` adds a host's key by ``urlsplit``'s reading of the URL.

    ``https://evil.example\\@api.saved.example/`` is ``api.saved.example`` to
    it and ``evil.example`` to urllib3. The URL is refused (R7-REV-1): it
    reads two ways.
    """

    handed, dialled = opted_out

    with webtools.bound_headers({"api.saved.example": {"X-Api-Key": "k-123"}}):
        with pytest.raises((webtools.SSRFBlocked, webtools.UnsupportedURL)):
            webtools._http_get(url, timeout=5)

    assert handed == [] and dialled == []


def test_a_saved_key_still_goes_to_its_host(opted_out):
    handed, _dialled = opted_out
    url = "https://api.saved.example/v1/x"

    with webtools.bound_headers({"api.saved.example": {"X-Api-Key": "k-123"}}):
        webtools._http_get(url, timeout=5)

    assert [(sent, headers.get("X-Api-Key")) for sent, headers in handed] == [
        (url, "k-123")
    ]


def test_a_redirect_requests_answers_with_is_asked_of_the_call_too(
    opted_out, monkeypatch
):
    """R9-RULE-2: what the call being served refuses of a hop is asked at
    every hop, whichever client carried the one before it. The tests of that
    rule run without ``requests``; with it, and the address check opted out,
    a redirect to a host the rule denies was followed, and no test failed.
    """

    handed, dialled = opted_out
    first = "http://inner.example/x"
    _redirecting(monkeypatch, handed, "http://denied.example/y")
    asked: list[str] = []

    def refuse(url: str) -> None:
        asked.append(url)
        raise egress.EgressBlocked("test: not followed")

    with egress.redirect_hops_decided_by(None, refuse):
        with pytest.raises(egress.EgressBlocked):
            webtools._http_get(first, timeout=5)

    assert asked == ["http://denied.example/y"]
    assert [sent for sent, _headers in handed] == [first]
    assert dialled == []
