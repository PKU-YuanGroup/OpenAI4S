"""R8-REV-3: an international label in a glob is stored the way a host is asked about.

A request for ``shop.b<u-umlaut>cher.example`` is asked about under the
name a client dials, ``shop.xn--bcher-kva.example`` (R1-NET-12), and a rule
that names a host is stored under that name too. A glob was only put in
lower case: ``*.b<u-umlaut>cher.example`` kept its raw label, which no
request's host is spelled with. As a deny it denied nothing; as an allow it
was listed on Settings -> Network as a rule in effect and opened nothing.

Now a label of a glob that holds no wildcard is stored in its ASCII form,
by the codec that spells a request's host. A label with a wildcard in it
cannot be: the ASCII form of part of a label is not part of the label's
ASCII form. It is kept as typed, and so is a label with a character class
in it.

A rule saved before with the raw label keeps its text. The gate reads it
both ways (R7-REV-3): as a deny it now denies. As an allow it answers a
host only where both readings match, and the list leaves it out where the
two cannot: they begin or end with different text.

Offline: nothing here is fetched.
"""

from __future__ import annotations

import fnmatch
import itertools
import random

import pytest

from openai4s import egress
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope
from tests import test_r6_rev_network_rule_reading as _r6

daemon = _scope.daemon

TOOL = "request_network_access"
U = chr(0xFC)  # u with an umlaut
BUECHER = "b" + U + "cher"
BUECHER_ASCII = "xn--bcher-kva"
MUENCHEN = "m" + U + "nchen"
MUENCHEN_ASCII = "xn--mnchen-3ya"
REI = chr(0x4F8B) + chr(0x3048)  # the two characters of the IDN test name
REI_ASCII = "xn--r8jz45g"
SHARP_S = chr(0xDF)
E_ACUTE = chr(0xE9)
STOP = chr(0x3002)


def test_the_names_used_here_are_what_the_codec_spells():
    assert BUECHER.encode("idna") == BUECHER_ASCII.encode()
    assert MUENCHEN.encode("idna") == MUENCHEN_ASCII.encode()
    assert REI.encode("idna") == REI_ASCII.encode()
    assert ("stra" + SHARP_S + "e").encode("idna") == b"strasse"
    assert (E_ACUTE + "-").encode("idna") == b"xn----9fa"
    assert (E_ACUTE + "example_").encode("idna") == b"xn--example_-90a"


STORED = [
    (f"*.{BUECHER}.example", f"*.{BUECHER_ASCII}.example"),
    (f"*.{BUECHER.upper()}.Example", f"*.{BUECHER_ASCII}.example"),
    (f"{BUECHER}.*", f"{BUECHER_ASCII}.*"),
    (f"*.{BUECHER}.*", f"*.{BUECHER_ASCII}.*"),
    (f"?.{MUENCHEN}.example", f"?.{MUENCHEN_ASCII}.example"),
    (f"*.{MUENCHEN}.{BUECHER}.example", f"*.{MUENCHEN_ASCII}.{BUECHER_ASCII}.example"),
    (f"*.{REI}.jp", f"*.{REI_ASCII}.jp"),
    (f"*{STOP}{BUECHER}{STOP}example", f"*.{BUECHER_ASCII}.example"),
    (f"*.{BUECHER}.example{STOP}", f"*.{BUECHER_ASCII}.example"),
    (f"*.stra{SHARP_S}e.example", "*.strasse.example"),
    (f"api-*.{BUECHER}.example", f"api-*.{BUECHER_ASCII}.example"),
    (f"*.{BUECHER}.example:443", f"*.{BUECHER_ASCII}.example"),
    # A dot written so that it is no wildcard is a dot: the label beside
    # it holds a bracket and is kept, and the others are told apart.
    (f"*.{BUECHER}.x[.]y", f"*.{BUECHER_ASCII}.x[.]y"),
]

#: With a character class in another label: an allow is stored with the
#: plain label in its ASCII form. (A deny keeps a class as typed, R7-REV-6.)
STORED_WITH_A_CLASS = [
    (f"[a-c].{BUECHER}.example", f"[a-c].{BUECHER_ASCII}.example"),
    (f"*.{BUECHER}.[a-c]x.example", f"*.{BUECHER_ASCII}.[a-c]x.example"),
    (f"*.{BUECHER}.[!x]*.{MUENCHEN}", f"*.{BUECHER_ASCII}.[!x]*.{MUENCHEN_ASCII}"),
]

