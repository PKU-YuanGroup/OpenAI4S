"""R9-IDN-2: a host written in escapes, or named by a redirect, is dialled
as the network rules read it too.

R9-IDN-1 writes a host that is not ASCII in ASCII where the URL holds the
characters themselves. A host's characters can also be written as the
percent-escapes of their UTF-8 bytes, and urllib decodes those before it
dials. That form reached it two ways:

* typed: ``http://b%C3%BCcher.example/``;
* from a redirect. A ``Location`` in raw UTF-8 is escaped when it is read
  (``_redirect_target``, R1-NET-8), and a server may send the escapes
  itself.

Either way the hop went out as it had before R9-IDN-1: a name within
Latin-1 was dialled and named in ``Host`` in raw bytes, and a name outside
it raised ``UnicodeEncodeError``, for a redirect after the hop before it had
been answered. An independent review of R9-IDN-1 found the redirect; the
typed form is the same hop. Measured on the commit before this one with
each socket landed on a loopback stand-in.

Now the escapes in an authority that spell text in UTF-8 are read as that
text, and the host is written as the rules read it, the way R9-IDN-1 writes
one. Only where every escape is a byte of a character that is not ASCII:
an escaped colon, slash, at-sign or letter is left, and so is the authority
it stands in.

Offline, like ``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``
whose stand-in this uses: a patched ``getaddrinfo`` answers the names, and
a patched ``socket.connect`` lands the one stand-in address on a loopback
server's own ports and refuses anything else.
"""

from __future__ import annotations

import urllib.parse

import pytest

from openai4s import egress, webtools
from tests import test_r9_idn_a_fetch_dials_the_name_the_rules_read as idn
from tests import (
    test_r9_linux_a_host_is_read_the_same_whatever_the_codec_lowers as _linux,
)

scene = idn.scene
https_stand_in = idn.https_stand_in
folding = idn.folding
opted_out = idn.opted_out

LIZI, BUCHER, CHEROKEE = idn.LIZI, idn.BUCHER, idn.CHEROKEE


def _in_escapes(text: str) -> str:
    """``text`` with each character that is not ASCII written as the escapes
    of its UTF-8 bytes."""

    return "".join(ch if ch.isascii() else urllib.parse.quote(ch) for ch in text)


def _twin(url: str) -> str:
    """``url`` with its authority in escapes and the rest as it was."""

    scheme, _, rest = url.partition("://")
    cut = min([at for at in map(rest.find, "/?#") if at != -1] or [len(rest)])
    return f"{scheme}://{_in_escapes(rest[:cut])}{rest[cut:]}"


def test_the_twin_of_a_url_is_its_host_in_escapes():
    """So the cases below are about the form they say they are."""

    assert _twin(f"http://{LIZI}.example:80/{LIZI}?q#f") == (
        f"http://%E4%BE%8B%E5%AD%90.example:80/{LIZI}?q#f"
    )
    assert _twin(f"http://{BUCHER}.example") == "http://b%C3%BCcher.example"
    assert _twin("http://plain.example/x") == "http://plain.example/x"


# -- how such a URL is written -------------------------------------------------


@pytest.mark.parametrize(
    "typed, written", list(idn.WRITTEN_AS.values()), ids=list(idn.WRITTEN_AS)
)
def test_a_host_in_escapes_is_written_as_the_host_in_characters_is(
    folding, typed, written
):
    twin = _twin(typed)
    assert twin != typed

    assert webtools._ascii_url(twin) == written
    host = urllib.parse.urlsplit(written).hostname
    # One name to the rules in the three of them.
    assert egress.domain_of(twin) == egress.domain_of(typed) == host
    assert egress.domain_of(written) == host


def test_escapes_in_small_letters_and_beside_the_characters_themselves(folding):
    assert webtools._ascii_url("http://%e4%be%8b%e5%ad%90.example/") == (
        "http://xn--fsqu00a.example/"
    )
    assert webtools._ascii_url(f"http://{LIZI[0]}%E5%AD%90.example/") == (
        "http://xn--fsqu00a.example/"
    )


def test_the_rest_of_a_url_in_ascii_is_left_as_it_was_typed(folding):
    """Only the authority is read. An escape, an empty query or a fragment
    after it is not written again."""

    assert webtools._ascii_url(
        "https://b%C3%BCcher.example:8443/a%2Fb/%E4%BE%8B?q=%20a+b(c)&r=b%C3%BC#f%41"
    ) == (
        "https://xn--bcher-kva.example:8443/a%2Fb/%E4%BE%8B?q=%20a+b(c)&r=b%C3%BC#f%41"
    )
    # R10-REV-6: a character a URL has no use for is written as its escape
    # there too, and the escapes that were typed stay as they are.
    assert webtools._ascii_url(
        "https://b%C3%BCcher.example:8443/a%2Fb/%E4%BE%8B?q=%20a|b{c}&r=b%C3%BC#f%41"
    ) == (
        "https://xn--bcher-kva.example:8443/a%2Fb/%E4%BE%8B"
        "?q=%20a%7Cb%7Bc%7D&r=b%C3%BC#f%41"
    )


