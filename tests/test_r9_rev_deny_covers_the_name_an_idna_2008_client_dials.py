"""R9-REV-3: a deny typed with a sharp s denies the host a client of either IDNA dials.

A name typed for a rule for ``web_fetch`` or ``web_download`` is read as the
host it names (``egress.domain_of``): in its ASCII form, which the codec
that spells it, Python's, gives as IDNA 2003 does. IDNA 2008 spells four
characters another way, and ``requests`` (through the ``idna`` package),
``httpx`` and a curl built with libidn2 follow that one:

* a sharp s is ``ss`` in 2003 and itself in 2008: the German word for a
  street under ``.de`` is ``strasse.de`` to the one and ``xn--strae-oqa.de``
  to the other;
* a final sigma is a sigma in 2003 and itself in 2008;
* a zero-width non-joiner and joiner are dropped in 2003 and kept in 2008.

The two spellings are two names to a resolver. A deny typed with the sharp s
was read as ``strasse.de``, and a Cell that fetched the name as a client of
2008 writes it asked for ``xn--strae-oqa.de``: with a rule allowing every
host the request went through, to the name that was typed for the deny.

Now a deny or an ask is asked about a host in both spellings: the host as
the client named it, and the name its ``xn--`` labels stand for as IDNA 2003
spells it (``egress.asked_readings``). An allow is asked as before, and
opens the name it holds alone. The fifth independent review found it.

Offline: no name here is resolved. A fetch is answered by the Host's gate:
the target and the other texts the dispatcher asks a rule about, resolved
by a real ``Store``.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from openai4s.host_dispatch import _also_asked, _gate_target
from openai4s.storage import permissions
from openai4s.store import Store

TOOL = "web_fetch"
SHARP_S = chr(0xDF)
SIGMA = chr(0x3C3)
FINAL_SIGMA = chr(0x3C2)
ZWNJ = chr(0x200C)

STREET = "stra" + SHARP_S + "e"
#: A Greek word that ends in a final sigma.
GREEK = "".join(chr(code) for code in (0x3B2, 0x3CC, 0x3BB, 0x3BF)) + FINAL_SIGMA
#: A Persian word written with a zero-width non-joiner in it.
PERSIAN = "".join(
    chr(code) for code in (0x645, 0x6CC, 0x200C, 0x62E, 0x648, 0x627, 0x647, 0x645)
)

#: ``(typed, as IDNA 2003 spells it, as IDNA 2008 does)``. The last column is
#: what ``idna.encode(name, uts46=True)`` gave (idna 3.20, which requests
#: 2.34.2 prepares a URL's host with); a test below asks that package where
#: it is installed.
NAMES = [
    (STREET + ".de", "strasse.de", "xn--strae-oqa.de"),
    (GREEK + ".example", "xn--nxasmq6b.example", "xn--nxasmm1c.example"),
    (PERSIAN + ".example", "xn--mgbn2ecje63g.example", "xn--mgbn2ecje63gr19l.example"),
]
IDS = ["a_sharp_s", "a_final_sigma", "a_non_joiner"]


def _punycode(label: str) -> str:
    """A label that needs no mapping, as IDNA 2008 writes it."""

    return "xn--" + label.encode("punycode").decode("ascii")


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_the_two_spellings_of_a_name(typed, in_2003, in_2008):
    """The premise: Python's codec gives the first, and the second stands for the name."""

    assert typed.encode("idna").decode("ascii") == in_2003
    label = typed.split(".")[0]
    assert in_2008.split(".")[0] == _punycode(label)
    assert in_2003 != in_2008


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_the_2008_spelling_is_the_idna_package_s(typed, in_2003, in_2008):
    idna = pytest.importorskip("idna")

    assert idna.encode(typed, uts46=True).decode("ascii") == in_2008


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_a_rule_is_stored_as_idna_2003_spells_it(typed, in_2003, in_2008):
    """Unchanged: one spelling is stored, the one the daemon's own client dials.

    A fetch's card holds it, and a rule's name is read as it.
    """

    assert egress.rule_pattern(typed) == in_2003
    assert egress.deny_rule_pattern(typed) == in_2003
    assert _target(typed) == in_2003
    assert egress.domain_of(typed) == in_2003
    assert egress.domain_of("https://" + typed + "/") == in_2003


