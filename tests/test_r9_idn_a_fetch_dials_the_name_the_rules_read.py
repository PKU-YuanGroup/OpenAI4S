"""R9-IDN-1: a fetch dials an international name as the network rules read it.

urllib sends a host the way the URL writes it, and ``http.client`` puts the
``Host`` header together, in Latin-1, before it connects. So a URL whose
host is not ASCII did not work:

* a name with a character outside Latin-1 (Chinese, Cyrillic) raised
  ``UnicodeEncodeError`` before anything was dialled;
* a name within Latin-1 (a German word with an umlaut) was dialled, and the
  request named the host in raw Latin-1 bytes, which is no server's name.

1.0.2 did the same where ``requests`` was not installed. Where it was,
1.0.2 handed the URL to ``requests``, which spelled the name in ASCII and
reached it. R1-NET-4 moved every guarded hop to urllib, so that the address
the guard checked is the one dialled, and with that such a name stopped
working with ``requests`` installed too. Measured with every socket landed
on a loopback stand-in, on v1.0.2 and on the commit before this one, with
and without ``requests``.

Now ``_ascii_url`` writes the host as the rules read it (``egress.domain_of``:
in lower case, then spelled by the codec). The name the resolver is asked
for, the name in ``Host``, the name on the approval card and the name a
rule is stored with are one name. Only a host and a port in digits are
rewritten, where the name comes out in the letters, digits, dots, hyphens
and underscores a plain name is written with and is the name the resolver
would have been asked for the host as it was written. Anything else is left
as it was written, and is refused or fails as before.

A name with a sharp s is dialled as IDNA 2003 spells it (``strasse``),
which is how a rule reads it. 1.0.2 with ``requests`` dialled the name IDNA
2008 gives.

Offline: names are answered by a patched ``getaddrinfo``; a patched
``socket.connect`` lands the one stand-in address on a loopback server and
refuses any other. The HTTPS cases present a certificate signed by a
throwaway CA minted with the openssl CLI (`_mint`).
"""

from __future__ import annotations

import http.server
import ipaddress
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import unicodedata
import urllib.parse
from pathlib import Path

import pytest

from openai4s import egress, tls_trust, webtools
from tests import test_r7_lead_requests_reads_no_other_host as _lead5
from tests import (
    test_r9_linux_a_host_is_read_the_same_whatever_the_codec_lowers as _linux,
)

opted_out = _lead5.opted_out
folding = _linux.folding

_REAL_CONNECT = socket.socket.connect
_PUBLIC = "93.184.216.34"
_INNER = "10.0.0.5"
PAGE = b"<html><body>hello from the stand-in</body></html>"

#: Two Chinese characters, three Cyrillic letters, a German word with an
#: umlaut and one with a sharp s; an input method's full stop; a full-width
#: digit one.
LIZI = chr(0x4F8B) + chr(0x5B50)
PRI = chr(0x43F) + chr(0x440) + chr(0x438)
BUCHER = "b" + chr(0xFC) + "cher"
STRASSE = "stra" + chr(0xDF) + "e"
SHARP_S = chr(0xDF)
STOP = chr(0x3002)
ONE = chr(0xFF11)
CHEROKEE = _linux.CHEROKEE
FULL_WIDTH_EXAMPLE = "".join(chr(ord(letter) + 0xFEE0) for letter in "example")


def _names_only(asked: list[str]) -> list[str]:
    """What the resolver was asked that is a name and not an address."""

    names = []
    for text in asked:
        try:
            ipaddress.ip_address(text)
        except ValueError:
            names.append(text)
    return names


# -- how a URL is written ------------------------------------------------------

#: ``(as typed, as the request is written)``.
WRITTEN_AS = {
    "chinese": (f"http://{LIZI}.example/", "http://xn--fsqu00a.example/"),
    "with_a_port": (
        f"http://{LIZI}.example:8080/p?q=1#f",
        "http://xn--fsqu00a.example:8080/p?q=1#f",
    ),
    "with_an_empty_port": (
        f"http://{LIZI}.example:/p",
        "http://xn--fsqu00a.example:/p",
    ),
    "cyrillic_over_https": (f"https://{PRI}.example/", "https://xn--h1and.example/"),
    "latin_1": (f"http://{BUCHER}.example/", "http://xn--bcher-kva.example/"),
    "latin_1_in_capitals": (
        f"http://{BUCHER.upper()}.example/",
        "http://xn--bcher-kva.example/",
    ),
    "ascii_labels_in_capitals": (
        f"http://{LIZI}.EXAMPLE/",
        "http://xn--fsqu00a.example/",
    ),
    "an_input_methods_stop": (
        f"http://{LIZI}{STOP}example/",
        "http://xn--fsqu00a.example/",
    ),
    "a_dot_after_the_name": (
        f"http://{LIZI}.example./",
        "http://xn--fsqu00a.example/",
    ),
    "a_stop_after_the_name": (
        f"http://{LIZI}.example{STOP}/",
        "http://xn--fsqu00a.example/",
    ),
    "a_sharp_s": (f"http://{STRASSE}.de/", "http://strasse.de/"),
    "full_width_digits": (f"http://{ONE}.{ONE}.{ONE}.{ONE}/", "http://1.1.1.1/"),
    "full_width_letters": (f"http://{FULL_WIDTH_EXAMPLE}.org/", "http://example.org/"),
    "cherokee_capitals": (f"http://{CHEROKEE}.example/", "http://xn--kz9ac.example/"),
    "an_underscore": (f"http://{LIZI}_x.example/", "http://xn--_x-pt3ck06b.example/"),
    "a_path_and_a_query_too": (
        f"https://{LIZI}.example/{LIZI}?q={LIZI} 1",
        "https://xn--fsqu00a.example/%E4%BE%8B%E5%AD%90?q=%E4%BE%8B%E5%AD%90%201",
    ),
}