@pytest.mark.parametrize(
    "url",
    [
        # Each comes back another way from being taken apart and put together.
        "HTTP://Example.org/a%20b?",
        "http://example.org/%E4%BE%8B#",
        "http://example.org?%41",
        "http://EXAMPLE.org./%7Bx%7D",
    ],
)
def test_a_url_in_ascii_with_an_escape_after_its_host_is_not_touched(folding, url):
    assert webtools._ascii_url(url) == url


@pytest.mark.parametrize(
    "typed", list(idn.LEFT_AS_TYPED.values()), ids=list(idn.LEFT_AS_TYPED)
)
def test_what_is_left_in_characters_is_left_in_escapes(folding, typed):
    twin = _twin(typed)

    assert webtools._ascii_url(twin) == twin


#: An authority with an escape in it that is left as it was typed.
ESCAPES_LEFT = {
    # Not UTF-8: a byte of Latin-1, half a character, a dot spelled in two
    # bytes, half a surrogate pair.
    "a_byte_of_latin_1": "http://b%FCcher.example/",
    "half_a_character": "http://%E4%BE.example/",
    "a_dot_in_two_bytes": "http://%E4%BE%8B%E5%AD%90%C0%AEexample/",
    "half_a_surrogate_pair": "http://%ED%A0%80.example/",
    # An escape of an ASCII character beside the others.
    "an_escaped_slash_too": "http://%E4%BE%8B%E5%AD%90%2Fx.example/",
    "an_escaped_colon_too": "http://%E4%BE%8B%E5%AD%90.example%3A80/",
    "an_escaped_at_too": "http://user%40%E4%BE%8B%E5%AD%90.example/",
    "an_escaped_letter_too": "http://%E4%BE%8B%E5%AD%90%65.example/",
    "an_escaped_percent_too": "http://%E4%BE%8B%E5%AD%90%2541.example/",
    "a_percent_that_starts_no_escape": "http://%E4%BE%8B%E5%AD%90%zz.example/",
    # Not a name and a port.
    "a_user_before_the_name": "http://user@%E4%BE%8B%E5%AD%90.example/",
    "the_name_before_an_at": "http://%E4%BE%8B%E5%AD%90.example@evil.example/",
    # A host in ASCII, where no escape is of a character outside it.
    "an_escaped_letter_alone": "http://gr%61nted.example/",
    "an_escaped_colon_alone": "http://127.0.0.1%3A8760/",
}


@pytest.mark.parametrize("url", list(ESCAPES_LEFT.values()), ids=list(ESCAPES_LEFT))
def test_any_other_escape_leaves_the_host_as_it_was_typed(folding, url):
    assert webtools._ascii_url(url) == url


# -- every character, and every place around a host ----------------------------


def _check_one_twin(typed: str) -> bool:
    """Whether the twin of ``typed`` was rewritten; asserts what must hold
    if it was, and that the two forms are written alike."""

    twin = _twin(typed)
    written = webtools._ascii_url(twin)
    in_characters = webtools._ascii_url(typed)
    if written == twin:
        # Left in escapes wherever it is left in characters.
        assert in_characters == typed, (typed, in_characters)
        return False
    assert written == in_characters != typed, (typed, twin, written)
    name = egress.domain_of(written)
    # In escapes it read one way too, as the name it is now written with.
    assert egress.domain_of(twin) == name, (twin, written)
    assert egress.reads_as(twin, webtools._dialled_host(twin)), twin
    return True


def test_every_character_is_written_alike_in_either_form(folding):
    letters = idn._characters_to_try()
    rewritten = 0
    for letter in letters:
        for host in (
            f"{letter}{LIZI}.example",
            f"{LIZI}{letter}x.example",
            f"a{letter}b.example",
            f"{LIZI}.example{letter}",
        ):
            rewritten += _check_one_twin(f"http://{host}{idn._PATH}")
    assert rewritten > len(letters)


def test_every_place_around_a_host_is_written_alike_in_either_form(folding):
    rewritten = 0
    for host in idn._HOSTS:
        for around, _port in idn._AROUND:
            rewritten += _check_one_twin(f"http://{around.format(host)}{idn._PATH}")
    assert rewritten > 40


