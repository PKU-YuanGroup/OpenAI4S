"""R8-REV-4: a network rule is stored once, in two more kinds of text.

R7-LEAD-8 holds that ``egress.rule_pattern`` stores a rule as the text it
would be stored as again, and its sweeps found no text of their alphabets
that was not. The fourth review found two kinds outside those alphabets.
Each was stored as one text the first time and as another the second, and
what was stored the first time named no host a request can name.

* A space beside a character the IDNA codec reads a dot in: a one-dot
  leader, a two-dot leader, an ellipsis, a small full stop. The dots and
  spaces around a name go before the codec reads it (R7-LEAD-8), and these
  are dots only after. ``<leader> a`` was stored as `` a``, with the space,
  and as ``a`` when that was stored again.
* A Kelvin sign in a URL's scheme. It is no scheme character, so
  ``<K>https://a/x?y`` was no URL: a glob, stored in lower case, where the
  sign is a ``k``. Stored again, ``khttps://a/x?y`` was a URL and the rule
  was its host.

Only a rule is read differently. A request is asked about as before.
"""

from __future__ import annotations

import itertools
import stringprep

import pytest

from openai4s import egress

LEADER = chr(0x2024)
TWO_DOTS = chr(0x2025)
ELLIPSIS = chr(0x2026)
SMALL_STOP = chr(0xFE52)
ONE_AND_A_STOP = chr(0x2488)
KELVIN = chr(0x212A)
NO_BREAK_SPACE = chr(0xA0)
U_UMLAUT = chr(0xFC)
BUCHER = "b" + U_UMLAUT + "cher.example"


def test_what_the_codec_and_lower_case_make_of_these():
    """The premise, from the codec itself."""

    assert ("a" + LEADER + "b").encode("idna") == b"a.b"
    assert ("a" + TWO_DOTS + "b").encode("idna") == b"a..b"
    assert ("a" + ELLIPSIS + "b").encode("idna") == b"a...b"
    assert ("a" + SMALL_STOP + "b").encode("idna") == b"a.b"
    assert ("a" + ONE_AND_A_STOP + "b").encode("idna") == b"a1.b"
    assert ("a" + NO_BREAK_SPACE + "b").encode("idna") == b"a b"
    assert KELVIN.lower() == "k" and not KELVIN.isascii()


#: ``(typed, stored)``: a space beside a dot the codec makes.
A_SPACE_BESIDE_THE_DOT = [
    (LEADER + " a", "a"),
    ("a " + LEADER, "a"),
    (TWO_DOTS + " a", "a"),
    ("a " + ELLIPSIS, "a"),
    ("a " + SMALL_STOP, "a"),
    ("a" + LEADER + " " + LEADER, "a"),
    (LEADER + " " + ELLIPSIS + "a", "a"),
    ("a" + NO_BREAK_SPACE + LEADER, "a"),
    (LEADER + NO_BREAK_SPACE + "a", "a"),
    (LEADER + " example.org", "example.org"),
    ("Example.ORG " + SMALL_STOP, "example.org"),
    (BUCHER + " " + LEADER, "xn--bcher-kva.example"),
    (ONE_AND_A_STOP + "k " + SMALL_STOP, "1.k"),
    ("https://a " + ELLIPSIS + "#", "a"),
    ("https://" + LEADER + " example.org/a/page", "example.org"),
    ("user@example.org " + LEADER + ":443", "example.org"),
]


