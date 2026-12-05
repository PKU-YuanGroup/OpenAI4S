"""R9-LINUX-2: a deny reads a host the same way whichever capitals the codec lowers.

Python's IDNA codec folds case with ``stringprep.map_table_b3``, and that
function is not the same in every interpreter. In some it lowers a letter by
the interpreter's own Unicode tables wherever RFC 3454 gives no folding of
its own. In others it follows the RFC, whose tables are those of Unicode
3.2, and leaves alone a capital whose small letter came later: the Cherokee
and Georgian capitals, Osage, Adlam, Glagolitic, Coptic, a capital sharp s
-- 684 letters under the tables of Python 3.12. Measured: 3.9.6, 3.10.21,
3.11.16, 3.12.14, 3.13.15 and 3.14.7 lower them; 3.10.22 and 3.12.16 keep
them.

A rule's name is put in lower case before the codec spells it (R1-NET-12,
``egress.domain_of``), so it is read the same under both. A host a client
names was not read that way:
the name an ``xn--`` label stands for went to the codec as it stood
(``egress.asked_readings``, R9-REV-3). Where the codec keeps such a capital,
a host named with one was read as itself, and the deny read for that
name, in small letters, was not asked about:

* IDNA 2008 writes a Cherokee name with its capitals, whichever case it
  was typed in. curl 8.14.1 built with libidn2 asks for
  ``xn--58dc.example``, and any client asks for that host when it is given
  the ASCII name (``requests`` 2.34.2 and ``httpx`` 0.28.1 refuse the name
  typed in letters). The deny typed for it is read as
  ``xn--kz9ac.example``;
* a client that folds nothing writes any of these capitals as it was given
  them.

With a rule allowing every host, the name the deny was typed for stayed
open to them. Now the name a label stands for is put in lower case before
the codec spells it, as a rule's is. Found by replaying CI's Linux row in a
container: five tests of the round before, green on every interpreter of
the machine they were written on, failed there.

Both kinds of codec are tried here on any interpreter, and the
interpreter's own beside them: ``folding`` puts one of two functions in the
place of ``stringprep.map_table_b3``, or leaves it.

Offline: no name here is resolved. A fetch is answered by the Host's gate,
as in ``test_r9_rev_deny_covers_the_name_an_idna_2008_client_dials``.
"""

from __future__ import annotations

import contextlib
import functools
import stringprep
import unicodedata

import pytest

from openai4s import egress
from openai4s.storage import permissions
from tests import test_r9_rev_deny_covers_the_name_an_idna_2008_client_dials as _rev3

store = _rev3.store
_rule, _decides, _stored, _target = (
    _rev3._rule,
    _rev3._decides,
    _rev3._stored,
    _rev3._target,
)

TOOL = "web_fetch"

_INTERPRETERS_OWN = stringprep.map_table_b3
_UNICODE_3_2 = unicodedata.ucd_3_2_0


def _came_later(letter: str) -> bool:
    """Whether ``letter`` has a lower case today that Unicode 3.2 did not know."""

    small = letter.lower()
    return small != letter and any(
        _UNICODE_3_2.category(ch) == "Cn" for ch in letter + small
    )


@functools.lru_cache(maxsize=None)
def _later() -> tuple[str, ...]:
    """Every capital the two kinds of codec fold another way."""

    return tuple(
        chr(code)
        for code in range(0x80, 0x110000)
        if not 0xD800 <= code <= 0xDFFF and _came_later(chr(code))
    )


def _keeps(letter: str) -> str:
    """``map_table_b3`` as RFC 3454 has it: a capital that came later is kept."""

    return letter if _came_later(letter) else _INTERPRETERS_OWN(letter)


def _lowers(letter: str) -> str:
    """``map_table_b3`` as it was: such a capital is lowered by today's tables."""

    return letter.lower() if _came_later(letter) else _INTERPRETERS_OWN(letter)


_KINDS = {"keeps": _keeps, "lowers": _lowers, "own": _INTERPRETERS_OWN}


