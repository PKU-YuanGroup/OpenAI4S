"""R7-REV-1: a host written with percent-escapes is checked as the host it is.

``egress.domain_of`` read a URL's host with its escapes in it, and the
clients that dial decode them: urllib decodes the whole authority, and
``requests`` and curl decode a host's letters and digits. So
``http://gr%61nted.example/`` was checked as ``gr%61nted.example`` and
fetched from ``granted.example``. With a rule allowing ``*.example`` and a
rule denying ``granted.example``, the plain URL was refused and the escaped
one was fetched. Older than this branch.

Now a URL's host is read with its escapes decoded, and its port is looked
for after that, the way the client does it. Where the decoded text is no
host (it holds a slash, an ``@``, a bracket), the reading is the old one,
and the address check refuses the URL: a request the rules read as one host
and the client would send to another is not made.

Offline: the fetched site is a stub on loopback behind a patched resolver.
"""

from __future__ import annotations

import http.client
import http.server
import random
import re
import socket
import sys
import threading
import urllib.request

import pytest

from openai4s import egress, webtools
from openai4s.config import Config, LLMConfig
from openai4s.store import get_store

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as the SSRF guard is concerned; redirected to loopback.
_PUBLIC = "1.1.1.1"


@pytest.fixture
def grants():
    """The process's allowlist grants, empty before and after."""

    egress.reset_grants()
    try:
        yield
    finally:
        egress.reset_grants()


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    """The Host's configuration and its Store, with no permission rule in it.

    Egress is ``off``: the allowlist lets every host through, and a
    ``web_fetch`` permission rule is what allows or denies one.
    """

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    config = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    egress.reset_grants()
    try:
        yield config, get_store(config.db_path)
    finally:
        egress.reset_grants()


def _dispatcher(config, frame_id):
    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(config)
    disp.frame_id = frame_id
    return disp


@pytest.fixture
def site(monkeypatch):
    """``granted.example`` resolves to a public stub address dialled at loopback."""

    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            body = b"granted-body"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setitem(sys.modules, "requests", None)

    def resolve(host, port_, family=0, type_=0, proto=0, flags=0):
        # In any case, as a name server answers.
        if str(host).lower() == "granted.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC, port_))]
        # An address only: no name server is asked about anything here.
        return _REAL_GETADDRINFO(
            host, port_, family, type_, proto, flags | socket.AI_NUMERICHOST
        )

    def dial(address, *args, **kwargs):
        if address[0] == _PUBLIC and address[1] == port:
            address = ("127.0.0.1", port)
        elif address[0] != "127.0.0.1":
            raise ConnectionRefusedError("test: never dial off loopback")
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield f"http://granted.example:{port}/data", hits
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def _port(url: str) -> str:
    return url.rsplit(":", 1)[1].split("/")[0]


@pytest.mark.parametrize(
    "denied",
    [
        "granted.example",
        "http://gr%61nted.example/a/page",
        "https://GRANTED%2Eexample%3A443",
    ],
)
def test_an_escaped_spelling_of_a_denied_host_is_denied(daemon, site, denied):
    """Whichever way the request spells the host, and whichever way the rule did."""

    config, store = daemon
    url, hits = site
    for pattern, decision in (("*.example", "allow"), (denied, "deny")):
        store.set_permission_rule(
            scope="global",
            scope_id="",
            tool="web_fetch",
            pattern=pattern,
            decision=decision,
        )
    disp = _dispatcher(config, "root-escaped")
    port = _port(url)

    for spelled in (
        url,
        f"http://gr%61nted.example:{port}/data",
        f"http://GR%41NTED.Example:{port}/data",
        f"http://granted%2Eexample:{port}/data",
        f"http://granted.example%3A{port}/data",
    ):
        answer = disp("web_fetch", [{"url": spelled}])
        assert "deny" in answer.get("error", ""), (spelled, answer)
    assert hits == []


def test_an_escaped_spelling_is_fetched_under_the_grant_for_its_host(
    daemon, site, monkeypatch
):
    url, hits = site
    port = _port(url)
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    egress.grant_domain("granted.example")

    assert egress.check_url(f"http://gr%61nted.example:{port}/data") is None
    body, _final, _content_type = webtools._http_get(
        f"http://gr%61nted.example:{port}/data", timeout=5
    )

    assert body == b"granted-body"
    assert hits == ["/data"]


