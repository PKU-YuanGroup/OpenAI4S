"""R10-REV-1: a host longer than a name can be is read as written, and not requested.

The network rules spell a host with two codecs of the standard library, IDNA
and Punycode, and both take time that grows with the square of a label's
length. Nothing bounded what they were handed, and since R9-RULE-1 a fetch
reads its host several times over: for the target of its rule, for the texts
a deny is asked about, for the card, and for the request. Measured on this
branch before this file, on one machine (macOS, Python 3.13): a URL whose
host was one label of four thousand distinct CJK characters (12 KB) held a
``web_fetch`` for nearly five seconds, and each of the two readings of it
for a rule (``rule_target``, ``also_asked``) took two seconds more (1.0.2:
the whole call under two). Reading a host of 59,000 characters under
``xn--``, one label that stands for 20,000, for a deny or an ask took 24
seconds; a deny for the tool reads the host of every redirect of a fetch
so, and on 1.0.2 such a redirect took under a tenth of a second. The first
is a cell's own URL. The second is any server's answer.

And every host a deny was asked about was kept in a cache of a thousand
entries, at whatever length it came.

A name is 253 characters at most and a label 63 (RFC 1035), and no resolver
answers for more. So a longer host is not handed to a codec, is not kept, and
is not requested. Each of the five places that hold to that is asked here by
what it does, not by the clock: a host the codec would have spelled short is
the one that shows a codec was not asked, and the last tests listen at the
two codecs for what they were handed.

Nothing here reaches the network: names are answered by the test, and a
connect to anything but this machine is refused by the test itself.
"""

from __future__ import annotations

import errno
import http.server
import ipaddress
import socket
import sys
import threading

import pytest

from openai4s import egress, webtools
from openai4s.host import endpoints
from openai4s.storage import permissions

#: A public address as far as ``ipaddress`` is concerned; never dialled here.
PUBLIC = "93.184.216.34"
SOFT_HYPHEN = "­"
JOINER = "‍"

#: A host of 311 characters that the IDNA codec spells ``a.example``: it drops
#: a soft hyphen. Spelled by the codec, this is a name like any other.
SPELLED_SHORT = "a" + SOFT_HYPHEN * 300 + ".example"
#: One of 304 that the codec refuses, after reading all of it.
NEVER_A_NAME = "é" * 300 + ".example"
#: One in ASCII: sixty labels, each of them a label a name may have.
MANY_LABELS = ".".join(["label"] * 60) + ".example"
#: And one in ASCII under ``xn--``, in one label.
ONE_LABEL = "xn--" + "a" * 300 + ".example"
#: A label under ``xn--`` longer than a label can be, which stands for an
#: ``a`` and a hundred zero-width joiners. IDNA 2003 spells that ``a``.
LONG_PUNYCODE = "xn--" + ("a" + JOINER * 100).encode("punycode").decode("ascii")

TOO_LONG = [SPELLED_SHORT, NEVER_A_NAME, MANY_LABELS, ONE_LABEL]


def test_the_hosts_of_this_file_are_what_it_says_they_are():
    assert all(len(host) > egress.LONGEST_HOST_NAME for host in TOO_LONG)
    assert len(LONG_PUNYCODE) > 63
    # What the codecs make of them, which is what was read before.
    assert SPELLED_SHORT.encode("idna") == b"a.example"
    with pytest.raises(UnicodeError):
        NEVER_A_NAME.encode("idna")
    stands_for = LONG_PUNYCODE[4:].encode("ascii").decode("punycode")
    assert stands_for.encode("idna") == b"a"