# -- how a host is asked about -------------------------------------------------


@pytest.mark.parametrize(
    "host, readings",
    [
        ("xn--strae-oqa.de", ("xn--strae-oqa.de", "strasse.de")),
        ("shop.xn--strae-oqa.de", ("shop.xn--strae-oqa.de", "shop.strasse.de")),
        (
            "xn--strae-oqa.xn--strae-oqa.de",
            ("xn--strae-oqa.xn--strae-oqa.de", "strasse.strasse.de"),
        ),
        ("xn--nxasmm1c.example", ("xn--nxasmm1c.example", "xn--nxasmq6b.example")),
        (
            "xn--mgbn2ecje63gr19l.example",
            ("xn--mgbn2ecje63gr19l.example", "xn--mgbn2ecje63g.example"),
        ),
        # A sharp s alone.
        ("xn--zca.example", ("xn--zca.example", "ss.example")),
        # Two Cherokee capitals, which a rule stores in small letters.
        ("xn--58dc.example", ("xn--58dc.example", "xn--kz9ac.example")),
        # One spelling in both: asked about once.
        ("xn--bcher-kva.example", ("xn--bcher-kva.example",)),
        ("xn--nxasmq6b.example", ("xn--nxasmq6b.example",)),
        ("strasse.de", ("strasse.de",)),
        ("example.org", ("example.org",)),
        ("1.1.1.1", ("1.1.1.1",)),
        ("2606:4700:4700::1111", ("2606:4700:4700::1111",)),
        ("", ("",)),
    ],
    ids=ascii,
)
def test_how_a_host_is_asked_about(host, readings):
    assert egress.asked_readings(host) == readings


@pytest.mark.parametrize(
    "host, readings",
    [
        # Nothing follows ``xn--``: no name, and not a label with nothing in it.
        ("xn--.de", ("xn--.de",)),
        ("xn--", ("xn--",)),
        # What follows stands for a name in ASCII, which a client of neither
        # standard writes that way: ``xn--abc-`` is not ``abc``.
        ("xn--abc-.example", ("xn--abc-.example",)),
        ("xn--strasse-.de", ("xn--strasse-.de",)),
        # A stop in what it stands for: that is not one label.
        (
            _punycode("a" + chr(0x3002) + "b") + ".de",
            (_punycode("a" + chr(0x3002) + "b") + ".de",),
        ),
        (
            _punycode(SHARP_S + chr(0xFF0E)) + ".de",
            (_punycode(SHARP_S + chr(0xFF0E)) + ".de",),
        ),
        # Label by label: the one beside it is still read.
        ("xn--strae-oqa.xn--.de", ("xn--strae-oqa.xn--.de", "strasse.xn--.de")),
        (
            "xn--abc-.xn--strae-oqa.de",
            ("xn--abc-.xn--strae-oqa.de", "xn--abc-.strasse.de"),
        ),
        (
            "xn--strae-oqa.xn--99999999999.de",
            ("xn--strae-oqa.xn--99999999999.de", "strasse.xn--99999999999.de"),
        ),
    ],
    ids=ascii,
)
def test_a_label_that_is_no_name_is_kept_and_the_others_are_read(host, readings):
    assert egress.asked_readings(host) == readings


@pytest.mark.parametrize(
    "host",
    [
        "xn--",
        "xn--.de",
        "xn---.de",
        "xn--a.de",
        "xn--99999999999.de",
        "xn--" + "a" * 80 + ".de",
        "xn--strae-oqa" + SHARP_S + ".de",
        "xn--\x00.de",
        "a.xn--.xn--strae-oqa.de",
        # Labels that stand for nothing a name is written with.
        _punycode(ZWNJ) + ".de",
        _punycode(chr(0x3002)) + ".de",
        _punycode("a" + chr(0x3002) + "b") + ".de",
        _punycode(chr(0xFFFF)) + ".de",
    ],
    ids=ascii,
)
def test_a_label_that_stands_for_no_name_is_asked_about_as_it_is(host):
    """Whatever follows ``xn--``, the host itself is the first reading and nothing raises."""

    readings = egress.asked_readings(host)

    assert readings[0] == host
    assert 1 <= len(readings) <= 2
    assert all(isinstance(reading, str) for reading in readings)


