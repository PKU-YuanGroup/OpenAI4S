"""R7-LEAD-8: a network rule is stored as the text it would be stored as again.

``egress.rule_pattern`` stores a rule typed for ``request_network_access``
under the host it names. Four kinds of text came back different when they
were stored a second time, and what was stored the first time named no host
a request can name: an allow typed that way opened nothing.

* A dot before an international name in a URL, or after an ``@``. The IDNA
  codec takes that dot for an empty label and refuses the whole name, so
  ``https://.<name>/`` came back raw, where every other spelling of the name
  is stored in its ASCII form.
* A space and a dot after a name with a colon behind them
  (``example.org .:443``). The dot went and the space stayed.
* A character a screen shows nothing for, written as an escape in a URL's
  host (``https://%E2%80%8B.example.org/``). Typed, such a character is
  dropped (R6-REV-7). Decoded from an escape it was kept wherever it made
  the codec refuse the name: as a label of its own, or a direction mark.
* A URL with an input method's stop in its scheme, where a dot may stand,
  and a wildcard in its path. It was kept whole, as a glob; R5-REV-2 stores
  a URL as its host whatever follows it.

That storing settles at once is what the sweeps of R6 state. Their alphabet
holds no letter outside ASCII and none of their texts is longer than three
pieces, and they reached none of these. The sweeps here are every text of up
to three pieces from a wider alphabet, and every text of up to five from the
pieces the four kinds are made of.

Only a rule is read differently. A request for one of these is asked about
as written, as before: no client dials a name with an empty label or a
direction mark in it.
"""

from __future__ import annotations

import itertools
import urllib.parse

import pytest

from openai4s import egress

STOP = chr(0x3002)
HALF_STOP = chr(0xFF61)
U_UMLAUT = chr(0xFC)
BUCHER = "b" + U_UMLAUT + "cher.example"
#: A zero-width space and a left-to-right mark, as a URL escapes them.
ZERO_WIDTH = "%E2%80%8B"
MARK = "%E2%80%8E"

#: ``(a name as written, the name a client dials for it)``.
NAMES = [
    (U_UMLAUT, "xn--tda"),
    (BUCHER, "xn--bcher-kva.example"),
    ("B" + chr(0xDC) + "CHER.Example", "xn--bcher-kva.example"),
]

#: What may stand before a host's name in a URL and is no part of it.
BEFORE = [
    ".",
    "..",
    STOP,
    chr(0xFF0E),
    "%2e",
    "%2E",
    "%E3%80%82",
    "." + STOP,
    " .",
    ". .",
]


@pytest.mark.parametrize("written, dialled", NAMES, ids=[d for _w, d in NAMES])
@pytest.mark.parametrize("before", BEFORE, ids=[ascii(b) for b in BEFORE])
def test_a_dot_before_an_international_host_is_dropped_like_any_other(
    written, dialled, before
):
    for typed in (
        "https://" + before + written + "/",
        "http://" + before + written,
        "https://" + before + written + ":443/a/page?q=1",
        "https://user@" + before + written + "/",
    ):
        assert egress.rule_pattern(typed) == dialled, ascii(typed)


@pytest.mark.parametrize("written, dialled", NAMES, ids=[d for _w, d in NAMES])
@pytest.mark.parametrize("before", [".", "..", STOP, "." + STOP])
def test_so_is_one_before_a_name_that_follows_an_at_sign(written, dialled, before):
    assert egress.rule_pattern("user@" + before + written) == dialled
    assert egress.rule_pattern("user@" + before + written + ":443") == dialled


@pytest.mark.parametrize("code", [0x2024, 0x2025, 0x2026, 0xFE30, 0xFE52])
def test_a_dot_the_codec_makes_of_another_form_still_goes_from_before_a_name(code):
    """A one-dot leader, an ellipsis, a small full stop: dots to the IDNA codec.

    It folds them after the name was read here, so the dot is dropped from
    what the codec gives back, as it was before R7-LEAD-8.
    """

    for typed in (
        chr(code) + "example.org",
        "https://" + chr(code) + "example.org/",
        "user@" + chr(code) + "example.org",
    ):
        assert egress.rule_pattern(typed) == "example.org", ascii(typed)


@pytest.mark.parametrize("written, dialled", NAMES, ids=[d for _w, d in NAMES])
def test_the_spellings_that_were_right_stay_as_they_were(written, dialled):
    for typed in (
        written,
        "." + written,
        STOP + written,
        written + ".",
        "https://" + written + "/",
        "https://" + written + ".:443/x",
        dialled,
        "https://." + dialled + "/",
    ):
        assert egress.rule_pattern(typed) == dialled, ascii(typed)


def test_a_name_the_codec_cannot_spell_is_still_kept_as_written():
    """Nothing dials it, and it is stored once: as it was typed."""

    long_label = U_UMLAUT * 70
    for typed in (long_label + ".example", "https://." + long_label + ".example/"):
        stored = egress.rule_pattern(typed)
        assert not stored.isascii(), ascii(typed)
        assert egress.rule_pattern(stored) == stored