@pytest.mark.parametrize(
    "typed, written", list(WRITTEN_AS.values()), ids=list(WRITTEN_AS)
)
def test_a_host_that_is_not_ascii_is_written_as_the_rules_read_it(
    folding, typed, written
):
    assert webtools._ascii_url(typed) == written
    host = urllib.parse.urlsplit(written).hostname
    # The rules read one name in both, and the client dials that name.
    assert egress.domain_of(typed) == egress.domain_of(written) == host
    assert webtools._dialled_host(written) == host


#: Left as typed: the host is not a name and a port, or its name does not
#: come out as a plain one, or is not what the resolver would be asked.
LEFT_AS_TYPED = {
    "a_user_before_the_name": f"http://user@{LIZI}.example/",
    "the_name_before_an_at": f"http://{LIZI}.example@evil.example/",
    "an_escape_in_the_host": f"http://{LIZI}.example%2Fx/",
    "an_escaped_letter": f"http://{LIZI}%65.example/",
    "a_backslash": f"http://{LIZI}.example\\@evil.example/",
    "a_port_that_is_no_number": f"http://{LIZI}.example:80x/",
    "a_port_in_full_width_digits": f"http://{LIZI}.example:{ONE}0/",
    "two_ports": f"http://{LIZI}.example:80:80/",
    "an_empty_label": f"http://{LIZI}..example/",
    "a_dot_before_the_name": f"http://.{LIZI}.example/",
    "two_dots_after_the_name": f"http://{LIZI}.example../",
    "two_stops_after_the_name": f"http://{LIZI}.example{STOP}{STOP}/",
    "a_label_too_long": f"http://{LIZI * 40}.example/",
    "brackets": f"http://[{LIZI}]/",
    "a_full_width_solidus": f"http://{LIZI}.example{chr(0xFF0F)}x/",
    "a_full_width_at": f"http://evil.example{chr(0xFF20)}{LIZI}.example/",
    "a_full_width_colon": f"http://{LIZI}.example{chr(0xFF1A)}80/",
    "a_full_width_exclamation_mark": f"http://{LIZI}{chr(0xFF01)}.example/",
    "an_ideographic_space_after_the_name": f"http://{LIZI}.example{chr(0x3000)}/",
    "a_no_break_space_in_the_name": f"http://{LIZI}{chr(0xA0)}x.example/",
    "an_exclamation_mark": f"http://{LIZI}!x.example/",
}


@pytest.mark.parametrize("typed", list(LEFT_AS_TYPED.values()), ids=list(LEFT_AS_TYPED))
def test_any_other_host_is_left_as_it_was_typed(folding, typed):
    assert webtools._ascii_url(typed) == typed


@pytest.mark.parametrize(
    "url",
    [
        "http://xn--fsqu00a.example/",
        "http://EXAMPLE.org./x",
        "http://user@example.org/",
        "http://example.org:80x/",
        "http://127.0.0.1%3A8760/",
    ],
)
def test_a_url_in_ascii_is_not_touched(url):
    assert webtools._ascii_url(url) == url


def test_a_host_in_ascii_keeps_its_spelling_beside_a_path_that_is_not(folding):
    # R1-NET-8 rewrites the path; the host was ASCII and is not read again.
    assert (
        webtools._ascii_url(f"http://EXAMPLE.org./{LIZI}")
        == "http://EXAMPLE.org./%E4%BE%8B%E5%AD%90"
    )


def test_nothing_is_rewritten_where_the_rules_read_another_name(monkeypatch):
    """The name written is the rules' own reading, asked of them. Were they
    to read a host another way than the codec spells it, the URL is left as
    typed, not sent under a name they were not asked about."""

    typed = f"http://{LIZI}.example/"
    assert webtools._ascii_url(typed) == "http://xn--fsqu00a.example/"

    monkeypatch.setattr(egress, "domain_of", lambda _url: "other.example")

    assert webtools._ascii_url(typed) == typed


# -- every character that could be read as another -----------------------------

_PLAIN_NAME = re.compile(r"[a-z0-9._-]+")
_PATH = "/p"
_OLD_TABLES = unicodedata.ucd_3_2_0