# -- the gate ------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    """A store with no rule in it: no default allows ``web_fetch`` here."""

    kept = Store(tmp_path / "rules.db")
    try:
        yield kept
    finally:
        kept.close()


def _rule(store, pattern: str, decision: str, tool: str = TOOL) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row put in the table as it was typed, past the store's own writer."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _call(host: str) -> list:
    """The arguments of a fetch of ``host``, as a Cell hands them to the Host."""

    return [{"url": f"https://{host}/", "path": "a.bin"}]


def _target(host: str, tool: str = TOOL) -> str:
    """The text a rule is asked about for a fetch of ``host``: its card's target."""

    return _gate_target(tool, _call(host))


def _decides(store, host: str, tool: str = TOOL) -> str:
    """What the Host's gate answers a fetch of ``host``: its target and the
    other texts a deny or an ask is asked about, as the dispatcher asks."""

    return store.resolve_permission(
        root_frame_id=None,
        project_id=None,
        tool=tool,
        pattern_input=_target(host, tool),
        also_asked=_also_asked(tool, _call(host)),
    )


def _stored(store, tool: str = TOOL) -> set[tuple[str, str]]:
    return {
        (row["pattern"], row["decision"])
        for row in store.get_permission_rules(scope="global")
        if row["tool"] == tool
    }


@pytest.mark.parametrize("tool", ["web_fetch", "web_download"])
@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_a_deny_denies_the_name_in_both_spellings(store, typed, in_2003, in_2008, tool):
    _rule(store, "*", "allow", tool)
    _rule(store, typed, "deny", tool)

    assert _decides(store, in_2008, tool) == "deny"
    assert _decides(store, in_2003, tool) == "deny"
    # And written in its own letters, which a fetch dials as IDNA 2003 spells them.
    assert _decides(store, typed, tool) == "deny"
    # One row, kept as it was typed: its reading denies both.
    assert _stored(store, tool) == {("*", "allow"), (typed, "deny")}
    assert egress.deny_rule_pattern(typed) == in_2003
    # Other names stay open, with an international label or without one.
    assert _decides(store, "xn--bcher-kva.example", tool) == "allow"
    assert _decides(store, "x" + in_2003, tool) == "allow"
    assert _decides(store, "example.org", tool) == "allow"


@pytest.mark.parametrize(
    "typed",
    [
        "https://" + STREET + ".de/a/page",
        "STRA" + SHARP_S + "E.DE:443",
        STREET + ".de" + chr(0x3002),
        "  " + STREET + ".de.  ",
    ],
    ids=ascii,
)
def test_a_deny_typed_any_way_a_name_is_typed_does(store, typed):
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _stored(store) == {("*", "allow"), (typed, "deny")}
    assert egress.deny_rule_pattern(typed) == "strasse.de"
    assert _decides(store, "xn--strae-oqa.de") == "deny"


CHEROKEE_SMALL = chr(0xAB70) + chr(0xAB71)
CHEROKEE_CAPITALS = chr(0x13A0) + chr(0x13A1)

#: ``(typed, as it is stored, as a 2008 client dials it)``, for a letter the two
#: fold another way by its case. None is one of the four characters above. A
#: rule's name is put in lower case before the codec spells it, and so is the
#: name a fetch's card stores, so a capital sharp s is ``ss`` and a Cherokee
#: capital its small letter, whatever the codec makes of the capital itself
#: (R9-LINUX-2: that is not the same in every
#: interpreter). UTS #46 makes the first a sharp s and a Cherokee small letter
#: its capital: the last column is what ``idna.encode(name, uts46=True)`` gave
#: (idna 3.19), and a test below asks that package where it is installed.
#: curl 8.14.1 built with libidn2 sends its proxy each of them so. requests
#: 2.34.2 and httpx 0.28.1 do for the capital sharp s, and refuse a Cherokee
#: name typed in letters: they reach it by its ASCII form, as any client does.
FOLDED = [
    ("STRA" + chr(0x1E9E) + "E.DE", "strasse.de", "xn--strae-oqa.de"),
    (CHEROKEE_SMALL + ".example", "xn--kz9ac.example", "xn--58dc.example"),
    (CHEROKEE_CAPITALS + ".example", "xn--kz9ac.example", "xn--58dc.example"),
]
FOLDED_IDS = ["a_capital_sharp_s", "cherokee_small_letters", "cherokee_capitals"]


