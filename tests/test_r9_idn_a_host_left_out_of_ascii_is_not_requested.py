"""R9-IDN-3: a host that could not be written in ASCII is not requested.

R9-IDN-1 and R9-IDN-2 write a host that is not ASCII as the network rules
read it, where the host is a plain name and a port. Any other such host was
left as it was typed and handed on, and what became of it was decided
further down, after the rules and the resolver had been asked about it:

* most were refused by the guard for reading two ways, or failed where the
  ``Host`` header is put together (``UnicodeEncodeError``: ``http.client``
  writes a header in Latin-1);
* the rest, all within Latin-1, were dialled, and named to the server in
  raw bytes no server is called by: a name with an escaped letter beside
  it, an escaped percent sign, a percent sign that starts no escape, a
  no-break space or a character like ``!`` in it, or a port after an escaped
  colon; and a name in ASCII with a no-break space beside its port, which
  ``int`` reads past.

Measured on the commit before this one with a resolver that answers every
name and each socket landed on a loopback stand-in: 53 forms listed by the
two earlier files, and a sweep of every character of Latin-1, typed and in
escapes, in five places of an authority (the numbers are in the commit).

Now a hop the client would name in characters that are not ASCII, once it
has been written for the request, is refused first: before the rules are
asked, before anything is resolved, and with nothing sent. A redirect to
such a host is refused where it would have been followed.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``: a patched
``getaddrinfo`` answers the names, and a patched ``socket.connect`` lands
the one stand-in address on a loopback server's own ports and refuses
anything else.
"""

from __future__ import annotations

import re
import socket
import urllib.request

import pytest

from openai4s import egress, webtools
from tests import test_r9_idn_a_fetch_dials_the_name_the_rules_read as idn
from tests import (
    test_r9_idn_a_host_in_escapes_or_a_redirect_is_dialled_by_that_name_too as idn2,
)

scene = idn.scene
opted_out = idn.opted_out

LIZI, BUCHER = idn.LIZI, idn.BUCHER
#: What this refusal says and no other does.
NOT_IN_ASCII = "not written in ASCII"
LIZI_IN_ESCAPES = "%E4%BE%8B%E5%AD%90"
NO_BREAK_SPACE = chr(0xA0)

#: Forms of ``ESCAPES_LEFT`` whose host is ASCII: not this refusal's business.
IN_ASCII = {"an_escaped_letter_alone", "an_escaped_colon_alone"}


def _forms() -> dict[str, str]:
    """Every form the two earlier files leave as typed, with a name outside
    Latin-1 and with one within it."""

    forms: dict[str, str] = {}
    for label, word in (("outside_latin_1", LIZI), ("within_latin_1", BUCHER)):
        for name, url in idn.LEFT_AS_TYPED.items():
            forms[f"{name}:{label}"] = url.replace(LIZI, word)
        for name, url in idn2.ESCAPES_LEFT.items():
            if LIZI_IN_ESCAPES in url:
                forms[f"in_escapes:{name}:{label}"] = url.replace(
                    LIZI_IN_ESCAPES, idn2._in_escapes(word)
                )
    for name, url in idn2.ESCAPES_LEFT.items():
        if LIZI_IN_ESCAPES not in url and name not in IN_ASCII:
            forms[f"in_escapes:{name}"] = url
    return forms


FORMS = _forms()


def _on_the_stand_in(url: str, port: int) -> str:
    """``url`` with the stand-in's port, where the form has no port of its
    own: sent as it was typed, that is where it would have landed."""

    scheme, _, rest = url.partition("://")
    authority, slash, path = rest.partition("/")
    if ":" in authority or "]" in authority or "%3A" in authority:
        return url
    return f"{scheme}://{authority}:{port}{slash}{path}"


class _EveryName(dict):
    """Any name resolves to the stand-in, so nothing is unsent for want of
    an address."""

    def get(self, _name, _default=None):
        return idn._PUBLIC


@pytest.fixture
def asked_of_the_rules(monkeypatch):
    """The URLs the egress check was asked about, first hop or redirect."""

    asked: list[str] = []
    check_url, check_hop = egress.check_url, egress.check_redirect_hop

    def first(url, *args, **kwargs):
        asked.append(url)
        return check_url(url, *args, **kwargs)

    def hop(url, *args, **kwargs):
        asked.append(url)
        return check_hop(url, *args, **kwargs)

    monkeypatch.setattr(egress, "check_url", first)
    monkeypatch.setattr(egress, "check_redirect_hop", hop)
    return asked