def test_a_capital_that_came_later_is_written_the_same_under_either_codec():
    letters = _linux._later()
    written = {}
    for kind in ("keeps", "lowers"):
        with _linux._codec_that(kind):
            twins = [
                _twin(f"http://{letter}{LIZI}.example{idn._PATH}") for letter in letters
            ]
            written[kind] = [webtools._ascii_url(twin) for twin in twins]
            assert all(url.isascii() and "%" not in url for url in written[kind])
    assert written["keeps"] == written["lowers"]


# -- where a redirect points ---------------------------------------------------

BASE = "http://plain.example:8080/a/b"


def _as_the_client_hands_it(location: str) -> str:
    """A ``Location`` a server sent in raw UTF-8, as ``http.client`` hands
    header bytes back: read as Latin-1."""

    return location.encode("utf-8").decode("latin-1")


@pytest.mark.parametrize("form", ["raw_utf_8", "escapes"])
@pytest.mark.parametrize(
    "typed, name", list(idn.REACHED.values()), ids=list(idn.REACHED)
)
def test_a_redirect_target_names_its_host_as_the_rules_read_it(
    folding, typed, name, form
):
    location = f"http://{typed}:8080/landed"
    handed = (
        _as_the_client_hands_it(location) if form == "raw_utf_8" else _twin(location)
    )

    assert webtools._redirect_target(BASE, handed) == f"http://{name}:8080/landed"


def test_a_location_that_is_text_already_is_read_the_same(folding):
    # Not Latin-1, so not header bytes read back: decoded text.
    assert webtools._redirect_target(BASE, f"https://{LIZI}.example/{LIZI}") == (
        "https://xn--fsqu00a.example/%E4%BE%8B%E5%AD%90"
    )


def test_a_location_that_names_no_other_host_is_joined_as_before(folding):
    there = "http://xn--fsqu00a.example:8080/a/b"

    assert webtools._redirect_target(there, _as_the_client_hands_it(f"/c/{LIZI}")) == (
        "http://xn--fsqu00a.example:8080/c/%E4%BE%8B%E5%AD%90"
    )
    assert webtools._redirect_target(BASE, "https://other.example/x?y=%41#z") == (
        "https://other.example/x?y=%41#z"
    )
    assert webtools._redirect_target(BASE, "../c?d=%E4%BE%8B") == (
        "http://plain.example:8080/c?d=%E4%BE%8B"
    )


def test_a_location_whose_host_cannot_be_written_stays_in_escapes(folding):
    """As R1-NET-8 left it: nothing is guessed about bytes that are not a
    name in UTF-8."""

    assert webtools._redirect_target(
        BASE, _as_the_client_hands_it(f"http://user@{LIZI}.example/")
    ) == ("http://user@%E4%BE%8B%E5%AD%90.example/")
    # One byte of Latin-1, as a server that does not send UTF-8 writes it.
    assert webtools._redirect_target(BASE, f"http://{BUCHER}.example/") == (
        "http://b%FCcher.example/"
    )


# -- the request that goes out -------------------------------------------------


def _moved_to(scene, location: bytes) -> str:
    """A URL on the stand-in that answers 302 with this ``Location``."""

    scene.redirects["/moved"] = location
    return f"http://plain.example:{scene.port}/moved"


def _location(there: str, form: str) -> bytes:
    if form == "raw_utf_8":
        return there.encode("utf-8")
    return _twin(there).encode("ascii")


@pytest.mark.parametrize("form", ["raw_utf_8", "escapes"])
@pytest.mark.parametrize(
    "typed, name", list(idn.REACHED.values()), ids=list(idn.REACHED)
)
def test_a_redirect_to_such_a_name_is_followed_under_that_name(
    scene, typed, name, form
):
    there = f"http://{typed}:{scene.port}/landed"

    body, final, _ctype = webtools._http_get(
        _moved_to(scene, _location(there, form)), timeout=5
    )

    assert body == idn.PAGE
    # One name for the second hop: asked of the resolver, sent in `Host`,
    # handed back.
    assert scene.names_asked() == ["plain.example", name]
    assert scene.dialled == [(idn._PUBLIC, scene.port)] * 2
    assert scene.hits == [
        ("GET", "/moved", f"plain.example:{scene.port}"),
        ("GET", "/landed", f"{name}:{scene.port}"),
    ]
    assert final == f"http://{name}:{scene.port}/landed"