def test_what_those_letters_are_stored_as():
    """The premise, asked of a rule, of its reading and of a fetch's card.

    Not of the codec: what it makes of a capital that is given to it as it
    stands differs between interpreters, and
    ``test_r9_linux_a_host_is_read_the_same_whatever_the_codec_lowers`` tries
    both kinds.
    """

    assert CHEROKEE_CAPITALS.lower() == CHEROKEE_SMALL
    assert _punycode(CHEROKEE_SMALL) == "xn--kz9ac"
    assert _punycode(CHEROKEE_CAPITALS) == "xn--58dc"
    for name in (CHEROKEE_SMALL, CHEROKEE_CAPITALS):
        assert (name.lower() + ".example").encode("idna").decode("ascii") == (
            "xn--kz9ac.example"
        )
        assert egress.rule_pattern(name + ".example") == "xn--kz9ac.example"
        assert egress.domain_of(name + ".example") == "xn--kz9ac.example"
        assert _target(name + ".example") == "xn--kz9ac.example"
    street = "stra" + chr(0x1E9E) + "e.de"
    assert street.lower().encode("idna").decode("ascii") == "strasse.de"
    assert egress.rule_pattern(street) == "strasse.de"
    assert egress.domain_of(street) == "strasse.de"
    assert _target(street) == "strasse.de"


@pytest.mark.parametrize("typed, stored, dialled", FOLDED, ids=FOLDED_IDS)
def test_those_names_are_dialled_so_by_the_idna_package(typed, stored, dialled):
    idna = pytest.importorskip("idna")

    assert idna.encode(typed, uts46=True).decode("ascii") == dialled


@pytest.mark.parametrize("typed, stored, dialled", FOLDED, ids=FOLDED_IDS)
def test_a_deny_covers_a_name_the_two_fold_another_way(store, typed, stored, dialled):
    """The gate goes by no list of characters: the label a client wrote is spelled again."""

    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _stored(store) == {("*", "allow"), (typed, "deny")}
    assert egress.deny_rule_pattern(typed) == stored
    assert stored != dialled
    assert _decides(store, dialled) == "deny"
    assert _decides(store, stored) == "deny"
    assert _decides(store, "x" + dialled) == "allow"


#: The Cherokee capitals, each of which has a small letter.
CHEROKEE = [chr(code) for code in range(0x13A0, 0x13F6)]


def test_every_cherokee_letter_is_denied_as_a_2008_client_dials_it():
    assert len(CHEROKEE) == 86
    for capital in CHEROKEE:
        small = capital.lower()
        assert small != capital, ascii(capital)
        dialled = _punycode(capital) + ".example"
        for typed in (small + ".example", capital + ".example"):
            # A deny is kept as it was typed, and read as the name it names.
            kept = egress.deny_rule_pattern(typed)
            read = egress.domain_of(typed)
            assert kept == read == _punycode(small) + ".example" != dialled, ascii(
                typed
            )
            for deny in (kept, typed):
                assert permissions._target_matches(TOOL, "deny", dialled, deny), ascii(
                    deny
                )
                assert permissions._target_matches(TOOL, "deny", kept, deny), ascii(
                    deny
                )
            # An allow opens the name it stores alone: a fetch's card stores that.
            allow = egress.rule_pattern(typed)
            assert allow == kept == _target(typed), ascii(typed)
            assert not permissions._target_matches(TOOL, "allow", dialled, allow)