def _reads_as_ascii_somewhere(letter: str) -> bool:
    """Whether a folding or a compatibility form of ``letter`` holds ASCII,
    or the letter is a space, a format character or a separator."""

    if unicodedata.category(letter) in ("Zs", "Zl", "Zp", "Cf", "Cc") or (
        letter.isspace()
    ):
        return True
    forms = (
        letter.lower(),
        unicodedata.normalize("NFKC", letter),
        unicodedata.normalize("NFKC", letter.lower()),
        _OLD_TABLES.normalize("NFKC", letter),
        _OLD_TABLES.normalize("NFKC", letter.lower()),
    )
    return any(ch.isascii() for form in forms for ch in form)


def _characters_to_try() -> list[str]:
    return [
        chr(code)
        for code in range(0x80, 0x110000)
        if not 0xD800 <= code <= 0xDFFF and _reads_as_ascii_somewhere(chr(code))
    ]


def _asked_of_a_resolver(host: str) -> str | None:
    """The name ``socket.getaddrinfo`` asks for ``host`` in lower case, or
    ``None`` where the codec refuses it: no resolver is asked for that."""

    try:
        return host.lower().encode("idna").decode("ascii")
    except UnicodeError:
        return None


def _check_one_rewrite(typed: str, port: str = "") -> bool:
    """Whether ``typed`` was rewritten; asserts what must hold if it was.

    ``typed`` ends in an ASCII path, so it comes back as it was typed
    unless its host was rewritten.
    """

    written = webtools._ascii_url(typed)
    if written == typed:
        return False
    before = urllib.parse.urlsplit(typed).netloc
    after = urllib.parse.urlsplit(written).netloc
    assert written == f"http://{after}{_PATH}", (typed, written)
    name = after[: len(after) - len(port)] if port else after
    assert after == name + port, (typed, written)
    assert _PLAIN_NAME.fullmatch(name), (typed, written)
    # One name to the rules before and after, and to the client after.
    assert egress.domain_of(typed) == name, (typed, written)
    assert egress.domain_of(written) == name, (typed, written)
    assert webtools._dialled_host(written) == name, (typed, written)
    assert webtools._PLAIN_AUTHORITY.match(written), (typed, written)
    # As typed it read one way, and a resolver would have been asked for
    # this name, with a dot after it where one was typed: the rewrite names
    # no other host. Whether the URL as typed was ever sent is another
    # matter: a name outside Latin-1 was not, and a dot typed after the name
    # is not kept.
    host = before[: len(before) - len(port)] if port else before
    assert egress.reads_as(typed, webtools._dialled_host(typed)), typed
    asked = _asked_of_a_resolver(host)
    assert asked is not None and asked.rstrip(".") == name, (typed, written, asked)
    return True


def test_every_such_character_is_rewritten_to_the_rules_name_or_left(folding):
    """A character that folds or decomposes to ASCII, a space, a format
    character: one at a time, before a label, inside one and after the name."""

    letters = _characters_to_try()
    assert len(letters) > 1000
    rewritten = 0
    for letter in letters:
        for host in (
            f"{letter}{LIZI}.example",
            f"{LIZI}{letter}x.example",
            f"a{letter}b.example",
            f"{LIZI}.example{letter}",
        ):
            rewritten += _check_one_rewrite(f"http://{host}{_PATH}")
    # Most of them are letters and digits in another dress, and are rewritten.
    assert rewritten > len(letters)


def test_a_capital_that_came_later_is_written_the_same_under_either_codec():
    """R9-LINUX-2's several hundred capitals, which one kind of codec lowers
    and the other keeps: the URL that is written does not depend on which
    the interpreter has."""

    letters = _linux._later()
    written = {}
    for kind in ("keeps", "lowers"):
        with _linux._codec_that(kind):
            typed = [f"http://{letter}{LIZI}.example{_PATH}" for letter in letters]
            written[kind] = [webtools._ascii_url(url) for url in typed]
            rewritten = sum(_check_one_rewrite(url) for url in typed)
        assert rewritten == len(letters) > 600
    assert written["keeps"] == written["lowers"]