def _request(call: str, url: str):
    if call == "fetch":
        return webtools._http_get(url, timeout=5)
    return webtools.web_probe(url, timeout=5)


def test_the_forms_are_the_ones_measured():
    """So a form added to either list is looked at before it lands here."""

    assert len(FORMS) == 63
    assert all(webtools._ascii_url(url) == url for url in FORMS.values())
    assert not any(url.isascii() and "%" not in url for url in FORMS.values())


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(FORMS))
def test_a_host_left_out_of_ascii_is_refused_before_anything_is_asked(
    scene, asked_of_the_rules, form, call
):
    scene.names = _EveryName()
    url = _on_the_stand_in(FORMS[form], scene.port)

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        _request(call, url)

    assert NOT_IN_ASCII in str(refusal.value)
    assert asked_of_the_rules == []
    assert scene.asked == []
    assert scene.dialled == []
    assert scene.hits == []


#: Forms that were dialled, with ``Host`` in raw bytes; ``{port}`` is the
#: stand-in's. The last is a name in ASCII: ``int`` reads past the space.
SENT_IN_RAW_BYTES = {
    "an_escaped_letter_beside_the_name": f"http://{BUCHER}%65.example:{{port}}/page",
    "a_no_break_space_in_the_name": (
        f"http://{BUCHER}{NO_BREAK_SPACE}x.example:{{port}}/page"
    ),
    "an_exclamation_mark_in_the_name": f"http://{BUCHER}!x.example:{{port}}/page",
    "an_escaped_letter_beside_escapes": "http://b%C3%BCcher%65.example:{port}/page",
    "an_escaped_percent_sign": "http://b%C3%BCcher%2541.example:{port}/page",
    "a_percent_sign_that_starts_no_escape": "http://b%C3%BCcher%zz.example:{port}/page",
    "a_port_after_an_escaped_colon": f"http://{BUCHER}.example%3A{{port}}/page",
    "a_port_after_an_escaped_colon_and_escapes": (
        "http://b%C3%BCcher.example%3A{port}/page"
    ),
    "a_no_break_space_before_a_port": (
        f"http://plain.example:{NO_BREAK_SPACE}{{port}}/page"
    ),
    "a_no_break_space_after_a_port": (
        f"http://plain.example:{{port}}{NO_BREAK_SPACE}/page"
    ),
}


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(SENT_IN_RAW_BYTES))
def test_what_went_out_named_in_raw_bytes_goes_out_no_more(
    scene, asked_of_the_rules, form, call
):
    """Each reached the stand-in, by GET and by HEAD, under a ``Host`` like
    ``b\\xfcchere.example:<port>`` or ``plain.example:\\xa0<port>``."""

    scene.names = _EveryName()
    url = SENT_IN_RAW_BYTES[form].format(port=scene.port)

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        _request(call, url)

    assert NOT_IN_ASCII in str(refusal.value)
    assert asked_of_the_rules == []
    assert scene.asked == []
    assert scene.dialled == []
    assert scene.hits == []


#: A port in digits that are not ASCII, after a name that is. ``int`` reads
#: them, and ``Host`` could not be written (``UnicodeEncodeError``) once the
#: rules and the resolver had been asked.
A_PORT_OUT_OF_ASCII = {
    "full_width_digits": f"http://plain.example:{chr(0xFF11)}0/x",
    "arabic_indic_digits": f"http://plain.example:{chr(0x0661)}0/x",
}


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(A_PORT_OUT_OF_ASCII))
def test_a_port_that_is_not_in_ascii_is_refused_first_too(
    scene, asked_of_the_rules, form, call
):
    scene.names = _EveryName()

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        _request(call, A_PORT_OUT_OF_ASCII[form])

    assert NOT_IN_ASCII in str(refusal.value)
    assert "port" in str(refusal.value)
    assert asked_of_the_rules == []
    assert scene.asked == []
    assert scene.dialled == []