@pytest.fixture(autouse=True)
def _the_guarded_standard_library_path(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    monkeypatch.setitem(sys.modules, "requests", None)


@pytest.fixture
def looked_up(monkeypatch):
    """Every name a lookup was made for. ``relay.example`` is answered with a
    public address, an address with itself, and nothing else is answered."""
    asked: list[str] = []
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        try:
            ipaddress.ip_address(str(host).split("%", 1)[0])
        except ValueError:
            asked.append(host)
            if host != "relay.example":
                raise socket.gaierror(socket.EAI_NONAME, "not answered by the test")
            host = PUBLIC
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return asked


@pytest.fixture
def relay(monkeypatch):
    """A loopback server standing where ``PUBLIC`` is: it answers every path
    with a redirect to ``relay.location``, written in UTF-8 as servers do."""
    seen: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
            seen.append(self.path)
            self.wfile.write(
                b"HTTP/1.1 302 Found\r\nLocation: "
                + server.location.encode("utf-8")
                + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            self.close_connection = True

        def log_message(self, *_args: object) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    server.location = "/"
    server.seen = seen
    server.port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    connect = socket.create_connection

    def dial(address, *args, **kwargs):
        host, port = str(address[0]), int(address[1])
        if host == PUBLIC:
            host = "127.0.0.1"
        if not ipaddress.ip_address(host).is_loopback:
            raise OSError(errno.ENETUNREACH, "refused by the test: not this machine")
        return connect((host, port), *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", dial)
    yield server
    server.shutdown()
    server.server_close()


# --------------------------------------------------------------------------
# the request
# --------------------------------------------------------------------------


@pytest.mark.parametrize("host", TOO_LONG)
def test_a_fetch_of_such_a_host_is_refused_before_anything_is_looked_up(
    host, looked_up
):
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_fetch(f"http://{host}/x", timeout=3)

    assert looked_up == []


@pytest.mark.parametrize("host", TOO_LONG)
def test_so_is_a_probe_and_a_download(host, looked_up, tmp_path):
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_probe(f"https://{host}/x", timeout=3)
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_download(f"https://{host}/x", tmp_path / "x.bin", timeout=3)

    assert looked_up == []
    assert not (tmp_path / "x.bin").exists()


def test_the_host_in_ascii_is_refused_for_its_length_and_says_so(looked_up):
    with pytest.raises(webtools.UnsupportedURL, match="longer than a host's name"):
        webtools.web_fetch(f"http://{MANY_LABELS}/x", timeout=3)


def test_a_name_of_the_longest_length_is_still_asked_for(looked_up):
    """253 characters, in labels of 63 at most: a name a resolver may know."""
    name = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 61])
    assert len(name) == egress.LONGEST_HOST_NAME

    with pytest.raises(OSError):  # the test answers for no such name
        webtools.web_fetch(f"http://{name}/x", timeout=3)

    assert looked_up[:1] == [name]


def test_a_name_one_character_longer_is_not(looked_up):
    name = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 62])
    assert len(name) == egress.LONGEST_HOST_NAME + 1

    with pytest.raises(webtools.UnsupportedURL, match="longer than a host's name"):
        webtools.web_fetch(f"http://{name}/x", timeout=3)

    assert looked_up == []


@pytest.mark.parametrize("host", TOO_LONG)
def test_a_redirect_to_such_a_host_is_not_followed(host, relay, looked_up):
    relay.location = f"http://{host}/inner"

    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_fetch(f"http://relay.example:{relay.port}/start", timeout=3)

    assert relay.seen == ["/start"]
    assert looked_up == ["relay.example"]


@pytest.mark.parametrize("host", TOO_LONG)
def test_an_endpoint_at_such_a_host_is_not_ready_and_not_looked_up(host, looked_up):
    assert endpoints.probe_ready(f"http://{host}", "/health", timeout=2) is False
    assert looked_up == []


# --------------------------------------------------------------------------
# the rules' reading
# --------------------------------------------------------------------------


def test_the_rules_read_such_a_host_as_it_is_written():
    """Not as the codec spells it: the codec is not asked. This one it would
    have spelled ``a.example``."""
    assert SPELLED_SHORT.lower() == SPELLED_SHORT
    assert egress.domain_of(f"http://{SPELLED_SHORT}/x") == SPELLED_SHORT
    assert egress.domain_of(SPELLED_SHORT) == SPELLED_SHORT
    # And a name of the same letters that is short enough is spelled.
    assert egress.domain_of("http://a" + SOFT_HYPHEN * 5 + ".example/x") == "a.example"


def test_no_request_is_made_for_it_under_the_name_the_codec_would_spell(looked_up):
    """The other half of that reading: the request is not rewritten to
    ``a.example`` either, the host the rules were then not asked about."""
    url = f"http://{SPELLED_SHORT}/x"

    assert webtools.first_request(url) == url
    with pytest.raises(webtools.UnsupportedURL):
        webtools.refuse_as_written(url)
    assert "a.example" not in webtools.rule_target(url)
    assert looked_up == []


def test_a_label_longer_than_a_label_is_not_decoded():
    host = LONG_PUNYCODE + ".example"

    assert egress.asked_readings.__wrapped__(host) == (host,)
    # A label a name may have is read as it was before.
    assert egress.asked_readings("xn--strae-oqa.example") == (
        "xn--strae-oqa.example",
        "strasse.example",
    )


def test_the_bound_on_a_label_is_the_longest_label_a_name_may_have():
    """63 characters with its ``xn--``: such a label is read as it always
    was, and one character more is not a label."""

    def label(letters: int) -> str:
        text = "a" * letters + "ß"
        return "xn--" + text.encode("punycode").decode("ascii")

    longest = next(n for n in range(30, 63) if len(label(n)) == 63)
    assert len(label(longest + 1)) == 64

    assert egress.asked_readings(label(longest) + ".example") == (
        label(longest) + ".example",
        "a" * longest + "ss.example",
    )
    assert egress.asked_readings(label(longest + 1) + ".example") == (
        label(longest + 1) + ".example",
    )


@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_deny_is_asked_about_such_a_host_as_written_and_keeps_none(decision):
    """What a deny matched as text it matches still, and the cache of other
    spellings is handed nothing of that length."""
    egress.asked_readings.cache_clear()
    host = "xn--" + "a" * 400 + ".example"
    assert len(host) > egress.LONGEST_HOST_NAME

    for pattern in ("*", "*.example", "xn--*", host):
        assert permissions._target_matches("web_fetch", decision, host, pattern)
        assert permissions._names_the_host_of(pattern, host)
    assert not permissions._target_matches("web_fetch", decision, host, "*.org")
    assert not permissions._names_the_host_of("*.org", host)

    assert egress.asked_readings.cache_info().currsize == 0