@pytest.mark.parametrize(
    "target, host",
    [
        ("http://gr%61nted.example/x", "granted.example"),
        ("https://GR%41NTED.Example:443/x", "granted.example"),
        ("http://granted%2Eexample/", "granted.example"),
        ("http://granted.example%2E/", "granted.example"),
        ("http://granted.example%3A8443/", "granted.example"),
        ("http://127.0.0.1%3A8760/", "127.0.0.1"),
        ("http://us%65r@granted.example/", "granted.example"),
        ("http://user@gr%61nted.example/", "granted.example"),
        ("http://b%C3%BCcher.example/", "xn--bcher-kva.example"),
        ("http://[fe80::1%25eth0]:8080/", "fe80::1%eth0"),
        ("http://[fe80::1%25eth0]/", "fe80::1%eth0"),
        ("http://%5B::1%5D/", "::1"),
        ("http://[::1]:8%30/", "::1"),
        ("http://granted.example%3A/", "granted.example"),
        ("ftp://gr%61nted.example/x", "granted.example"),
        # No escape in it: read as before.
        ("http://granted.example:8443/x", "granted.example"),
        ("http://100%.example/", "100%.example"),
        # Text with no scheme is a host's name, and a "%" in it is part of
        # the name, or the start of an address's zone id.
        ("gr%61nted.example", "gr%61nted.example"),
        ("[fe80::1%12]:80", "fe80::1%12"),
        ("fe80::1%eth0", "fe80::1%eth0"),
    ],
)
def test_a_urls_host_is_read_with_its_escapes_decoded(target, host):
    assert egress.domain_of(target) == host


@pytest.mark.parametrize(
    "typed, stored",
    [
        ("http://gr%61nted.example/", "granted.example"),
        ("https://GR%41NTED.Example:443/x?y=[1]", "granted.example"),
        ("http://granted.example%3A8443/", "granted.example"),
        ("http://b%C3%BCcher.example/", "xn--bcher-kva.example"),
        ("http://[fe80::1%25eth0]:8080/", "fe80::1%eth0"),
        # No escape in the host: stored as before.
        ("http://granted.example/a%20b", "granted.example"),
        # Not a URL: a "%" is part of the name that was typed.
        ("gr%61nted.example", "gr%61nted.example"),
    ],
)
def test_a_url_typed_for_a_rule_is_read_as_a_request_for_it(grants, typed, stored):
    """A rule or a grant pasted from an address bar names the host its URL is
    fetched from."""

    assert egress.rule_pattern(typed) == stored
    assert egress.grant_domain(typed) == stored
    if "://" in typed:
        assert egress.domain_of(typed) == stored


@pytest.mark.parametrize(
    "target",
    [
        # Decoded, each holds a character no host has. The reading stays the
        # one with the escapes in it, which no rule for a host matches.
        "http://data%2Fout.csv/",
        "http://good.example%40evil.example/",
        "http://good.example%23.evil.example/",
        "http://good.example%3F.evil.example/",
        "http://%5Bx/",
        "http://x%5D/",
        "http://good.example%5C.evil.example/",
        "http://good.example%20/",
        "http://good%09.example/",
        "http://good.example%00/",
        "http://good.example%C2%A0/",
        # What follows the last colon is no number: no host and port.
        "http://good.example%3A80.evil.example/",
        "http://good.example%3A8_0/",
        "http://good.example%3A%2080/",
        # Digits of another script are a number to ``int()``, and no port.
        "http://good.example%3A%D9%A8%D9%A0/",
        "http://good.example%7F/",
        # A colon that is not an address's.
        "http://a%3Ab%3A80/",
        "http://127.0.0.1%3A8760:99/",
    ],
)
def test_a_decoded_text_that_is_no_host_is_read_as_before(grants, target):
    read = egress.domain_of(target)

    assert read and "%" in read
    assert not any(ch in read for ch in "/]@#?[\\ \t\x00")
    # A rule or a grant typed as that URL is stored as the same text, or
    # names no host.
    assert egress.rule_pattern(target) in (read, target)
    assert egress.grant_domain(target) in (read, target)


def _client_host(url: str) -> str:
    """The host urllib's client would dial for ``url``, or ""."""

    try:
        return http.client.HTTPConnection(urllib.request.Request(url).host or "").host
    except (ValueError, http.client.InvalidURL):
        return ""


