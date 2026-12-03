"""R9-REV-3: a deny typed with a sharp s denies the host a client of either IDNA dials.

A name typed for a network rule is stored in its ASCII form (R1-NET-12), and
the codec that spells it is Python's, which follows IDNA 2003. IDNA 2008
spells four characters another way, and ``requests`` (through the ``idna``
package), ``httpx`` and a curl built with libidn2 follow that one:

* a sharp s is ``ss`` in 2003 and itself in 2008: the German word for a
  street under ``.de`` is ``strasse.de`` to the one and ``xn--strae-oqa.de``
  to the other;
* a final sigma is a sigma in 2003 and itself in 2008;
* a zero-width non-joiner and joiner are dropped in 2003 and kept in 2008.

The two spellings are two names to a resolver. A deny typed with the sharp s
was stored as ``strasse.de``, and a Cell whose client follows 2008 asked the
kernel's proxy for ``xn--strae-oqa.de``: with a rule allowing every host the
request went through, to the name that was typed for the deny.

Now a deny or an ask is asked about a host in both spellings: the host as
the client named it, and the name its ``xn--`` labels stand for as IDNA 2003
spells it (``egress.asked_readings``). An allow is asked as before, and
opens the name it stores alone. The fifth independent review found it.

Offline: no name here is resolved. The proxy's resolver and connector are
the injected ones of ``test_h62_egress_ask``.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from openai4s.storage import permissions
from tests import test_h62_egress_ask as _h62
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
world = _h62.world

TOOL = "request_network_access"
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
    """Unchanged: one spelling is stored, the one the daemon's own client dials."""

    assert egress.rule_pattern(typed) == in_2003
    assert egress.deny_rule_pattern(typed) == in_2003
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


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as an earlier build stored it: the text as typed."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _decides(store, host: str) -> str:
    return store.resolve_permission(
        root_frame_id=None, project_id=None, tool=TOOL, pattern_input=host
    )