def test_the_idna_package_dials_every_cherokee_letter_as_its_capital():
    idna = pytest.importorskip("idna")

    for capital in CHEROKEE:
        for typed in (capital.lower() + ".example", capital + ".example"):
            dialled = idna.encode(typed, uts46=True).decode("ascii")
            assert dialled == _punycode(capital) + ".example", ascii(typed)


@pytest.mark.parametrize(
    "glob",
    ["*." + STREET + ".de", "*.strasse.de"],
    ids=["typed_with_a_sharp_s", "typed_in_ascii"],
)
def test_a_deny_typed_as_a_glob_denies_below_the_name_in_both_spellings(store, glob):
    _rule(store, "*", "allow")
    _rule(store, glob, "deny")

    assert _stored(store) == {("*", "allow"), (glob, "deny")}
    assert egress.deny_rule_pattern(glob) == "*.strasse.de"
    assert _decides(store, "shop.xn--strae-oqa.de") == "deny"
    assert _decides(store, "shop.strasse.de") == "deny"
    assert _decides(store, "a.b.xn--strae-oqa.de") == "deny"
    assert _decides(store, "shop.xn--strae-oqa.com") == "allow"


def test_an_ask_asks_for_the_name_in_both_spellings(store):
    _rule(store, "*", "allow")
    _rule(store, STREET + ".de", "ask")

    assert _decides(store, "xn--strae-oqa.de") == "ask"
    assert _decides(store, "strasse.de") == "ask"
    assert _decides(store, "example.org") == "allow"


def test_an_allow_opens_the_name_it_stores_alone(store):
    """The other spelling is another name: asking about it is not approving it.

    The allow is the one the card of a fetch of the name stores: its target.
    """

    _rule(store, _target(STREET + ".de"), "allow")

    assert _stored(store) == {("strasse.de", "allow")}
    assert egress.rule_pattern(STREET + ".de") == "strasse.de"
    assert _decides(store, "strasse.de") == "allow"
    assert _decides(store, "xn--strae-oqa.de") != "allow"


def test_an_allow_for_the_2008_name_opens_that_one(store):
    _rule(store, "xn--strae-oqa.de", "allow")

    assert _stored(store) == {("xn--strae-oqa.de", "allow")}
    assert _decides(store, "xn--strae-oqa.de") == "allow"
    assert _decides(store, "strasse.de") != "allow"


def test_a_deny_for_the_2008_name_denies_that_one(store):
    """Typed in its ASCII form it names one host, and the 2003 name is another."""

    _rule(store, "*", "allow")
    _rule(store, "xn--strae-oqa.de", "deny")

    assert _decides(store, "xn--strae-oqa.de") == "deny"
    assert _decides(store, "strasse.de") == "allow"


def test_a_deny_typed_with_two_s_covers_the_sharp_s_too(store):
    """It is read as the deny typed with a sharp s is: a deny is the wider of the two."""

    _rule(store, "*", "allow")
    _rule(store, "strasse.de", "deny")

    assert _decides(store, "strasse.de") == "deny"
    assert _decides(store, "xn--strae-oqa.de") == "deny"


@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_row_kept_as_typed_by_an_earlier_build_is_read_the_same_way(store, decision):
    _rule(store, "*", "allow")
    _saved_before(store, STREET + ".de", decision)

    assert _decides(store, "xn--strae-oqa.de") == decision
    assert _decides(store, "strasse.de") == decision
    assert _decides(store, "example.org") == "allow"


@pytest.mark.parametrize(
    "kept",
    ["XN--STRAE-OQA.DE", "https://xn--strae-oqa.de/a/page", "xn--strae-oqa.de:443"],
)
def test_a_row_kept_as_typed_for_the_2008_name_denies_the_host_as_it_is_named(
    store, kept
):
    """The host as the client named it is still asked about, beside its 2003 spelling."""

    _rule(store, "*", "allow")
    _saved_before(store, kept, "deny")

    assert _decides(store, "xn--strae-oqa.de") == "deny"
    assert _decides(store, "strasse.de") == "allow"