def test_the_check_refuses_a_url_the_rules_and_the_client_read_differently(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    looked_up: list[str] = []
    monkeypatch.setattr(
        webtools,
        "_resolve_checked",
        lambda host: (looked_up.append(host), (False, ()))[1],
    )

    for url in (
        "http://a@inner.example/x",
        "http://good.example%40evil.example/x",
        "http://data%2Fout.csv/x",
        "http://127.0.0.1%3A8760:99/x",
        # The client takes the last colon for the port's, the rules the first.
        "http://inner.example:80:81/x",
        # The rules read no host in it, and the egress check asks nothing
        # about a URL it reads no host in.
        "http://./x",
    ):
        with pytest.raises(webtools.SSRFBlocked) as refusal:
            webtools.guard_url(url)
        assert "reads two ways" in str(refusal.value), url
    assert looked_up == []

    # One reading: checked, and resolved once.
    webtools.guard_url("http://gr%61nted.example:8080/x")
    assert looked_up == ["granted.example"]


@pytest.mark.parametrize(
    "url",
    [
        "http://a:b@inner.example/x",
        "http://us%65r:pass@inner.example/x",
        "http://inner.example%3A80.evil.example/x",
        "http://good.example%20/x",
        "http:///x",
        "http://:80/x",
    ],
)
def test_a_url_the_client_has_no_host_for_is_not_requested(monkeypatch, url):
    """Refused before the opt-out too: another client might read a host in it."""

    assert _client_host(url) == ""
    for opted_out in ("0", "1"):
        monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", opted_out)
        with pytest.raises(webtools.UnsupportedURL):
            webtools.guard_url(url)


@pytest.mark.parametrize("opted_out", ["0", "1"])
@pytest.mark.parametrize(
    "url",
    [
        "http://a@inner.example/x",
        "http://inner.example:80:81/x",
        "http://[::1]x/x",
        "http://[::1]x:80/x",
        "http://good.example%2F.evil.example/x",
    ],
)
def test_a_url_read_two_ways_is_refused_with_the_check_opted_out_too(
    monkeypatch, opted_out, url
):
    """Whichever of the two refusals an interpreter's parsers lead to."""

    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", opted_out)
    monkeypatch.setattr(webtools, "_resolve_checked", lambda host: (False, ()))

    with pytest.raises((webtools.SSRFBlocked, webtools.UnsupportedURL)):
        webtools.guard_url(url)


@pytest.mark.parametrize("opted_out", ["0", "1"])
def test_a_refusal_does_not_repeat_what_stands_before_the_at(monkeypatch, opted_out):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", opted_out)
    monkeypatch.setattr(webtools, "_resolve_checked", lambda host: (False, ()))

    for url in ("http://s3cret@inner.example/x", "http://user:s3cret@inner.example/x"):
        with pytest.raises((webtools.SSRFBlocked, webtools.UnsupportedURL)) as refusal:
            webtools.guard_url(url)
        assert "s3cret" not in str(refusal.value)


#: What an authority is put together from: names, digits, the characters
#: that structure it, and the escapes of those.
_PIECES = (
    ["a", "b", "example", "org", "evil", "127", "0", "1", "8760", "xn--"]
    + list(".:@[]-_~")
    + ["%2E", "%2e", "%3A", "%3a", "%40", "%2F", "%5B", "%5D", "%61", "%41"]
    + ["%25", "%23", "%3F", "%20", "%00", "%C3%BC", "%5C", "%"]
)


#: A host name as it is written with nothing to fold: lower-case labels.
_PLAIN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


def _numbers_and_no_dotted_address(host: str) -> bool:
    """R7-LEAD-6, worked out here: digits in every part, and not ``a.b.c.d``.

    The sweep has no ``x`` to write hex with, so a number is decimal digits.
    """

    parts = host.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return False
    dotted = len(parts) == 4 and all(
        part == str(int(part)) and int(part) <= 255 for part in parts
    )
    return not dotted


def _port_is_a_number(url: str) -> bool:
    """Whether the client's port for ``url`` is written in digits, or left out.

    ``http.client`` reads a port with ``int()``, which takes a space, a sign
    and an underscore too. A URL with one of those is refused here.
    """

    authority = urllib.request.Request(url).host or ""
    colon = authority.rfind(":")
    if colon <= authority.rfind("]"):
        return True
    port = authority[colon + 1 :]
    return not port or (port.isascii() and port.isdigit())


def test_no_url_is_dialled_as_a_host_other_than_the_one_checked(monkeypatch):
    """A fixed-seed sweep over authorities, escapes and all.

    A URL that goes through is one the client has a host for and the rules
    read a host in; where that host is a plain name, the two are the same
    name. And a plain name with a port in digits is never refused, unless it
    is numbers that are no dotted address (R7-LEAD-6), which never go through.
    """

    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setattr(webtools, "_resolve_checked", lambda host: (False, ()))
    rng = random.Random(20261203)
    plain = through = refused = numbers = 0
    for _ in range(6000):
        authority = "".join(rng.choice(_PIECES) for _ in range(rng.randint(1, 7)))
        url = f"http://{authority}/x"
        host = _client_host(url)
        try:
            webtools.guard_url(url)
        except (webtools.SSRFBlocked, webtools.UnsupportedURL):
            refused += 1
            if _PLAIN.fullmatch(host) and _numbers_and_no_dotted_address(host):
                numbers += 1
                continue
            assert not (_PLAIN.fullmatch(host) and _port_is_a_number(url)), (
                url,
                host,
                egress.domain_of(url),
            )
            continue
        through += 1
        read = egress.domain_of(url)
        assert host and read, (url, host, read)
        if _PLAIN.fullmatch(host):
            plain += 1
            assert read == host, (url, read, host)
            assert not _numbers_and_no_dotted_address(host), (url, host)
    # Not vacuous: each outcome is well represented.
    assert plain > 200 and through > plain and refused > 300, (plain, through, refused)
    assert numbers > 100, numbers