def _forget() -> None:
    egress.asked_readings.cache_clear()
    egress.deny_readings.cache_clear()


@contextlib.contextmanager
def _codec_that(kind: str):
    """The codec of one kind for a while, whichever the interpreter has."""

    stringprep.map_table_b3 = _KINDS[kind]
    _forget()
    try:
        yield
    finally:
        stringprep.map_table_b3 = _INTERPRETERS_OWN
        _forget()


@pytest.fixture(params=list(_KINDS))
def folding(request):
    with _codec_that(request.param):
        yield request.param


def _punycode(label: str) -> str:
    """A label with nothing folded in it: what a client that folds nothing sends."""

    return "xn--" + label.encode("punycode").decode("ascii")


def _codec(name: str) -> str:
    return name.encode("idna").decode("ascii")


def _spelled(kind: str, names: list[str]) -> list[str]:
    with _codec_that(kind):
        return [_codec(name) for name in names]


CHEROKEE = chr(0x13A0) + chr(0x13A1)
CAPITAL_SHARP_S = chr(0x1E9E)
SIGMA = chr(0x3C3)

#: ``(capitals, the letters a rule reads for them, a label of those)``. One
#: word of each script. Two are not read as their small letters: a capital
#: lunate sigma, whose small letter the codec writes as a sigma, and a
#: capital sharp s, which is ``ss``.
WORDS = [
    (CHEROKEE, CHEROKEE.lower(), "xn--kz9ac"),
    (chr(0x10A0) + chr(0x10A1), chr(0x2D00) + chr(0x2D01), "xn--rkjc"),
    (chr(0x1C90) + chr(0x1C91), chr(0x10D0) + chr(0x10D1), "xn--lodc"),
    (chr(0x104B0) + chr(0x104B1), chr(0x104D8) + chr(0x104D9), "xn--io8cc"),
    (chr(0x1E900) + chr(0x1E901), chr(0x1E922) + chr(0x1E923), "xn--9d6hc"),
    (chr(0x2C00) + chr(0x2C01), chr(0x2C30) + chr(0x2C31), "xn--tejc"),
    (chr(0x2C80) + chr(0x2C82), chr(0x2C81) + chr(0x2C83), "xn--4gje"),
    ("a" + chr(0x23A) + chr(0x243), "a" + chr(0x2C65) + chr(0x180), "xn--a-xoa6504a"),
    (chr(0x510) + chr(0x512), chr(0x511) + chr(0x513), "xn--o7ae"),
    (chr(0x10C80) + chr(0x10C81), chr(0x10CC0) + chr(0x10CC1), "xn--cc0dc"),
    ("a" + chr(0x3F9) + "b", "a" + SIGMA + "b", "xn--ab-vbc"),
    ("STRA" + CAPITAL_SHARP_S + "E", "strasse", "strasse"),
]
WORD_IDS = [
    "cherokee",
    "georgian_asomtavruli",
    "georgian_mtavruli",
    "osage",
    "adlam",
    "glagolitic",
    "coptic",
    "latin",
    "cyrillic",
    "old_hungarian",
    "a_capital_lunate_sigma",
    "a_capital_sharp_s",
]
#: The three the gate is tried with.
A_FEW_IDS = ["cherokee", "a_capital_lunate_sigma", "a_capital_sharp_s"]
A_FEW = [WORDS[WORD_IDS.index(name)] for name in A_FEW_IDS]


# -- the premise ---------------------------------------------------------------


def test_there_are_several_hundred_such_capitals_and_each_is_kept_or_lowered():
    later = _later()

    # 644 under the tables of Python 3.10, 684 under 3.12's, 711 under 3.14's.
    assert len(later) > 600
    for letter in later:
        assert _INTERPRETERS_OWN(letter) in (letter, letter.lower()), ascii(letter)
    assert set(CHEROKEE + CAPITAL_SHARP_S) <= set(later)