def _stored(store) -> set[tuple[str, str]]:
    return {
        (row["pattern"], row["decision"])
        for row in store.get_permission_rules(scope="global")
        if row["tool"] == TOOL
    }


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_a_deny_denies_the_name_in_both_spellings(daemon, typed, in_2003, in_2008):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _decides(store, in_2008) == "deny"
    assert _decides(store, in_2003) == "deny"
    assert _stored(store) == {("*", "allow"), (in_2003, "deny")}
    # Other names stay open, with an international label or without one.
    assert _decides(store, "xn--bcher-kva.example") == "allow"
    assert _decides(store, "x" + in_2003) == "allow"
    assert _decides(store, "example.org") == "allow"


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
def test_a_deny_typed_any_way_a_name_is_typed_does(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _stored(store) == {("*", "allow"), ("strasse.de", "deny")}
    assert _decides(store, "xn--strae-oqa.de") == "deny"


CHEROKEE_SMALL = chr(0xAB70) + chr(0xAB71)
CHEROKEE_CAPITALS = chr(0x13A0) + chr(0x13A1)

#: ``(typed, as it is stored, as a 2008 client dials it)``, for a letter the two
#: fold another way by its case. None is one of the four characters above. A
#: rule is put in lower case before the codec spells it, so a capital sharp s
#: is stored as ``ss`` and a Cherokee capital as its small letter, whatever the
#: codec makes of the capital itself (R9-LINUX-2: that is not the same in every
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
    """The premise, asked of a rule.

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
    street = "stra" + chr(0x1E9E) + "e.de"
    assert street.lower().encode("idna").decode("ascii") == "strasse.de"
    assert egress.rule_pattern(street) == "strasse.de"


@pytest.mark.parametrize("typed, stored, dialled", FOLDED, ids=FOLDED_IDS)
def test_those_names_are_dialled_so_by_the_idna_package(typed, stored, dialled):
    idna = pytest.importorskip("idna")

    assert idna.encode(typed, uts46=True).decode("ascii") == dialled


@pytest.mark.parametrize("typed, stored, dialled", FOLDED, ids=FOLDED_IDS)
def test_a_deny_covers_a_name_the_two_fold_another_way(daemon, typed, stored, dialled):
    """The gate goes by no list of characters: the label a client wrote is spelled again."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _stored(store) == {("*", "allow"), (stored, "deny")}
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
            deny = egress.deny_rule_pattern(typed)
            assert deny == _punycode(small) + ".example" != dialled, ascii(typed)
            assert permissions._target_matches(TOOL, "deny", dialled, deny), ascii(
                typed
            )
            assert permissions._target_matches(TOOL, "deny", deny, deny), ascii(typed)
            # An allow opens the name it stores alone.
            allow = egress.rule_pattern(typed)
            assert allow == deny, ascii(typed)
            assert not permissions._target_matches(TOOL, "allow", dialled, allow)


def test_the_idna_package_dials_every_cherokee_letter_as_its_capital():
    idna = pytest.importorskip("idna")

    for capital in CHEROKEE:
        for typed in (capital.lower() + ".example", capital + ".example"):
            dialled = idna.encode(typed, uts46=True).decode("ascii")
            assert dialled == _punycode(capital) + ".example", ascii(typed)


def test_a_deny_typed_as_a_glob_denies_below_the_name_in_both_spellings(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "*." + STREET + ".de", "deny")

    assert _stored(store) == {("*", "allow"), ("*.strasse.de", "deny")}
    assert _decides(store, "shop.xn--strae-oqa.de") == "deny"
    assert _decides(store, "shop.strasse.de") == "deny"
    assert _decides(store, "a.b.xn--strae-oqa.de") == "deny"
    assert _decides(store, "shop.xn--strae-oqa.com") == "allow"


def test_an_ask_asks_for_the_name_in_both_spellings(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, STREET + ".de", "ask")

    assert _decides(store, "xn--strae-oqa.de") == "ask"
    assert _decides(store, "strasse.de") == "ask"
    assert _decides(store, "example.org") == "allow"


def test_an_allow_opens_the_name_it_stores_alone(daemon):
    """The other spelling is another name: asking about it is not approving it."""

    _config, store, _handler = daemon
    _rule(store, STREET + ".de", "allow")

    assert _stored(store) == {("strasse.de", "allow")}
    assert _decides(store, "strasse.de") == "allow"
    assert _decides(store, "xn--strae-oqa.de") != "allow"


def test_an_allow_for_the_2008_name_opens_that_one(daemon):
    _config, store, _handler = daemon
    _rule(store, "xn--strae-oqa.de", "allow")

    assert _stored(store) == {("xn--strae-oqa.de", "allow")}
    assert _decides(store, "xn--strae-oqa.de") == "allow"
    assert _decides(store, "strasse.de") != "allow"


def test_a_deny_for_the_2008_name_denies_that_one(daemon):
    """Typed in its ASCII form it names one host, and the 2003 name is another."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "xn--strae-oqa.de", "deny")

    assert _decides(store, "xn--strae-oqa.de") == "deny"
    assert _decides(store, "strasse.de") == "allow"


def test_a_deny_typed_with_two_s_covers_the_sharp_s_too(daemon):
    """It is stored as the deny typed with a sharp s is: a deny is the wider of the two."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "strasse.de", "deny")

    assert _decides(store, "strasse.de") == "deny"
    assert _decides(store, "xn--strae-oqa.de") == "deny"


@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_row_kept_as_typed_by_an_earlier_build_is_read_the_same_way(daemon, decision):
    _config, store, _handler = daemon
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
    daemon, kept
):
    """The host as the client named it is still asked about, beside its 2003 spelling."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, kept, "deny")

    assert _decides(store, "xn--strae-oqa.de") == "deny"
    assert _decides(store, "strasse.de") == "allow"


def test_a_rule_for_another_tool_is_matched_as_its_text_stands(daemon):
    """Only the network card's host is read in two spellings."""

    assert (
        permissions._target_matches("bash", "deny", "xn--strae-oqa.de", "strasse.de")
        is False
    )
    assert (
        permissions._target_matches(TOOL, "deny", "xn--strae-oqa.de", "strasse.de")
        is True
    )
    assert (
        permissions._target_matches(TOOL, "allow", "xn--strae-oqa.de", "strasse.de")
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
        deny = egress.deny_rule_pattern(typed)
        allow = egress.rule_pattern(typed)
        assert deny == allow == in_2003, ascii(typed)
        for decision in ("deny", "ask"):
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


# -- the kernel's egress proxy -------------------------------------------------


def _connect(world, root: str, target: str) -> str:
    lease = world["lease_for"](_h62._Kernel(root, world["store"]))
    with _h62._open(lease, target) as sock:
        return _h62._status(sock)


def test_a_cell_reaches_the_2008_name_where_nothing_denies_it(world):
    """The scenario below is live: with no deny the connection is made."""

    _rule(world["store"], "*", "allow")
    world["attend"]("root-idna-open")

    status = _connect(world, "root-idna-open", "xn--strae-oqa.de:443")

    assert status.startswith("HTTP/1.1 200"), status
    assert world["resolved"] == ["xn--strae-oqa.de"]
    assert len(world["dialled"]) == 1


@pytest.mark.parametrize("typed, in_2003, in_2008", NAMES, ids=IDS)
def test_a_cell_cannot_reach_a_denied_name_in_its_2008_spelling(
    world, typed, in_2003, in_2008
):
    _rule(world["store"], "*", "allow")
    _rule(world["store"], typed, "deny")
    world["attend"]("root-idna-denied")

    status = _connect(world, "root-idna-denied", in_2008 + ":443")
    other = _connect(world, "root-idna-denied", in_2003 + ":443")

    assert status.startswith("HTTP/1.1 403 "), status
    assert other.startswith("HTTP/1.1 403 "), other
    assert world["resolved"] == []
    assert world["dialled"] == []


@pytest.mark.parametrize("target", ["XN--STRAE-OQA.DE:443", "Xn--Strae-Oqa.De:443"])
def test_a_cell_cannot_reach_it_by_writing_the_2008_name_in_capitals(world, target):
    """The proxy asks about a host in lower case, so its label is read."""

    _rule(world["store"], "*", "allow")
    _rule(world["store"], STREET + ".de", "deny")
    world["attend"]("root-idna-capitals")

    status = _connect(world, "root-idna-capitals", target)

    assert status.startswith("HTTP/1.1 403 "), status
    assert world["resolved"] == []
    assert world["dialled"] == []


def test_the_network_page_says_a_deny_closes_the_2008_name(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    assert egress.closed_by_deny("xn--strae-oqa.de") is False

    _rule(store, STREET + ".de", "deny")

    assert egress.closed_by_deny("xn--strae-oqa.de") is True
    assert egress.closed_by_deny("strasse.de") is True
    assert egress.closed_by_deny("xn--bcher-kva.example") is False