@pytest.mark.parametrize("call", ["fetch", "probe"])
@pytest.mark.parametrize(
    "typed, name", list(idn.REACHED.values()), ids=list(idn.REACHED)
)
def test_a_host_typed_in_escapes_is_reached(scene, typed, name, call):
    url = _twin(f"http://{typed}:{scene.port}/page")

    if call == "fetch":
        body, final, _ctype = webtools._http_get(url, timeout=5)
        assert body == idn.PAGE
        assert final == f"http://{name}:{scene.port}/page"
    else:
        result = webtools.web_probe(url, timeout=5)
        assert (result["status"], result["exists"]) == (200, True)

    assert scene.names_asked() == [name]
    assert scene.dialled == [(idn._PUBLIC, scene.port)]
    verb = "GET" if call == "fetch" else "HEAD"
    assert scene.hits == [(verb, "/page", f"{name}:{scene.port}")]


@pytest.mark.parametrize("kind", ["keeps", "lowers"])
def test_a_redirect_to_a_capital_the_codecs_fold_two_ways(scene, kind):
    there = f"http://{CHEROKEE}.example:{scene.port}/landed"

    with _linux._codec_that(kind):
        body, final, _ctype = webtools._http_get(
            _moved_to(scene, there.encode("utf-8")), timeout=5
        )

    assert body == idn.PAGE
    assert scene.names_asked() == ["plain.example", "xn--kz9ac.example"]
    assert scene.hits[1] == ("GET", "/landed", f"xn--kz9ac.example:{scene.port}")
    assert final == f"http://xn--kz9ac.example:{scene.port}/landed"


# -- what the rules and the guard make of the second hop ------------------------


@pytest.mark.parametrize("form", ["raw_utf_8", "escapes"])
def test_a_redirect_to_an_inner_address_behind_such_a_name_is_refused(scene, form):
    there = f"http://{LIZI}.inner.example:{scene.port}/landed"

    with pytest.raises(webtools.SSRFBlocked) as refusal:
        webtools._http_get(_moved_to(scene, _location(there, form)), timeout=5)

    # Named as it was checked and would have been dialled.
    assert "xn--fsqu00a.inner.example" in str(refusal.value)
    assert scene.names_asked() == ["plain.example", "xn--fsqu00a.inner.example"]
    assert scene.dialled == [(idn._PUBLIC, scene.port)]
    assert scene.hits == [("GET", "/moved", f"plain.example:{scene.port}")]


@pytest.mark.parametrize("form", ["raw_utf_8", "escapes"])
def test_the_rules_are_asked_about_the_name_the_second_hop_dials(
    scene, monkeypatch, form
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    egress.grant_domain("plain.example")
    there = f"http://{LIZI}.example:{scene.port}/landed"
    url = _moved_to(scene, _location(there, form))

    with pytest.raises(egress.EgressBlocked) as refusal:
        webtools._http_get(url, timeout=5)

    assert "xn--fsqu00a.example" in str(refusal.value)
    assert scene.names_asked() == ["plain.example"]
    assert scene.hits == [("GET", "/moved", f"plain.example:{scene.port}")]

    # A grant typed in the characters is a grant for that name.
    assert egress.grant_domain(f"{LIZI}.example") == "xn--fsqu00a.example"
    body, final, _ctype = webtools._http_get(url, timeout=5)

    assert body == idn.PAGE
    assert final == f"http://xn--fsqu00a.example:{scene.port}/landed"
    assert scene.hits[-1] == ("GET", "/landed", f"xn--fsqu00a.example:{scene.port}")


# -- TLS, and `requests` --------------------------------------------------------


@idn._needs_openssl
@pytest.mark.parametrize("form", ["raw_utf_8", "escapes"])
def test_tls_greets_the_name_a_redirect_was_checked_under(scene, https_stand_in, form):
    served = https_stand_in(["xn--bcher-kva.example"])
    there = f"https://{BUCHER}.example:{served.port}/x"

    result = webtools.web_fetch(
        _moved_to(scene, _location(there, form)), fmt="text", timeout=10
    )

    assert result["content"] == "verified-ok"
    assert result["url"] == f"https://xn--bcher-kva.example:{served.port}/x"
    assert served.greeted == ["xn--bcher-kva.example"]
    assert served.hits == [("/x", f"xn--bcher-kva.example:{served.port}")]
    assert scene.names_asked() == ["plain.example", "xn--bcher-kva.example"]


def test_requests_is_handed_a_host_typed_in_escapes_as_the_rules_read_it(opted_out):
    """R7-LEAD-5: ``requests`` keeps an escape in a host, so such a URL went
    through urllib. Written as the rules read it, there is one name to read.
    """

    handed, dialled = opted_out

    body, final, _ctype = webtools._http_get(
        f"http://fa{urllib.parse.quote(idn.SHARP_S)}.example:8080/x", timeout=5
    )

    assert body == b"from-requests"
    assert [sent for sent, _headers in handed] == ["http://fass.example:8080/x"]
    assert final == "http://fass.example:8080/x"
    assert dialled == []