#: Hosts of several kinds, each tried in every position of an authority.
_HOSTS = [
    f"{LIZI}.example",
    f"{LIZI}.EXAMPLE",
    f"{PRI}.example",
    f"{BUCHER}.example",
    f"{STRASSE}.de",
    f"{CHEROKEE}.example",
    f"{LIZI}{STOP}example",
    f"{LIZI}.example.",
    f"{LIZI}.example..",
    f"{LIZI}..example",
    f".{LIZI}.example",
    f"{ONE}.{ONE}.{ONE}.{ONE}",
    f"{ONE}{chr(0xFF12)}{chr(0xFF17)}.1",
    f"{FULL_WIDTH_EXAMPLE}.org",
    f"{LIZI}{chr(0x200D)}x.example",
    f"{LIZI}{chr(0xAD)}x.example",
    f"{LIZI}{chr(0x3000)}.example",
    f"{LIZI}{chr(0xFF0F)}x.example",
    f"{LIZI}{chr(0xFF20)}x.example",
    f"{LIZI}{chr(0xFF05)}41.example",
    f"{LIZI}{chr(0xFF3B)}x.example",
    f"{LIZI * 40}.example",
    f"xn--{LIZI}.example",
    f"{chr(0x2603)}.example",
    "-" + LIZI + ".example",
    f"{LIZI}!.example",
    f"{LIZI} .example",
]
#: ``(what stands around the host, the port a rewrite keeps)``.
_AROUND = [
    ("{}", ""),
    ("{}:8080", ":8080"),
    ("{}:", ":"),
    ("{}:0", ":0"),
    ("{}:80x", None),
    ("{}:" + ONE + "0", None),
    ("{}:80:80", None),
    ("user@{}", None),
    ("user:pass@{}:8080", None),
    ("{}@evil.example", None),
    ("{}:80@evil.example", None),
    ("evil.example@{}", None),
    ("{}%41", None),
    ("{}%2Fx", None),
    ("{}%3A80", None),
    ("[{}]", None),
    ("[{}]:80", None),
    ("{}\\x", None),
    ("{}\\@evil.example", None),
    ("x.{}", ""),
    ("{}.x", ""),
]


def test_a_host_is_rewritten_only_as_a_name_and_a_port(folding):
    rewritten = 0
    for host in _HOSTS:
        for around, port in _AROUND:
            typed = f"http://{around.format(host)}{_PATH}"
            if port is None:
                assert webtools._ascii_url(typed) == typed, typed
                continue
            rewritten += _check_one_rewrite(typed, port)
    assert rewritten > 40


# -- the request that goes out -------------------------------------------------


class _Scene:
    """What the stand-in saw, and how the scenario's names are answered."""

    def __init__(self, port: int) -> None:
        self.port = port
        #: The ports a stand-in of this scene listens on. No other is dialled.
        self.ports = {port}
        #: ``path -> the bytes of the Location`` it answers a 302 with.
        self.redirects: dict[str, bytes] = {}
        self.asked: list[str] = []
        self.dialled: list[tuple] = []
        self.hits: list[tuple] = []
        self.names = {
            "xn--fsqu00a.example": _PUBLIC,
            "xn--h1and.example": _PUBLIC,
            "xn--bcher-kva.example": _PUBLIC,
            "strasse.example": _PUBLIC,
            "xn--kz9ac.example": _PUBLIC,
            "plain.example": _PUBLIC,
            "xn--fsqu00a.inner.example": _INNER,
        }

    def names_asked(self) -> list[str]:
        return _names_only(self.asked)


@pytest.fixture
def scene(monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self, body: bytes) -> None:
            state.hits.append((self.command, self.path, self.headers.get("Host")))
            if self.path in state.redirects:
                self.send_response(302)
                # Header bytes as a server sends them: put on the wire as
                # they are, whatever they spell.
                self.send_header(
                    "Location", state.redirects[self.path].decode("latin-1")
                )
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - stdlib name
            self._answer(PAGE)

        def do_HEAD(self):  # noqa: N802 - stdlib name
            self._answer(b"")

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state = _Scene(httpd.server_address[1])
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.delenv("OPENAI4S_ALLOW_FAKE_IP_DNS", raising=False)
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setitem(sys.modules, "requests", None)
    egress.reset_grants()

    def resolve(host, port_, *_args, **_kwargs):
        text = host.decode("ascii") if isinstance(host, bytes) else str(host)
        state.asked.append(text)
        # The socket module spells a name that is not ASCII with the codec
        # before the system's resolver sees it.
        try:
            name = text if text.isascii() else text.encode("idna").decode("ascii")
        except UnicodeError:
            raise socket.gaierror("test: no such name") from None
        port_ = port_ or 0
        address = state.names.get(name.lower())
        if address is None:
            try:
                address = str(ipaddress.ip_address(name))
            except ValueError:
                raise socket.gaierror("test: no such name") from None
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port_))]

    def connect(sock, address):
        state.dialled.append(tuple(address[:2]))
        if (
            address[0] == _PUBLIC
            and address[1] in state.ports
            and sock.family == socket.AF_INET
        ):
            return _REAL_CONNECT(sock, ("127.0.0.1", address[1]))
        raise ConnectionRefusedError("test: never dial off the stand-in")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket.socket, "connect", connect)
    try:
        yield state
    finally:
        egress.reset_grants()
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


#: ``(the host as typed, the name it is dialled as)``.
REACHED = {
    "chinese": (f"{LIZI}.example", "xn--fsqu00a.example"),
    "cyrillic": (f"{PRI}.example", "xn--h1and.example"),
    "latin_1": (f"{BUCHER}.example", "xn--bcher-kva.example"),
    "a_sharp_s": (f"{STRASSE}.example", "strasse.example"),
    "an_input_methods_stop": (f"{LIZI}{STOP}example", "xn--fsqu00a.example"),
    "in_capitals": (f"{LIZI}.EXAMPLE", "xn--fsqu00a.example"),
    "a_dot_after_the_name": (f"{LIZI}.example.", "xn--fsqu00a.example"),
}