@pytest.mark.parametrize("capitals, small, stored", WORDS, ids=WORD_IDS)
def test_the_words_are_of_such_capitals(capitals, small, stored):
    """Each column, worked out without the codec."""

    assert any(_came_later(letter) for letter in capitals)
    assert stored == (small if small.isascii() else _punycode(small))
    assert _punycode(capitals).lower() != stored
    if stored not in ("strasse", "xn--ab-vbc"):
        assert capitals.lower() == small


@pytest.mark.parametrize("kind", ["keeps", "lowers"])
def test_what_each_kind_makes_of_a_capital_that_came_later(kind):
    name = CHEROKEE + ".example"
    street = "stra" + CAPITAL_SHARP_S + "e.de"

    with _codec_that(kind):
        if kind == "keeps":
            assert _codec(name) == "xn--58dc.example"
            assert _codec(street) == "xn--strae-301b.de"
        else:
            assert _codec(name) == "xn--kz9ac.example"
            assert _codec(street) == "strasse.de"
        # In lower case first, the two agree.
        assert _codec(name.lower()) == "xn--kz9ac.example"
        assert _codec(street.lower()) == "strasse.de"
    assert _punycode(CHEROKEE) == "xn--58dc"


def test_the_two_differ_on_every_such_capital_and_agree_once_it_is_lowered():
    labels = ["a" + letter + "b" for letter in _later()]
    small = [label.lower() for label in labels]

    kept, lowered = _spelled("keeps", labels), _spelled("lowers", labels)

    assert kept == [_punycode(label) for label in labels]
    assert all(one != other for one, other in zip(kept, lowered))
    assert _spelled("keeps", small) == _spelled("lowers", small) == lowered
    # And the interpreter's own is one of the two for each.
    assert all(
        own in pair for own, pair in zip(_spelled("own", labels), zip(kept, lowered))
    )


# -- a rule --------------------------------------------------------------------


@pytest.mark.parametrize("capitals, small, stored", WORDS, ids=WORD_IDS)
def test_a_rule_is_stored_the_same_under_each(folding, capitals, small, stored):
    """As a rule is written, as the card of a fetch of the name stores it, and as
    a deny's name is read."""

    for typed in (capitals, capitals.lower(), small):
        assert egress.rule_pattern(typed + ".example") == stored + ".example"
        assert egress.deny_rule_pattern(typed + ".example") == stored + ".example"
        assert egress.rule_pattern("*." + typed + ".example") == (
            "*." + stored + ".example"
        )
        assert _target(typed + ".example") == stored + ".example"
        assert egress.domain_of(typed + ".example") == stored + ".example"
        assert egress.domain_of("https://" + typed + ".example/a") == (
            stored + ".example"
        )


# -- a host --------------------------------------------------------------------


@pytest.mark.parametrize("capitals, small, stored", WORDS, ids=WORD_IDS)
def test_a_host_named_in_capitals_is_asked_about_as_a_rule_is_stored(
    folding, capitals, small, stored
):
    host = _punycode(capitals).lower()

    assert egress.asked_readings(host + ".example") == (
        host + ".example",
        stored + ".example",
    )
    assert egress.asked_readings("shop." + host + ".example") == (
        "shop." + host + ".example",
        "shop." + stored + ".example",
    )
    # In the letters a rule stores it is that name: asked about once.
    assert egress.asked_readings(stored + ".example") == (stored + ".example",)