@pytest.mark.parametrize("tool", ["web_fetch", "web_download"])
def test_the_tools_a_cell_calls_refuse_it_too(
    scene, asked_of_the_rules, tmp_path, tool
):
    """The refusal is what `web_fetch` and `web_download` raise, and a
    download leaves no file."""

    scene.names = _EveryName()
    url = f"http://{BUCHER}%65.example:{scene.port}/page"
    kept = tmp_path / "kept.bin"

    with pytest.raises(webtools.UnsupportedURL):
        if tool == "web_fetch":
            webtools.web_fetch(url)
        else:
            webtools.web_download(url, str(kept))

    assert asked_of_the_rules == []
    assert scene.dialled == []
    assert scene.hits == []
    assert not kept.exists()


def test_a_url_in_ascii_the_client_has_no_host_for_is_refused_as_it_was(scene):
    """Nothing about these changes: they are refused for what they are, by
    the check that follows."""

    scene.names = _EveryName()
    for url in (
        "http://plain.example:80x/",
        "http://[plain.example/",
        "http://plain .example/",
    ):
        with pytest.raises(webtools.UnsupportedURL) as refusal:
            webtools._http_get(url, timeout=5)

        assert "names no host and port" in str(refusal.value), url
    assert scene.asked == []
    assert scene.dialled == []


#: URLs ``urllib.request.Request`` refuses outright, so that there is no
#: host to ask the client for. What is typed is judged.
NOT_READ_BY_THE_CLIENT = {
    "brackets_around_a_name": f"http://[{LIZI}]/",
    "brackets_around_a_name_in_escapes": f"http://[{LIZI_IN_ESCAPES}]/",
    "a_user_before_brackets": f"http://user@[{LIZI}]/",
    "a_scheme_in_capitals": f"HTTP://[{LIZI}]/",
    "a_full_width_solidus": f"http://{LIZI}.example{chr(0xFF0F)}x/",
}


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize("form", list(NOT_READ_BY_THE_CLIENT))
def test_a_url_the_client_reads_no_host_out_of_is_judged_as_it_is_typed(
    scene, asked_of_the_rules, form, call
):
    url = NOT_READ_BY_THE_CLIENT[form]
    with pytest.raises(ValueError):
        urllib.request.Request(url)

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        _request(call, url)

    assert NOT_IN_ASCII in str(refusal.value)
    assert asked_of_the_rules == []
    assert scene.asked == []
    assert scene.dialled == []


def test_what_the_client_reads_is_judged_too(monkeypatch):
    """Should a client ever cut an authority somewhere else than it is cut
    here."""

    class ReadsAnotherHost:
        def __init__(self, _url):
            self.host = f"{BUCHER}.example"

    monkeypatch.setattr(webtools.urllib.request, "Request", ReadsAnotherHost)

    with pytest.raises(webtools.UnsupportedURL):
        webtools._require_ascii_host("http://plain.example/")


@pytest.mark.parametrize("tail", [f"?q={BUCHER}", f"#{BUCHER}", f"?{BUCHER}@x"])
def test_a_query_that_begins_without_a_slash_is_no_part_of_the_host(scene, tail):
    """The client ends an authority at ``?`` and ``#`` as well as ``/``."""

    body, _final, _ctype = webtools._http_get(
        f"http://plain.example:{scene.port}{tail}", timeout=5
    )

    assert body == idn.PAGE
    assert [host for _method, _path, host in scene.hits] == [
        f"plain.example:{scene.port}"
    ]


# -- a redirect ----------------------------------------------------------------


def _locations(port: int) -> dict[str, bytes]:
    """``Location`` headers, in the bytes a server sends, that name a host
    no hop is written in ASCII for."""

    return {
        "an_escaped_letter_beside_escapes": (
            f"http://b%C3%BCcher%65.example:{port}/x".encode("ascii")
        ),
        "an_escaped_letter_in_raw_utf_8": (
            f"http://{BUCHER}%65.example:{port}/x".encode("utf-8")
        ),
        # One byte for the letter, as a server that does not send UTF-8
        # writes it: escaped when it is read, and no name in UTF-8.
        "a_byte_of_latin_1": f"http://{BUCHER}.example:{port}/x".encode("latin-1"),
        "a_user_before_the_name": f"http://user@{LIZI}.example:{port}/x".encode(
            "utf-8"
        ),
    }