#: A label with a wildcard or a class in it, a label the codec refuses or
#: spells with a character no label has, a dot in a class, a colon or a
#: slash: kept as typed.
KEPT = [
    f"b{U}*.example",
    f"*{U}.example",
    f"?{U}cher.example",
    f"[bm]{U}cher.example",
    f"{U}[a-c].example",
    f"*.{BUECHER}.[a.c].example",
    f"*.{BUECHER}[.]example",
    f"*.{BUECHER}.[!.]x",
    f"*.{BUECHER}.example/x",
    f"*.{BUECHER}.example:44x",
    f"{U}.https://https://*",
    "*." + U * 64 + ".example",
    "*.a" + chr(0xFE61) + "b.example",  # a small asterisk: "*" to the codec
    "*.a" + chr(0x2024) + "b" + U + ".example",  # a one-dot leader: "." to it
    "*.a " + U + ".example",  # a space: no label has one
    "*.xn--" + U + ".example",  # the codec refuses a raw label so prefixed
]


@pytest.mark.parametrize("typed, stored", STORED)
def test_a_label_without_a_wildcard_is_stored_in_its_ascii_form(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored
    assert not egress.rule_matches_nothing(stored)
    # As many wildcards as were typed, where they were typed.
    assert [ch for ch in stored if ch in "*?"] == [ch for ch in typed if ch in "*?"]


@pytest.mark.parametrize("typed, stored", STORED_WITH_A_CLASS)
def test_a_class_in_another_label_does_not_keep_a_plain_one_raw(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored
    assert egress.deny_rule_pattern(typed) == typed


@pytest.mark.parametrize("typed", KEPT)
def test_what_cannot_be_spelled_in_ascii_is_kept_as_typed(typed):
    assert egress.rule_pattern(typed) == typed
    assert egress.rule_pattern(egress.rule_pattern(typed)) == typed


#: A dot at the end is dropped where a letter or digit stands before it
#: (R5-REV-2). A raw label may end in neither and its ASCII form in one.
DOT_AT_THE_END = [
    (f"*.{E_ACUTE}-.", "*.xn----9fa"),
    (f"*.{E_ACUTE}example_.", "*.xn--example_-90a"),
    (f"[a-c].{E_ACUTE}-{STOP}", "[a-c].xn----9fa"),
    (f"*.{E_ACUTE}-..", "*.xn----9fa"),
    (f"*.{BUECHER}.", f"*.{BUECHER_ASCII}"),
    (f"*.{E_ACUTE}*.", f"*.{E_ACUTE}*."),  # after a wildcard the dot is kept
]


@pytest.mark.parametrize("typed, stored", DOT_AT_THE_END)
def test_the_dot_at_the_end_is_judged_on_the_text_that_is_stored(typed, stored):
    """Judged on the label as typed, the dot went on the second saving."""
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored


def test_sweep_a_glob_with_international_labels_is_stored_once():
    """What is stored is stored as itself, as an allow and as a deny."""
    rng = random.Random(20261214)
    pieces = [
        BUECHER,
        E_ACUTE,
        REI,
        SHARP_S,
        chr(0x130),  # a capital I with a dot: two characters in lower case
        chr(0x600),  # a sign the codec lets by and no screen shows a letter for
        "a",
        "x1",
        "-",
        "_",
        ".",
        STOP,
        "*",
        "?",
        "[a-c]",
        "[!x]",
        "[.]",
    ]
    globs = respelled = dotted = 0
    for _ in range(8000):
        typed = _r6._draw(rng, pieces, most=6)
        stored = egress.rule_pattern(typed)
        assert egress.rule_pattern(stored) == stored, (typed, stored)
        denied = egress.deny_rule_pattern(typed)
        assert egress.deny_rule_pattern(denied) == denied, (typed, denied)
        if not egress.rule_names_host(stored):
            globs += 1
            respelled += "xn--" in stored
            dotted += stored.endswith(".")

    # Measured: 5183 globs, 298 with a label respelled, 304 ending in a dot.
    assert globs > 3500 and respelled > 200 and dotted > 200, (
        globs,
        respelled,
        dotted,
    )


@pytest.mark.parametrize(
    "asked",
    [
        f"https://shop.{BUECHER}.example/",
        f"https://shop.{BUECHER_ASCII}.example/",
        f"https://Shop.{BUECHER.upper()}.Example:8443/x",
        f"shop.{BUECHER}.example",
        f"a.b.{BUECHER}.example",
    ],
)
def test_the_stored_glob_matches_the_host_however_the_request_spells_it(asked):
    stored = egress.rule_pattern(f"*.{BUECHER}.example")

    assert perm_match(egress.domain_of(asked), stored)


@pytest.mark.parametrize(
    "asked",
    [
        "https://shop.bucher.example/",
        f"https://{BUECHER}.example.org/",
        "bcher.example",
    ],
)
def test_the_stored_glob_matches_no_other_name(asked):
    stored = egress.rule_pattern(f"*.{BUECHER}.example")

    assert not perm_match(egress.domain_of(asked), stored)


def test_an_ascii_label_is_what_the_codec_gives_back():
    """Every label goes to the codec, and an ASCII one comes back as it is
    or is refused for its length: then it is kept, beside one respelled."""
    for label in ("example", "a", "0", "-", "x-1", "_dmarc", BUECHER_ASCII, "a" * 63):
        assert label.encode("idna") == label.encode()

    long_label = "a" * 64
    with pytest.raises(UnicodeError):
        long_label.encode("idna")
    assert (
        egress.rule_pattern(f"*.{long_label}.{BUECHER}")
        == f"*.{long_label}.{BUECHER_ASCII}"
    )


def test_a_label_with_an_underscore_is_spelled_as_a_request_spells_it():
    """Not a letter, digit or hyphen, and names are written with it."""
    assert egress.domain_of(f"https://_dmarc{U}.example/") == "xn--_dmarc-8ya.example"
    assert egress.rule_pattern(f"*._dmarc{U}.example") == "*.xn--_dmarc-8ya.example"


def test_sweep_each_plain_label_is_spelled_as_the_codec_spells_it():
    """Label by label: the codec's form where there is no wildcard, else as typed."""
    rng = random.Random(20261209)
    plain = ["example", "a", "x-1", BUECHER, MUENCHEN, REI, "stra" + SHARP_S + "e", U]
    wild = ["*", "?", "a*", "*-b", "?x?"]
    converted = checked = 0
    for _ in range(4000):
        labels = [
            rng.choice(wild if rng.random() < 0.4 else plain)
            for _ in range(rng.randint(1, 5))
        ]
        if not any(label in wild for label in labels):
            continue  # a name, not a glob
        typed = ".".join(labels)
        if all(not any(ch.isalnum() for ch in label) for label in labels):
            continue  # only wildcards and dots: stored as typed, or as "*"
        expected = ".".join(
            label if label in wild else label.encode("idna").decode("ascii")
            for label in labels
        )
        converted += expected != typed
        checked += 1
        assert egress.rule_pattern(typed) == expected, typed
        assert egress.rule_pattern(expected) == expected, typed

    assert checked > 1500 and converted > 800, (checked, converted)


# -- the gate ----------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as a build before this one stored it: the raw label."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _decides(store, url: str) -> str:
    return store.resolve_permission(
        root_frame_id=None,
        project_id=None,
        tool=TOOL,
        pattern_input=egress.domain_of(url),
    )


@pytest.mark.parametrize(
    "typed", [f"*.{BUECHER}.example", f"*.{BUECHER_ASCII}.example"]
)
def test_a_deny_typed_either_way_denies_the_host_spelled_either_way(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _decides(store, f"https://shop.{BUECHER}.example/") == "deny"
    assert _decides(store, f"https://shop.{BUECHER_ASCII}.example/") == "deny"
    assert _decides(store, "https://shop.bucher.example/") == "allow"


def test_a_deny_typed_with_a_class_and_the_raw_label_denies(daemon):
    """Kept as typed (R7-REV-6) and read both ways by the gate (R7-REV-3)."""
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, f"[a-c].{BUECHER}.example", "deny")

    assert _decides(store, f"https://b.{BUECHER}.example/") == "deny"
    assert _decides(store, f"https://b.{BUECHER_ASCII}.example/") == "deny"
    assert _decides(store, f"https://d.{BUECHER}.example/") == "allow"
    assert _decides(store, "https://b.bucher.example/") == "allow"


def test_an_allow_typed_with_the_raw_label_answers(daemon):
    _config, store, _handler = daemon
    _rule(store, f"*.{BUECHER}.example", "allow")

    assert _decides(store, f"https://shop.{BUECHER}.example/") == "allow"
    assert _decides(store, "https://shop.bucher.example/") != "allow"


def test_a_deny_saved_with_the_raw_label_denies_now(daemon):
    """Read both ways by the gate (R7-REV-3): as stored, and as it is stored now."""
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, f"*.{BUECHER}.example", "deny")

    assert _decides(store, f"https://shop.{BUECHER}.example/") == "deny"
    assert _decides(store, "https://shop.bucher.example/") == "allow"


def test_an_allow_saved_with_the_raw_label_answers_nothing_until_saved_again(daemon):
    _config, store, _handler = daemon
    _saved_before(store, f"*.{BUECHER}.example", "allow")

    assert _decides(store, f"https://shop.{BUECHER}.example/") != "allow"
    assert egress.rule_matches_nothing(f"*.{BUECHER}.example")

    _rule(store, f"*.{BUECHER}.example", "allow")
    assert _decides(store, f"https://shop.{BUECHER}.example/") == "allow"


# -- what the list leaves out --------------------------------------------------


@pytest.mark.parametrize(
    "saved",
    [
        f"*.{BUECHER}.example",  # ends otherwise than its ASCII form does
        f"{BUECHER}.*",  # begins otherwise
        f"shop.{BUECHER}.*",
        f"*.{MUENCHEN}.{BUECHER}.example",
        f"?.{BUECHER}.example",
    ],
)
def test_a_glob_saved_with_the_raw_label_is_left_out_of_the_list(saved):
    """As an allow it answers a host both readings match, and none can be."""
    assert egress.rule_pattern(saved) != saved
    assert egress.rule_matches_nothing(saved)
    assert not egress.rule_matches_nothing(egress.rule_pattern(saved))


def test_a_glob_whose_two_readings_may_both_match_is_still_listed():
    """Judged where it is certain: with a wildcard at both ends the two
    readings may both match some text, and the rule stays a row."""
    saved = f"*.{BUECHER}.*"

    assert egress.rule_pattern(saved) == f"*.{BUECHER_ASCII}.*"
    assert not egress.rule_matches_nothing(saved)
    both = f"a.{BUECHER}.{BUECHER_ASCII}.b"
    assert perm_match(both, saved) and perm_match(both, egress.rule_pattern(saved))


def test_a_label_with_a_wildcard_and_a_raw_letter_is_kept_and_still_listed():
    """A limit, written down: there is no ASCII form to store, the rule
    matches no name a client dials, and it is not judged to match none."""
    typed = f"b{U}*.example"

    assert egress.rule_pattern(typed) == typed
    assert not egress.rule_matches_nothing(typed)
    assert not perm_match(egress.domain_of(f"https://{BUECHER}.example/"), typed)


def test_two_globs_that_begin_or_end_otherwise_match_no_text_together():
    assert egress._cannot_both_match("*.a", "*.b")
    assert egress._cannot_both_match("a.*", "b.*")
    assert egress._cannot_both_match("a*c", "a*d")
    assert egress._cannot_both_match("ab*", "ac*")
    # One begins as the other does, and ends as it does: not told apart.
    assert not egress._cannot_both_match("*.a", "*a")
    assert not egress._cannot_both_match("a*", "ab*")
    assert not egress._cannot_both_match("*", "a")
    assert not egress._cannot_both_match("*a*", "*b*")
    # A class or a wildcard ends the text a glob is known to begin with.
    assert not egress._cannot_both_match("a[bc]*", "ab*")
    assert not egress._cannot_both_match("a?c", "abc")
    assert egress._cannot_both_match("a?c", "b?c")
    # Text with neither is all there is to match: it begins and ends with it.
    assert egress._cannot_both_match("a[b]", "a*c")
    assert egress._cannot_both_match("[b]c", "a*c")
    assert not egress._cannot_both_match("a[b]c", "a*c")


def test_sweep_two_globs_said_to_match_nothing_together_match_no_text_together():
    """Against the matcher: every text of up to five characters.

    With a space among them, and `` *`` at a pattern's end: the matcher
    takes the stem of ``<stem> *`` too, which does not begin with all the
    text that pattern begins with.
    """
    rng = random.Random(20261212)
    plain = ["a", "b", ".", " "]
    pieces = plain + ["*", "?", "[ab]", "[!a]"]
    texts = [
        "".join(chars)
        for n in range(6)
        for chars in itertools.product("ab. ", repeat=n)
    ]

    def draw() -> str:
        if rng.random() < 0.3:
            return _r6._draw(rng, plain, most=3) + " *"
        return _r6._draw(rng, pieces, most=4)

    apart = together = by_its_stem = 0
    for _ in range(2500):
        one, other = draw(), draw()
        common = [
            text for text in texts if perm_match(text, one) and perm_match(text, other)
        ]
        if egress._cannot_both_match(one, other):
            apart += 1
            assert common == [], (one, other, common[:3])
        else:
            together += bool(common)
            by_its_stem += any(
                not fnmatch.fnmatchcase(text, one)
                or not fnmatch.fnmatchcase(text, other)
                for text in common
            )

    # Measured: 1074 pairs told apart. Of the others 616 share a text, 145 of
    # them one that the matcher takes by a stem and ``fnmatch`` does not.
    assert apart > 750 and together > 400 and by_its_stem > 90, (
        apart,
        together,
        by_its_stem,
    )