def test_the_stand_in_answers_a_name_in_ascii(scene):
    """So a failure below is about how the name was written."""

    body, final, _ctype = webtools._http_get(
        f"http://plain.example:{scene.port}/page", timeout=5
    )

    assert body == PAGE
    assert scene.names_asked() == ["plain.example"]
    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.hits == [("GET", "/page", f"plain.example:{scene.port}")]
    assert final == f"http://plain.example:{scene.port}/page"


@pytest.mark.parametrize("typed, name", list(REACHED.values()), ids=list(REACHED))
def test_a_fetch_reaches_a_name_that_is_not_ascii(scene, typed, name):
    body, final, _ctype = webtools._http_get(
        f"http://{typed}:{scene.port}/page", timeout=5
    )

    assert body == PAGE
    # One name: asked of the resolver, sent in `Host`, handed back.
    assert scene.names_asked() == [name]
    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.hits == [("GET", "/page", f"{name}:{scene.port}")]
    assert final == f"http://{name}:{scene.port}/page"


def test_web_fetch_hands_back_the_page_and_the_name_it_was_fetched_from(scene):
    result = webtools.web_fetch(f"http://{LIZI}.example:{scene.port}/{LIZI}")

    assert "hello from the stand-in" in result["content"]
    assert result["url"] == (
        f"http://xn--fsqu00a.example:{scene.port}/%E4%BE%8B%E5%AD%90"
    )
    assert scene.hits == [
        ("GET", "/%E4%BE%8B%E5%AD%90", f"xn--fsqu00a.example:{scene.port}")
    ]


@pytest.mark.parametrize("typed, name", list(REACHED.values()), ids=list(REACHED))
def test_a_probe_reaches_it_too(scene, typed, name):
    url = f"http://{typed}:{scene.port}/page"

    result = webtools.web_probe(url, timeout=5)

    assert (result["status"], result["exists"]) == (200, True)
    # The probe says which URL it was asked about, as it always did.
    assert result["url"] == url
    assert scene.names_asked() == [name]
    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.hits == [("HEAD", "/page", f"{name}:{scene.port}")]


@pytest.mark.parametrize("typed, name", list(REACHED.values()), ids=list(REACHED))
def test_a_head_asked_of_web_fetch_is_that_probe(scene, typed, name):
    """``web_fetch`` with ``method="HEAD"``: sent to the name the rules
    read, and handed back with the URL as it was typed. A ``GET`` hands back
    the URL it was sent to
    (`test_web_fetch_hands_back_the_page_and_the_name_it_was_fetched_from`)."""

    url = f"http://{typed}:{scene.port}/page"

    result = webtools.web_fetch(url, method="HEAD")

    assert result["url"] == url
    assert scene.hits == [("HEAD", "/page", f"{name}:{scene.port}")]


#: ``the URL as typed -> what `_ascii_url` hands on``. The first group is
#: returned as it is; the second is put together again from its parts.
AS_IT_IS = [
    "HTTP://plain.example/a?#",
    "HTTP://plain.example:080/a%20b?#",
    "HTTP://Plain.Example/a%41",
    "HTTP://pl%61in.example/a?#",
    "HTTP://plain.example/a\tb",
    "HTTP://plain.example/a\nb?#",
]
PUT_TOGETHER_AGAIN = {
    "HTTP://b%C3%BCcher.example:080/a?#": "http://xn--bcher-kva.example:080/a",
    "HTTP://b%C3%BCcher.example/a\tb?#frag": "http://xn--bcher-kva.example/ab#frag",
    "HTTP://b%C3%BCcher.Example/A%41?Q=%41#": (
        "http://xn--bcher-kva.example/A%41?Q=%41"
    ),
    "HTTP://plain.example/a b#": "http://plain.example/a%20b",
    "HTTP://plain.example:080/a b?#": "http://plain.example:080/a%20b",
    f"HTTP://{BUCHER}.example:080/a?": "http://xn--bcher-kva.example:080/a",
    f"HTTP://{BUCHER.upper()}.example/A?Q#F": "http://xn--bcher-kva.example/A?Q#F",
    "http://pla\tin.example/a b": "http://plain.example/a%20b",
    "http://plain.example/a\tb c?x\ny#z\rw": "http://plain.example/ab%20c?xy#zw",
    f"http://plain.example/{chr(0xFC)}?#": "http://plain.example/%C3%BC",
}


@pytest.mark.parametrize("url", AS_IT_IS, ids=ascii)
def test_a_url_in_ascii_whose_host_is_not_rewritten_is_handed_on_as_it_is(url):
    """Its scheme in capitals, an empty ``?`` and ``#``, an escape, and a
    tab or a line break, with which the request is then refused."""

    assert webtools._ascii_url(url) == url


@pytest.mark.parametrize("url", list(PUT_TOGETHER_AGAIN), ids=ascii)
def test_a_url_that_is_rewritten_is_put_together_again_from_its_parts(url):
    """More than the host or the escaped character changes: the scheme is
    in lower case, a tab or a line break is gone wherever it stood, and an
    empty ``?`` or ``#`` is dropped. The port is kept as written."""

    assert webtools._ascii_url(url) == PUT_TOGETHER_AGAIN[url]