@pytest.mark.parametrize("capitals, small, stored", WORDS, ids=WORD_IDS)
def test_a_deny_covers_the_name_as_it_is_written_in_capitals(
    folding, capitals, small, stored
):
    dialled = _punycode(capitals).lower() + ".example"

    for typed in (capitals + ".example", capitals.lower() + ".example"):
        # A deny answers as ``deny_rule_pattern`` writes it, and as it was
        # typed, which is how it is kept; it is read as the name it names.
        kept = egress.deny_rule_pattern(typed)
        read = egress.domain_of(typed)
        assert kept == read == stored + ".example"
        for deny in (kept, typed):
            assert permissions._target_matches(TOOL, "deny", dialled, deny)
            assert permissions._target_matches(TOOL, "deny", kept, deny)
            assert permissions._target_matches(TOOL, "ask", dialled, deny)
            assert not permissions._target_matches(TOOL, "deny", "x" + dialled, deny)
        for below in (egress.deny_rule_pattern("*." + typed), "*." + typed):
            assert permissions._target_matches(TOOL, "deny", "shop." + dialled, below)
            assert not permissions._target_matches(TOOL, "deny", dialled, below)
        # An allow opens the one name it stores: a fetch's card stores that.
        allow = egress.rule_pattern(typed)
        assert allow == kept == _target(typed)
        assert permissions._target_matches(TOOL, "allow", allow, allow)
        assert not permissions._target_matches(TOOL, "allow", dialled, allow)


def test_every_capital_that_came_later_is_denied_as_it_is_written(folding):
    for letter in _later():
        label = "a" + letter + "b"
        dialled = _punycode(label) + ".example"
        for typed in (label + ".example", label.lower() + ".example"):
            # As ``deny_rule_pattern`` writes it and as typed, which is how it
            # is kept, the deny is read as the name it names.
            kept = egress.deny_rule_pattern(typed)
            assert (
                kept == egress.domain_of(typed) == _codec(typed.lower()) != dialled
            ), ascii(letter)
            for deny in (kept, typed):
                assert permissions._target_matches(TOOL, "deny", dialled, deny), ascii(
                    letter
                )
            assert not permissions._target_matches(
                TOOL, "allow", dialled, egress.rule_pattern(typed)
            ), ascii(letter)
            assert not permissions._target_matches(
                TOOL, "allow", dialled, _target(typed)
            ), ascii(letter)


def test_a_host_of_plain_letters_is_asked_about_as_before(folding):
    for host, readings in [
        ("xn--strae-oqa.de", ("xn--strae-oqa.de", "strasse.de")),
        ("xn--nxasmm1c.example", ("xn--nxasmm1c.example", "xn--nxasmq6b.example")),
        ("xn--bcher-kva.example", ("xn--bcher-kva.example",)),
        ("xn--abc-.example", ("xn--abc-.example",)),
        ("example.org", ("example.org",)),
    ]:
        assert egress.asked_readings(host) == readings


# -- the gate ------------------------------------------------------------------


@pytest.mark.parametrize("capitals, small, stored", A_FEW, ids=A_FEW_IDS)
def test_the_gate_denies_the_name_as_it_is_written_in_capitals(
    store, folding, capitals, small, stored
):
    dialled = _punycode(capitals).lower() + ".example"
    _rule(store, "*", "allow")
    assert _decides(store, dialled) == "allow"

    _rule(store, capitals + ".example", "deny")

    assert _stored(store) == {("*", "allow"), (capitals + ".example", "deny")}
    assert egress.deny_rule_pattern(capitals + ".example") == stored + ".example"
    assert _decides(store, dialled) == "deny"
    assert _decides(store, stored + ".example") == "deny"
    assert _decides(store, "x" + dialled) == "allow"
    assert _decides(store, "shop." + dialled) == "allow"


# -- a fetch -------------------------------------------------------------------


def test_a_fetch_of_a_cherokee_name_is_let_through_where_nothing_denies_it(
    store, folding
):
    """The scenario below is live: with no deny the fetch is allowed."""

    _rule(store, "*", "allow")

    assert _decides(store, "xn--58dc.example:443") == "allow"


@pytest.mark.parametrize("typed", [CHEROKEE, CHEROKEE.lower()], ids=ascii)
def test_a_fetch_cannot_reach_a_denied_cherokee_name_as_idna_2008_writes_it(
    store, folding, typed
):
    _rule(store, "*", "allow")
    _rule(store, typed + ".example", "deny")

    assert _decides(store, "xn--58dc.example:443") == "deny"
    assert _decides(store, "xn--kz9ac.example:443") == "deny"