@pytest.mark.parametrize("tool", ["web_fetch", "web_download"])
def test_a_rule_for_another_tool_is_matched_as_its_text_stands(tool):
    """Only the host of a fetch or a download is read in two spellings."""

    assert (
        permissions._target_matches("bash", "deny", "xn--strae-oqa.de", "strasse.de")
        is False
    )
    assert (
        permissions._target_matches(tool, "deny", "xn--strae-oqa.de", "strasse.de")
        is True
    )
    assert (
        permissions._target_matches(tool, "allow", "xn--strae-oqa.de", "strasse.de")
        is False
    )


# -- sweeps --------------------------------------------------------------------

LATIN = ["a", "e", "s", "z", SHARP_S]
GREEK_LETTERS = [chr(0x3B1), chr(0x3BF), SIGMA, FINAL_SIGMA]


def _labels(letters: list[str], odd: str) -> list[str]:
    return [
        "".join(body)
        for size in (1, 2, 3, 4)
        for body in itertools.product(letters, repeat=size)
        if odd in body
    ]


SWEPT = _labels(LATIN, SHARP_S) + _labels(GREEK_LETTERS, FINAL_SIGMA)


def test_the_sweep_is_of_names_the_two_spell_differently():
    assert len(SWEPT) == len(set(SWEPT)) == 440 + 220
    for label in SWEPT:
        assert label.encode("idna").decode("ascii") != _punycode(label), ascii(label)


def test_every_swept_name_is_denied_in_both_spellings_and_opened_in_one():
    for label in SWEPT:
        typed = label + ".example"
        in_2003 = typed.encode("idna").decode("ascii")
        in_2008 = _punycode(label) + ".example"
        # A deny as ``deny_rule_pattern`` writes it and as typed; an allow as
        # ``rule_pattern`` writes it, which is what a fetch's card stores.
        kept = egress.deny_rule_pattern(typed)
        allow = egress.rule_pattern(typed)
        assert kept == allow == in_2003, ascii(typed)
        assert egress.domain_of(typed) == _target(typed) == in_2003, ascii(typed)
        for decision, deny in itertools.product(("deny", "ask"), (kept, typed)):
            assert permissions._target_matches(TOOL, decision, in_2008, deny), ascii(
                typed
            )
            assert permissions._target_matches(TOOL, decision, in_2003, deny), ascii(
                typed
            )
            # Not a name beside it.
            assert not permissions._target_matches(TOOL, decision, "x" + in_2008, deny)
        assert permissions._target_matches(TOOL, "allow", in_2003, allow), ascii(typed)
        assert not permissions._target_matches(TOOL, "allow", in_2008, allow), ascii(
            typed
        )


def test_the_swept_2008_names_are_the_idna_package_s():
    idna = pytest.importorskip("idna")

    asked = 0
    for label in SWEPT:
        try:
            encoded = idna.encode(label + ".example", uts46=True).decode("ascii")
        except idna.IDNAError:
            continue
        asked += 1
        assert encoded == _punycode(label) + ".example", ascii(label)
    assert asked > 600, asked


# -- a fetch -------------------------------------------------------------------


def test_a_fetch_of_the_2008_name_is_let_through_where_nothing_denies_it(store):
    """The scenario below is live: with no deny the fetch is allowed."""

    _rule(store, "*", "allow")

    assert _decides(store, "xn--strae-oqa.de:443") == "allow"


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_a_fetch_cannot_reach_a_denied_name_in_its_2008_spelling(
    store, typed, in_2003, in_2008
):
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _decides(store, in_2008 + ":443") == "deny"
    assert _decides(store, in_2003 + ":443") == "deny"


@pytest.mark.parametrize("target", ["XN--STRAE-OQA.DE:443", "Xn--Strae-Oqa.De:443"])
def test_a_fetch_cannot_reach_it_by_writing_the_2008_name_in_capitals(store, target):
    """A fetch asks about a host in lower case, so its label is read."""

    _rule(store, "*", "allow")
    _rule(store, STREET + ".de", "deny")

    assert _target(target) == "xn--strae-oqa.de"
    assert _decides(store, target) == "deny"