@pytest.mark.parametrize(
    "typed, stored",
    A_SPACE_BESIDE_THE_DOT,
    ids=[ascii(typed) for typed, _stored in A_SPACE_BESIDE_THE_DOT],
)
def test_a_space_beside_a_dot_the_codec_makes_goes_with_the_dot(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored
    assert egress.deny_rule_pattern(typed) == stored


#: ``(typed, stored)``: a Kelvin sign where a scheme's letter stands.
A_KELVIN_SIGN_IN_THE_SCHEME = [
    (KELVIN + "https://example.org/x?y", "example.org"),
    (KELVIN + "https://Example.ORG/*", "example.org"),
    ("x" + KELVIN + "://example.org/[a]", "example.org"),
    (KELVIN + "https://[::1]/x?y", "::1"),
    (KELVIN + "https://" + U_UMLAUT + "?", "xn--tda"),
    # With no wildcard after it the text was kept as typed, sign and all.
    (KELVIN + "https://example.org/", "example.org"),
    (KELVIN + "https://example.org:8443/a", "example.org"),
]


@pytest.mark.parametrize(
    "typed, stored",
    A_KELVIN_SIGN_IN_THE_SCHEME,
    ids=[ascii(typed) for typed, _stored in A_KELVIN_SIGN_IN_THE_SCHEME],
)
def test_a_scheme_is_read_in_lower_case_as_the_text_is_stored(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored
    # The same text with the letter the sign is in lower case.
    assert egress.rule_pattern(typed.replace(KELVIN, "k")) == stored


def test_a_url_whose_host_is_a_glob_is_a_glob_with_the_sign_or_the_letter():
    for typed in (KELVIN + "https://*.example.org/", "khttps://*.example.org/"):
        assert egress.rule_pattern(typed) == "khttps://*.example.org/"


def test_what_is_no_scheme_in_lower_case_either_is_still_no_url():
    """A capital I with a dot is an ``i`` and a combining dot in lower case.

    In lower case, not case-folded: a sharp s and a long s are themselves in
    lower case, as the text is stored, and ``ss`` and ``s`` only when folded.
    """

    for first in (chr(0x130), U_UMLAUT, chr(0xDC), chr(0xDF), chr(0x17F)):
        typed = first + "https://example.org/x?y"
        stored = egress.rule_pattern(typed)
        assert stored == typed.lower()
        assert egress.rule_pattern(stored) == stored
    assert chr(0xDF).casefold() == "ss" and chr(0x17F).casefold() == "s"


def test_the_sign_in_a_name_is_the_letter_as_it_was():
    assert egress.rule_pattern(KELVIN + "example.org") == "kexample.org"
    assert egress.rule_pattern("https://" + KELVIN + "example.org/") == "kexample.org"
    assert egress.rule_pattern("*." + KELVIN + "example.org") == "*.kexample.org"


def test_a_request_is_read_as_it_was():
    """Only a rule is held to more: no client dials these.

    A request is read until it reads the same again: ``a `` was read as
    ``a`` the next time, so a grant listed under it was revoked by nothing.
    """

    assert egress.domain_of(LEADER + " a") == ". a"
    assert egress.domain_of("a " + LEADER) == "a"


# -- sweeps ------------------------------------------------------------------


def _reads_as_a_mark(ch: str) -> bool:
    """Whether one of the readings a rule goes through makes ASCII punctuation,
    a space or nothing of ``ch``, or an ASCII letter in lower case."""

    if ch.isspace() or ch.lower().isascii() or stringprep.in_table_b1(ch):
        return True
    try:
        spelled = ("a" + ch + "b").encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return not spelled.startswith("xn--") and not spelled[1:-1].isalnum()


def _marks() -> dict[tuple[str, str, bool], str]:
    """One character for each thing the readings make of one, from the BMP.

    By what the codec spells ``a<ch>b`` as (or that it refuses it), the
    ASCII letter the character is in lower case, and whether it is a space.
    """

    kinds: dict[tuple[str, str, bool], str] = {}
    for code in itertools.chain(range(0x80, 0xD800), range(0xE000, 0x10000)):
        ch = chr(code)
        if not _reads_as_a_mark(ch):
            continue
        try:
            spelled = ("a" + ch + "b").encode("idna").decode("ascii")
        except UnicodeError:
            spelled = "refused"
        lower = ch.lower() if ch.lower().isascii() else ""
        kinds.setdefault((spelled, lower, ch.isspace()), ch)
    return kinds


ONE = [
    "{c}", "{c}a", "a{c}", "{c} a", "a {c}", "a {c} b", " {c}a", "a{c} ", ".{c}",
    "{c}.", "a.{c}", "{c}.a", "{c}{c}", "a{c} {c}", "{c} {c}a", "*.{c}", "*.a{c}",
    "{c}*", "a {c}*", "*.{c} ", "https://{c}a", "https://a{c}", "https://a {c}#",
    "https://a{c}/x?y", "{c}https://a", "{c}https://a/x?y", "x{c}://a/*",
    "a{c}:443", "a {c}:443", "*.a{c}:443", "u@{c} a", "[::1]{c}", "::1 {c}",
]  # fmt: skip

TWO = [
    "{c}{d}", "a{c}{d}", "{c}{d}a", "{c} {d}", "a{c} {d}", "{c} {d}a", "{c}.{d}",
    "*.a{c}{d}", "https://a{c}{d}", "{c}https://{d}", "{c}https://a{d}/x?y",
    "a{c}:{d}",
]  # fmt: skip

ASCII_MARKS = [" ", "\t", ".", ":", "/", "*", "?", "[", "]", "@", "#", "%", "-", "K"]


def _unsettled(texts):
    found = []
    for typed in texts:
        for store in (egress.rule_pattern, egress.deny_rule_pattern):
            once = store(typed)
            if store(once) != once:
                found.append((store.__name__, ascii(typed), ascii(once)))
    return found


def test_sweep_every_character_a_reading_makes_a_mark_of_is_stored_once():
    kinds = _marks()
    # What this is about is among them, whichever character stands for each.
    spelled = {kind[0] for kind in kinds}
    assert {"a.b", "a..b", "a...b", "a b", "ab", "refused"} <= spelled
    assert KELVIN in kinds.values()

    texts = [template.format(c=ch) for ch in kinds.values() for template in ONE]
    unsettled = _unsettled(texts)
    assert unsettled[:5] == [] and len(unsettled) == 0

    # Measured: 118 kinds of character, 3,894 texts.
    assert len(kinds) > 90 and len(texts) == len(kinds) * len(ONE)


def _coarsely(kinds: dict[tuple[str, str, bool], str]) -> list[str]:
    """One character for each set of marks: ``(1)`` to ``(20)`` are one kind."""

    coarse: dict[tuple[str, bool, str, bool], str] = {}
    for (spelled, lower, space), ch in kinds.items():
        body = spelled[1:-1] if spelled != "refused" else spelled
        marks = "".join(c for c in body if not c.isalnum())
        coarse.setdefault((marks, any(c.isalnum() for c in body), lower, space), ch)
    return list(coarse.values())


def test_sweep_two_such_characters_together_are_stored_once():
    marks = _coarsely(_marks()) + ASCII_MARKS
    texts = [
        template.format(c=c, d=d)
        for c, d in itertools.product(marks, repeat=2)
        if not (c in ASCII_MARKS and d in ASCII_MARKS)
        for template in TWO
    ]
    unsettled = _unsettled(texts)
    assert unsettled[:5] == [] and len(unsettled) == 0

    # Measured: 49 kinds and the 14 ASCII marks, 45,276 texts.
    assert len(marks) > 50 and len(texts) > 30000, (len(marks), len(texts))


def test_sweep_every_text_of_five_of_the_pieces_these_are_made_of():
    pieces = [LEADER, " ", "a", ".", KELVIN, "https://", "?", ":"]
    texts = [
        "".join(chosen)
        for length in (1, 2, 3, 4, 5)
        for chosen in itertools.product(pieces, repeat=length)
    ]
    unsettled = _unsettled(texts)
    assert unsettled[:5] == [] and len(unsettled) == 0
    assert len(texts) == sum(len(pieces) ** n for n in (1, 2, 3, 4, 5))