@pytest.mark.parametrize("call", ["fetch", "probe"])
def test_a_tab_beside_a_host_written_in_escapes_is_dropped(scene, call):
    """The host is rewritten into its ASCII name, so the URL is put together
    again, and it goes out without the tab."""

    url = f"http://b%C3%BCch\ter.example:{scene.port}/p\tq"

    if call == "fetch":
        webtools._http_get(url, timeout=5)
    else:
        webtools.web_probe(url, timeout=5)

    assert scene.names_asked() == ["xn--bcher-kva.example"]
    assert [(path, host) for _method, path, host in scene.hits] == [
        ("/pq", f"xn--bcher-kva.example:{scene.port}")
    ]


def test_a_dot_after_a_name_in_ascii_is_left_as_it_was_typed(scene):
    """The dot after an international name is not kept
    (``REACHED["a_dot_after_the_name"]``): the name is written as the rules
    read it. A URL in ASCII is not rewritten at all, so its dot stays."""

    scene.names["plain.example."] = _PUBLIC

    _body, final, _ctype = webtools._http_get(
        f"http://plain.example.:{scene.port}/page", timeout=5
    )

    assert scene.names_asked() == ["plain.example."]
    assert scene.hits == [("GET", "/page", f"plain.example.:{scene.port}")]
    assert final == f"http://plain.example.:{scene.port}/page"


#: A tab or a line break in the host, and beside it what has the URL
#: rewritten for the request: a space, a character outside ASCII.
REWRITTEN_WITH_A_TAB = {
    "a_tab_and_a_space": "http://pla\tin.example:{port}/p q",
    "a_line_feed_and_a_space": "http://pla\nin.example:{port}/p q",
    "a_carriage_return_and_a_letter_outside_ascii": (
        "http://plain\r.example:{port}/p" + chr(0xE9)
    ),
}

#: The same in a URL that is otherwise plain ASCII, an escape included.
LEFT_WITH_A_TAB = {
    "a_tab": "http://pla\tin.example:{port}/p",
    "a_tab_and_an_escape": "http://pla\tin.example:{port}/p%20q",
    "a_line_feed": "http://pla\nin.example:{port}/p",
}


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(REWRITTEN_WITH_A_TAB))
def test_a_tab_in_a_url_that_is_rewritten_is_dropped(scene, form, call):
    """``urlsplit`` drops a tab and a line break wherever they stand, as a
    browser does, and the rules read a URL through it. So where a URL is
    put together again for the request, it goes out without them, under the
    name the rules read. `_http_get` did this since R1-NET-8; a probe has
    since this change. 1.0.2 refused every such URL."""

    url = REWRITTEN_WITH_A_TAB[form].format(port=scene.port)
    assert egress.domain_of(url) == "plain.example"

    if call == "fetch":
        webtools._http_get(url, timeout=5)
    else:
        webtools.web_probe(url, timeout=5)

    assert scene.names_asked() == ["plain.example"]
    assert [host for _method, _path, host in scene.hits] == [
        f"plain.example:{scene.port}"
    ]


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(LEFT_WITH_A_TAB))
def test_a_tab_in_a_url_left_as_typed_is_refused(scene, form, call):
    """Not a rule anyone chose: a URL in plain ASCII is handed on as it was
    typed, and the client reads no host in an authority with a tab in it."""

    url = LEFT_WITH_A_TAB[form].format(port=scene.port)

    with pytest.raises(webtools.UnsupportedURL):
        if call == "fetch":
            webtools._http_get(url, timeout=5)
        else:
            webtools.web_probe(url, timeout=5)

    assert scene.asked == []
    assert scene.dialled == []
    assert scene.hits == []


def test_a_tab_in_a_redirects_location_is_dropped():
    assert (
        webtools._redirect_target("http://a.example/x", "http://pla\tin.example/y")
        == "http://plain.example/y"
    )


#: ``NO_PROXY`` -> whether the request for ``LIZI.example`` goes out directly.
NO_PROXY_READS = {
    "the_name_in_its_own_characters": (f"{LIZI}.example", False),
    "the_ascii_name": ("xn--fsqu00a.example", True),
    "a_suffix_of_the_ascii_name": ("example", True),
}


@pytest.mark.parametrize(
    "listed, direct", list(NO_PROXY_READS.values()), ids=list(NO_PROXY_READS)
)
def test_no_proxy_is_read_against_the_ascii_name(scene, monkeypatch, listed, direct):
    """The proxy is chosen for the URL as it is written for the request, so
    an entry of ``NO_PROXY`` exempts an international host where it is that
    host's ASCII name, or a suffix of it. The stand-in is the proxy too: a
    request it is sent as a proxy names the whole URL in its request line."""

    scene.names["proxy.example"] = _PUBLIC
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, f"http://proxy.example:{scene.port}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, listed)

    body, final, _ctype = webtools._http_get(
        f"http://{LIZI}.example:{scene.port}/page", timeout=5
    )

    assert body == PAGE
    there = f"xn--fsqu00a.example:{scene.port}"
    assert final == f"http://{there}/page"
    if direct:
        assert scene.names_asked() == ["xn--fsqu00a.example"]
        assert scene.hits == [("GET", "/page", there)]
    else:
        # Checked under its own name, then handed to the proxy.
        assert scene.names_asked() == ["xn--fsqu00a.example", "proxy.example"]
        assert scene.hits == [("GET", f"http://{there}/page", there)]