@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_so_does_a_deny_for_the_network_card(decision):
    """A rule for ``request_network_access`` is asked about the host a cell
    names to ``host.request_network_access`` and the egress checks name.
    Such a host is read as written there too, and kept out of the cache; a
    name of the longest length is still read in both spellings."""
    egress.asked_readings.cache_clear()
    card = "request_network_access"
    host = "xn--" + "a" * 400 + ".example"

    for pattern in ("*", "*.example", "xn--*", host):
        assert permissions._target_matches(card, decision, host, pattern)
    assert not permissions._target_matches(card, decision, host, "*.org")
    assert egress.asked_readings.cache_info().currsize == 0

    rest = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 47])
    longest = "xn--strae-oqa." + rest
    assert len(longest) == egress.LONGEST_HOST_NAME
    assert permissions._target_matches(card, decision, longest, "strasse." + rest)


@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_deny_typed_for_a_name_still_answers_for_its_xn_spelling(decision):
    """The reading that bound is for (R9-REV-3), on a name short enough."""
    assert permissions._target_matches(
        "web_fetch", decision, "xn--strae-oqa.example", "straße.example"
    )


# --------------------------------------------------------------------------
# the codecs
# --------------------------------------------------------------------------


@pytest.fixture
def handed_to_a_codec(monkeypatch):
    """``(codec, length)`` for every label the two codecs were handed.

    ``str.encode("idna")`` and ``bytes.decode("punycode")`` cannot be
    listened to. The function each calls can: ``ToASCII`` for every label of
    a name that is not ASCII, ``punycode_decode`` for every text."""
    import encodings.idna
    import encodings.punycode

    handed: list[tuple[str, int]] = []
    to_ascii = encodings.idna.ToASCII
    decode = encodings.punycode.punycode_decode

    def spelling(label, *args, **kwargs):
        handed.append(("idna", len(label)))
        return to_ascii(label, *args, **kwargs)

    def decoding(text, *args, **kwargs):
        handed.append(("punycode", len(text)))
        return decode(text, *args, **kwargs)

    monkeypatch.setattr(encodings.idna, "ToASCII", spelling)
    monkeypatch.setattr(encodings.punycode, "punycode_decode", decoding)
    egress.asked_readings.cache_clear()
    egress.deny_readings.cache_clear()
    return handed


def _longest(handed, codec):
    return max((length for name, length in handed if name == codec), default=0)


def test_what_listens_at_the_codecs_hears_a_name_of_ordinary_length(
    handed_to_a_codec,
):
    """Or the two tests after it would pass for hearing nothing."""
    assert egress.domain_of("http://straße.example/x") == "strasse.example"
    assert permissions._target_matches(
        "web_fetch", "deny", "xn--strae-oqa.example", "straße.example"
    )

    assert ("idna", len("straße")) in handed_to_a_codec
    assert ("punycode", len("strae-oqa")) in handed_to_a_codec


@pytest.mark.parametrize("host", [SPELLED_SHORT, NEVER_A_NAME, ONE_LABEL])
def test_no_codec_is_handed_a_host_of_that_length(
    host, handed_to_a_codec, looked_up, tmp_path
):
    """The bound is for the time a codec takes, and every refusal above would
    read the same if it came after a codec had been through the host. So
    this goes through what a fetch does with its URL, before the request and
    at it, and asks the codecs what they were handed."""
    url = f"http://{host}/x"

    egress.domain_of(url)
    egress.domain_of(host)
    egress.reads_as(url, host)
    egress.numbers_for_an_address(host)
    egress.domain_allowed(url)
    egress.domain_in_allowlist(host)
    egress.blocked_message(host)
    webtools.rule_target(url)
    webtools.also_asked(url)
    webtools.first_request(url)
    for decision in ("deny", "ask", "allow"):
        for text in (host, url, webtools.rule_target(url), *webtools.also_asked(url)):
            permissions._target_matches("web_fetch", decision, text, "*.org")
            permissions._target_matches("web_fetch", decision, text, "straße.org")
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_fetch(url, timeout=3)
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_probe(url, timeout=3)
    with pytest.raises(webtools.UnsupportedURL):
        webtools.web_download(url, tmp_path / "x.bin", timeout=3)
    assert endpoints.probe_ready(f"http://{host}", "/health", timeout=2) is False

    assert _longest(handed_to_a_codec, "idna") <= egress.LONGEST_HOST_NAME
    assert _longest(handed_to_a_codec, "punycode") <= 63
    assert looked_up == []


def test_no_codec_is_handed_a_label_longer_than_a_label_to_decode(
    handed_to_a_codec,
):
    host = LONG_PUNYCODE + ".example"
    assert len(host) <= egress.LONGEST_HOST_NAME

    for decision in ("deny", "ask"):
        permissions._target_matches("web_fetch", decision, host, "*.org")
    egress.asked_readings(host)

    assert _longest(handed_to_a_codec, "punycode") <= 63