@pytest.mark.parametrize("form", list(_locations(0)))
def test_a_redirect_to_such_a_host_is_refused_where_it_would_be_followed(
    scene, asked_of_the_rules, form
):
    scene.names = _EveryName()
    first = idn2._moved_to(scene, _locations(scene.port)[form])

    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(first, timeout=5)

    # The hop that answered with the redirect, and nothing after it.
    assert asked_of_the_rules == [first]
    assert scene.names_asked() == ["plain.example"]
    assert scene.hits == [("GET", "/moved", f"plain.example:{scene.port}")]


# -- every character, wherever it is put ---------------------------------------

#: Beyond Latin-1: two letters, a digit ``int`` reads, spaces and stops the
#: codec folds or drops, a full-width digit and at-sign, the replacement
#: character and a character of two code units.
BEYOND_LATIN_1 = [
    0x0100,
    0x017F,
    0x0661,
    0x200B,
    0x200D,
    0x2028,
    0x3000,
    0x3002,
    0x4F8B,
    0xFF0E,
    0xFF11,
    0xFF20,
    0xFFFD,
    0x10000,
]


#: At least so many of the swept URLs are refused first, and so many reach
#: the stand-in. Measured, the same on Python 3.10 to 3.14: 1,457 and 717 of
#: the 2,956. On the commit before, 134 reached it under a ``Host`` out of
#: ASCII and 282 ended in a ``UnicodeError`` once something had been asked.
#: Since R9-PORT-1, 659 reach it: 58 of the 717 named a port that is not
#: written as one, and are refused for that.
SWEPT_AND_REFUSED_FIRST = 1400
SWEPT_AND_REACHED = 650


def _swept(port: int) -> list[str]:
    """Each character typed, and in the escapes of its UTF-8 bytes, in five
    places of an authority; and each byte above ASCII as one escape, which
    is no UTF-8."""

    urls: list[str] = []
    for point in [*range(0x100), *BEYOND_LATIN_1]:
        typed = chr(point)
        escaped = "".join(f"%{byte:02X}" for byte in typed.encode("utf-8"))
        for text in (typed, escaped):
            urls += [
                f"http://{BUCHER}{text}x.example:{port}/",
                f"http://plain{text}x.example:{port}/",
                f"http://plain.example:{text}{port}/",
                f"http://plain.example:{port}{text}/",
                f"http://{text}@plain.example:{port}/",
            ]
    for byte in range(0x80, 0x100):
        urls += [
            f"http://{BUCHER}%{byte:02X}x.example:{port}/",
            f"http://plain%{byte:02X}x.example:{port}/",
        ]
    return urls


def _in_ascii(url: str) -> bool:
    """Whether the authority of a swept URL is typed in ASCII, with no
    escape of a byte above it."""

    authority = re.match(r"http://([^/?#]*)", url).group(1)
    return authority.isascii() and not re.search(r"%[89A-Fa-f][0-9A-Fa-f]", authority)


@pytest.fixture
def any_port(scene, monkeypatch):
    """Whatever port a hop is dialled on lands on the stand-in, so what the
    hop names the server is seen. Loopback still, and nothing else."""

    def connect(sock, address):
        scene.dialled.append(tuple(address[:2]))
        if address[0] == idn._PUBLIC and sock.family == socket.AF_INET:
            return idn._REAL_CONNECT(sock, ("127.0.0.1", scene.port))
        raise ConnectionRefusedError("test: never dial off the stand-in")

    monkeypatch.setattr(socket.socket, "connect", connect)
    scene.names = _EveryName()
    return scene


def _sweep(scene, asked_of_the_rules, call: str) -> list[dict]:
    """What became of each swept URL: how the call ended, whether anything
    was asked of the rules or the resolver or dialled, and the ``Host`` of
    each request that reached the stand-in."""

    records = []
    for url in _swept(scene.port):
        for seen in (asked_of_the_rules, scene.asked, scene.dialled, scene.hits):
            del seen[:]
        try:
            _request(call, url)
            ended = "answered"
        except UnicodeError as exc:
            ended = f"UnicodeError: {exc!a}"
        except webtools.UnsupportedURL as exc:
            ended = "refused first" if NOT_IN_ASCII in str(exc) else "UnsupportedURL"
        except Exception as exc:  # noqa: BLE001 - every other ending is counted
            ended = type(exc).__name__
        records.append(
            {
                "url": url,
                "ended": ended,
                "asked": bool(asked_of_the_rules or scene.asked or scene.dialled),
                "named": [host or "" for _method, _path, host in scene.hits],
            }
        )
    return records