@pytest.mark.parametrize("kind", ["keeps", "lowers"])
def test_a_capital_the_codecs_fold_two_ways_is_dialled_as_the_rules_read_it(
    scene, kind
):
    """R9-LINUX-2: where the codec keeps a Cherokee capital, the resolver was
    asked for the name with its capitals, which no rule is stored with."""

    with _linux._codec_that(kind):
        body, final, _ctype = webtools._http_get(
            f"http://{CHEROKEE}.example:{scene.port}/page", timeout=5
        )

    assert body == PAGE
    assert scene.names_asked() == ["xn--kz9ac.example"]
    assert scene.hits == [("GET", "/page", f"xn--kz9ac.example:{scene.port}")]
    assert final == f"http://xn--kz9ac.example:{scene.port}/page"


# -- what the rules and the guard make of it -----------------------------------


@pytest.mark.parametrize("call", ["fetch", "probe"])
def test_an_inner_address_behind_such_a_name_is_refused(scene, call):
    url = f"http://{LIZI}.inner.example:{scene.port}/page"

    with pytest.raises(webtools.SSRFBlocked) as refusal:
        if call == "fetch":
            webtools._http_get(url, timeout=5)
        else:
            webtools.web_probe(url, timeout=5)

    # Named as it was checked and would have been dialled.
    assert "xn--fsqu00a.inner.example" in str(refusal.value)
    assert scene.names_asked() == ["xn--fsqu00a.inner.example"]
    assert scene.dialled == []
    assert scene.hits == []