@pytest.mark.parametrize(
    "typed, stored",
    [
        ("example.org .:", "example.org"),
        ("example.org .:443", "example.org"),
        ("example.org. .:", "example.org"),
        ("example.org  .:", "example.org"),
        ("user@example.org .:443", "example.org"),
        # As before: the codec's own reading drops that space.
        (BUCHER + " .:", "xn--bcher-kva.example"),
    ],
)
def test_a_space_before_the_dot_that_ends_a_name_goes_with_it(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored


@pytest.mark.parametrize(
    "typed, stored",
    [
        ("https://" + ZERO_WIDTH + ".example.org/", "example.org"),
        ("https://example.org." + ZERO_WIDTH + "/", "example.org"),
        ("https://example.org." + ZERO_WIDTH + ":443/a", "example.org"),
        ("https://a" + MARK + "b.example/", "ab.example"),
        ("https://" + MARK + "example.org/", "example.org"),
        ("https://" + ZERO_WIDTH + "." + BUCHER + "/", "xn--bcher-kva.example"),
        ("https://" + BUCHER + "." + ZERO_WIDTH + "/", "xn--bcher-kva.example"),
    ],
)
def test_an_escaped_character_no_screen_shows_is_dropped_as_a_typed_one_is(
    typed, stored
):
    assert egress.rule_pattern(typed) == stored
    # The same text with the character itself in it (R6-REV-7).
    assert egress.rule_pattern(urllib.parse.unquote(typed)) == stored


@pytest.mark.parametrize("stop", [STOP, HALF_STOP], ids=["3002", "ff61"])
@pytest.mark.parametrize("after", ["/*", "/a?b=[c]", "/[x]/y", "/data/*.csv?x"])
def test_a_url_with_a_stop_in_its_scheme_is_stored_as_its_host(stop, after):
    assert egress.rule_pattern("x.y://Example.ORG" + after) == "example.org"

    assert egress.rule_pattern("x" + stop + "y://Example.ORG" + after) == "example.org"


def test_such_a_url_whose_host_is_a_glob_is_still_a_glob():
    """As it is with a dot in its scheme: a card reads no host out of it."""

    for typed in ("x" + STOP + "y://*.example.org/", "x.y://*.example.org/"):
        assert egress.rule_pattern(typed) == "x.y://*.example.org/"


#: Pieces a rule's text is read through, a letter outside ASCII among them.
PIECES = [
    "a", "A", "example.org", "Example.ORG", "*.", "*", "?", "[", "]", "[::1]",
    "[ab]", "[!:]", "[[]", ":", "::1", "2001:db8::1", "fe80::1%eth0", ":443",
    ":*", ".", STOP, chr(0xFF0A), chr(0xFF1A), chr(0xFF3B), chr(0xFF3D),
    "/", "/x", "https://", "http://", "://", "@", "#", "?q", " ", "\t",
    chr(0x200B), chr(0xAD), U_UMLAUT, "1", "0x7f", "127.1", "%61", "%2e",
    "%25", "xn--bcher-kva", chr(0xFF21), "-", "_", "!",
    # R8-REV-4: a dot and a space to the IDNA codec, and a "k" in lower case.
    chr(0x2024), chr(0x2026), chr(0xA0), chr(0x212A),
]  # fmt: skip

#: The pieces the four kinds of text above are made of.
NARROW = [".", " ", STOP, ZERO_WIDTH, MARK, "https://", "@", U_UMLAUT, "a", ":", "*"]


def _unsettled(store, pieces, lengths):
    found, swept = [], 0
    for length in lengths:
        for chosen in itertools.product(pieces, repeat=length):
            typed = "".join(chosen)
            swept += 1
            once = store(typed)
            if store(once) != once:
                found.append((ascii(typed), ascii(once)))
    return found, swept


def test_storing_settles_at_once_for_every_short_text():
    unsettled, swept = _unsettled(egress.rule_pattern, PIECES, (1, 2, 3))

    assert unsettled[:5] == [] and len(unsettled) == 0
    assert swept == len(PIECES) + len(PIECES) ** 2 + len(PIECES) ** 3


def test_storing_settles_at_once_for_every_text_of_five_of_those_pieces():
    unsettled, swept = _unsettled(egress.rule_pattern, NARROW, (4, 5))

    assert unsettled[:5] == [] and len(unsettled) == 0
    assert swept == len(NARROW) ** 4 + len(NARROW) ** 5


def test_a_deny_is_stored_as_the_text_it_would_be_stored_as_again():
    """``deny_rule_pattern`` settles too: a class kept as typed stays as typed."""

    unsettled, _swept = _unsettled(egress.deny_rule_pattern, PIECES, (1, 2))
    assert unsettled[:5] == [] and len(unsettled) == 0

    unsettled, _swept = _unsettled(egress.deny_rule_pattern, NARROW, (3, 4))
    assert unsettled[:5] == [] and len(unsettled) == 0