@pytest.mark.parametrize("call", ["fetch", "probe"])
def test_no_hop_is_named_to_a_server_out_of_ascii(any_port, asked_of_the_rules, call):
    """Whatever is typed, and wherever in the authority: nothing reaches a
    server under a ``Host`` that is not ASCII, nothing ends in a
    ``UnicodeError``, and the refusal comes before anything is asked."""

    records = _sweep(any_port, asked_of_the_rules, call)

    assert len(records) == 2956
    assert [
        ascii(record["url"])
        for record in records
        if not all(host.isascii() for host in record["named"])
    ] == []
    assert [
        (ascii(record["url"]), record["ended"])
        for record in records
        if record["ended"].startswith("UnicodeError")
    ] == []
    first = [record for record in records if record["ended"] == "refused first"]
    assert [ascii(record["url"]) for record in first if record["asked"]] == []
    # Only an authority that is not in ASCII is refused for it.
    assert [ascii(record["url"]) for record in first if _in_ascii(record["url"])] == []
    # And the sweep is not empty-handed either way.
    assert len(first) >= SWEPT_AND_REFUSED_FIRST
    assert sum(1 for record in records if record["named"]) >= SWEPT_AND_REACHED


# -- what the refusal says, and what it leaves alone ---------------------------


def test_the_refusal_repeats_nothing_of_the_url(scene):
    """The text before an ``@`` may be a password."""

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        webtools._http_get(f"http://hunter2@{LIZI}.example/", timeout=5)

    said = str(refusal.value)
    assert "hunter2" not in said
    assert LIZI not in said and "example" not in said
    assert "xn--" in said


def test_a_url_these_tools_do_not_request_is_what_it_is():
    """``UnsupportedURL``, with the other refusals made for a URL's form."""

    assert webtools._require_ascii_host("http://plain.example/") is None
    assert webtools._require_ascii_host("http://xn--fsqu00a.example:8080/") is None
    # In ASCII, and no host the client could dial: the next check's to
    # refuse, in its own words.
    assert webtools._require_ascii_host("http://plain.example:80x/") is None
    assert webtools._require_ascii_host("ftp://plain.example/") is None
    assert webtools._require_ascii_host("no url at all") is None
    with pytest.raises(webtools.UnsupportedURL):
        webtools._require_ascii_host(f"http://user@{LIZI}.example/")
    # ``UnicodeError`` is a ``ValueError`` too: the class is named.
    with pytest.raises(webtools.UnsupportedURL):
        webtools._require_ascii_host("http://b%FCcher.example/")
    with pytest.raises(webtools.UnsupportedURL):
        webtools._require_ascii_host(f"http://{chr(0xD800)}.example/")


def test_a_name_that_is_written_in_ascii_is_reached_as_before(scene):
    body, final, _ctype = webtools._http_get(
        f"http://{BUCHER}.example:{scene.port}/page", timeout=5
    )

    assert body == idn.PAGE
    assert final == f"http://xn--bcher-kva.example:{scene.port}/page"
    assert scene.hits == [("GET", "/page", f"xn--bcher-kva.example:{scene.port}")]


def test_a_host_in_ascii_with_an_escaped_letter_is_reached_as_before(scene):
    """R7-REV-1 reads it as the host it is fetched from; no character of it
    is outside ASCII."""

    scene.names["granted.example"] = idn._PUBLIC

    body, _final, _ctype = webtools._http_get(
        f"http://gr%61nted.example:{scene.port}/page", timeout=5
    )

    assert body == idn.PAGE
    assert scene.hits == [("GET", "/page", f"granted.example:{scene.port}")]


def test_requests_is_handed_no_such_url(opted_out):
    """With the address check opted out and ``requests`` installed."""

    handed, dialled = opted_out

    for url in (
        f"http://{BUCHER}%65.example:8080/x",
        "http://b%C3%BCcher%zz.example:8080/x",
        f"http://{LIZI}.example\\.evil.example/x",
    ):
        with pytest.raises(webtools.UnsupportedURL):
            webtools._http_get(url, timeout=5)

    assert handed == []
    assert dialled == []