@pytest.mark.parametrize("granted", [f"{LIZI}.example", "xn--fsqu00a.example"])
def test_a_grant_for_the_name_opens_it_however_either_is_written(
    scene, monkeypatch, granted
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    assert egress.grant_domain(granted) == "xn--fsqu00a.example"

    body, _final, _ctype = webtools._http_get(
        f"http://{LIZI}.example:{scene.port}/page", timeout=5
    )

    assert body == PAGE
    assert scene.hits == [("GET", "/page", f"xn--fsqu00a.example:{scene.port}")]


@pytest.mark.parametrize("call", ["fetch", "probe"])
def test_without_a_grant_nothing_is_asked_or_dialled(scene, monkeypatch, call):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    url = f"http://{LIZI}.example:{scene.port}/page"

    with pytest.raises(egress.EgressBlocked) as refusal:
        if call == "fetch":
            webtools._http_get(url, timeout=5)
        else:
            webtools.web_probe(url, timeout=5)

    assert "xn--fsqu00a.example" in str(refusal.value)
    assert scene.asked == []
    assert scene.dialled == []


@pytest.mark.parametrize("case", list(LEFT_AS_TYPED))
def test_a_url_left_as_typed_is_not_sent(scene, case):
    """Refused as a URL these tools do not request, before anything is
    resolved: for a host that is not ASCII (R9-IDN-3), or for naming no host
    a request can be sent to. Until R9-IDN-3 which refusal it met, or the
    ``UnicodeEncodeError`` where the ``Host`` header is put together, was
    the interpreter's parser's business, and the resolver had been asked.
    ``tests/test_r9_idn_a_host_left_out_of_ascii_is_not_requested.py`` holds
    the forms that were sent."""

    # Any of them, read some other way, would name a host that answers.
    scene.names.update({"evil.example": _PUBLIC, "xn--fsqu00a": _PUBLIC})

    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(LEFT_AS_TYPED[case], timeout=5)

    assert scene.asked == []
    assert scene.dialled == []
    assert scene.hits == []


# -- with `requests` installed --------------------------------------------------


def test_requests_is_handed_the_name_the_rules_read(opted_out):
    """R7-LEAD-5: with the address check opted out, ``requests`` carries a
    hop every client reads one host in. Such a name used to go through
    urllib, because ``requests`` spells a sharp s by IDNA 2008 and the rules
    read ``fass``. Written as the rules read it, there is one name to read.
    """

    handed, dialled = opted_out

    body, final, _ctype = webtools._http_get(
        f"http://fa{SHARP_S}.example:8080/x", timeout=5
    )

    assert body == b"from-requests"
    assert [sent for sent, _headers in handed] == ["http://fass.example:8080/x"]
    assert final == "http://fass.example:8080/x"
    assert dialled == []


def test_requests_is_not_handed_a_url_left_as_typed(opted_out):
    handed, dialled = opted_out
    url = f"http://{LIZI}.example\\.evil.example/x"

    # R9-IDN-3: refused for its host; it failed in the client before.
    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(url, timeout=5)

    assert handed == []
    assert dialled == []


# -- TLS -----------------------------------------------------------------------

_needs_openssl = pytest.mark.skipif(
    shutil.which("openssl") is None,
    reason="mints its throwaway CA with the openssl CLI",
)

# The extensions Python's default context insists on since 3.13
# (VERIFY_X509_STRICT).
_CA_CNF = """[req]
distinguished_name = dn
x509_extensions = ca
prompt = no
[dn]
CN = openai4s R1-NET-11 throwaway CA
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""

_LEAF_CNF = """[req]
distinguished_name = dn
prompt = no
[dn]
CN = public.example
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:public.example
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
"""


def _mint(directory: Path, leaf_cnf: str) -> dict[str, Path]:
    """A throwaway CA, and a leaf it signs as ``leaf_cnf`` describes."""

    (directory / "ca.cnf").write_text(_CA_CNF, encoding="utf-8")
    (directory / "leaf.cnf").write_text(leaf_cnf, encoding="utf-8")

    def run(*args: str) -> None:
        subprocess.run(
            ["openssl", *args],
            check=True,
            capture_output=True,
            cwd=directory,
            timeout=60,
        )

    run(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
        *("-config", "ca.cnf", "-keyout", "ca-key.pem", "-out", "ca.pem"),
    )
    run(
        *("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", "leaf.cnf"),
        *("-keyout", "leaf-key.pem", "-out", "leaf.csr"),
    )
    run(
        *("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem"),
        *("-set_serial", "2", "-days", "2", "-extfile", "leaf.cnf"),
        *("-extensions", "leaf", "-out", "leaf.pem"),
    )
    return {
        "ca": directory / "ca.pem",
        "cert": directory / "leaf.pem",
        "key": directory / "leaf-key.pem",
    }


class _Served:
    """What one HTTPS stand-in was greeted as, and what it was asked for."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.greeted: list[str | None] = []
        self.hits: list[tuple] = []


@pytest.fixture
def https_stand_in(scene, tmp_path, monkeypatch):
    """``serve(names)``: an HTTPS server on loopback, reached like `scene`'s,
    whose certificate names ``names`` and is signed by a CA the fetch trusts.
    """

    servers = []

    def serve(names: list[str]) -> _Served:
        leaf = _LEAF_CNF.replace("CN = public.example", f"CN = {names[0]}")
        leaf = leaf.replace(
            "subjectAltName = DNS:public.example",
            "subjectAltName = " + ", ".join(f"DNS:{name}" for name in names),
        )
        assert "public.example" not in leaf and names[-1] in leaf
        pki = _mint(tmp_path, leaf)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                served.hits.append((self.path, self.headers.get("Host")))
                body = b"verified-ok"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        served = _Served(httpd.server_address[1])
        scene.ports.add(served.port)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pki["cert"], pki["key"])
        context.sni_callback = lambda _sock, name, _context: served.greeted.append(name)
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        servers.append((httpd, thread))
        # The throwaway CA is the whole trust store of this fetch.
        monkeypatch.delenv("SSL_CERT_DIR", raising=False)
        monkeypatch.setenv("SSL_CERT_FILE", str(pki["ca"]))
        monkeypatch.setattr(tls_trust, "_apple_roots", "")
        return served

    try:
        yield serve
    finally:
        for httpd, thread in servers:
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)


@_needs_openssl
@pytest.mark.parametrize(
    "typed, name",
    [REACHED[case] for case in ("chinese", "latin_1", "a_sharp_s")],
    ids=["chinese", "latin_1", "a_sharp_s"],
)
def test_tls_greets_and_verifies_the_name_that_was_checked(
    scene, https_stand_in, typed, name
):
    """The name in the handshake, the name the certificate is verified for
    and the name in ``Host`` are the one the resolver was asked for."""

    served = https_stand_in(
        ["xn--fsqu00a.example", "xn--bcher-kva.example", "strasse.example"]
    )

    result = webtools.web_fetch(
        f"https://{typed}:{served.port}/x", fmt="text", timeout=10
    )

    assert result["content"] == "verified-ok"
    assert result["url"] == f"https://{name}:{served.port}/x"
    assert served.greeted == [name]
    assert served.hits == [("/x", f"{name}:{served.port}")]
    assert scene.names_asked() == [name]
    assert scene.dialled == [(_PUBLIC, served.port)]


@_needs_openssl
def test_a_certificate_that_names_another_host_is_refused(scene, https_stand_in):
    """Verification is for the name that was written, and it is not relaxed:
    a server reached at the checked address with a trusted certificate for
    some other name is turned away."""

    served = https_stand_in(["other.example"])

    with pytest.raises(Exception) as refusal:  # noqa: PT011 - any TLS failure
        webtools.web_fetch(
            f"https://{LIZI}.example:{served.port}/x", fmt="text", timeout=10
        )

    assert tls_trust.certificate_failure(refusal.value) is not None, refusal.value
    assert served.greeted == ["xn--fsqu00a.example"]
    assert served.hits == []
