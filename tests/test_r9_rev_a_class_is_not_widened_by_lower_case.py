"""R9-REV-5: a character class in a network rule is not made wider by lower case.

A glob typed for a network rule is stored in lower case (R3-NET-6): a
request names its host in lower case, so ``*.Example.ORG`` kept as typed
matched nothing. A character class was put in lower case with the text
around it, and lower case is not the same class:

* a range that ends on a capital reaches further: ``[0-Z]`` is the digits,
  seven signs and the capitals, and ``[0-z]`` has ``_`` and five more signs;
* an empty range becomes one: ``[_-A]`` matches nothing, ``[_-a]`` matches
  ``_``, a backtick and ``a``;
* a letter becomes two characters: the lower case of a capital I with a dot
  is ``i`` and a combining dot, so ``[<that I>]``, one character that no
  host is written with, became a class that matches ``i``;
* a negated range turns over: ``[!Z-a]`` leaves ``a`` and ``_`` out, and
  ``[!z-a]``, with nothing in its range, matches every character.

So an allow typed with such a class opened hosts it did not name. Now a
class is stored in lower case where that matches no ASCII character but
those the typed class matches, as typed or written as a capital (not the
second for a negated class, which names what it leaves out), and as typed
otherwise. What is stored is the same as before wherever lower case was no
wider.

A deny or an ask is the other way about: it is never narrower than it was.
The gate reads it with every class in lower case as well, and with the text
around a class in lower case and the class as typed. The fifth independent
review found the allow's side.

Offline: nothing here is fetched.
"""

from __future__ import annotations

import fnmatch
import itertools

import pytest

from openai4s import egress
from openai4s.storage import permissions
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon

TOOL = "request_network_access"
DOTTED_I = chr(0x130)
KELVIN = chr(0x212A)
IDEOGRAPHIC = chr(0x3002)

#: Visible ASCII as a host is asked about: no capital letter.
ASKED_IN = [chr(i) for i in range(0x21, 0x7F) if not chr(i).isupper()]


def fullwidth(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


def test_what_lower_case_makes_of_these_classes():
    """The premise, as the matcher reads each class."""

    def matched(cls: str) -> str:
        return "".join(ch for ch in ASKED_IN if fnmatch.fnmatchcase(ch, cls))

    assert matched("[0-Z]") == "0123456789:;<=>?@"
    assert matched("[0-z]") == "0123456789:;<=>?@[\\]^_`abcdefghijklmnopqrstuvwxyz"
    assert matched("[_-A]") == ""
    assert matched("[_-a]") == "_`a"
    assert DOTTED_I.lower() == "i" + chr(0x307)
    assert matched("[" + DOTTED_I + "]") == ""
    assert matched("[" + DOTTED_I.lower() + "]") == "i"
    assert "a" not in matched("[!Z-a]") and "_" not in matched("[!Z-a]")
    assert matched("[!z-a]") == "".join(ASKED_IN)
    assert KELVIN.lower() == "k"


def test_the_capitals_of_an_ascii_letter():
    """Every character whose lower case is one ASCII character: A-Z and the Kelvin sign."""

    import sys

    found = {
        chr(i)
        for i in range(sys.maxunicode + 1)
        if chr(i).lower() != chr(i)
        and len(chr(i).lower()) == 1
        and ord(chr(i).lower()) < 128
    }
    assert found == set("ABCDEFGHIJKLMNOPQRSTUVWXYZ") | {KELVIN}


def named(cls: str, ch: str) -> bool:
    """Whether the typed class names ``ch``: as typed, or written as a capital.

    A negated class names what it leaves out, so only as typed.
    """

    if fnmatch.fnmatchcase(ch, cls):
        return True
    if cls.startswith("[!") or not "a" <= ch <= "z":
        return False
    capitals = [ch.upper()] + ([KELVIN] if ch == "k" else [])
    return any(fnmatch.fnmatchcase(capital, cls) for capital in capitals)


#: ``(typed, stored)``: lower case would open more than the class names in
#: either case, so the class is kept as typed. The text around it is stored
#: as it always was.
KEPT = [
    ("[0-Z]x.example", "[0-Z]x.example"),
    ("[_-A]x.example", "[_-A]x.example"),
    ("[9-A]x.example", "[9-A]x.example"),
    ("[" + DOTTED_I + "]x.example", "[" + DOTTED_I + "]x.example"),
    ("[a" + DOTTED_I + "]x.example", "[a" + DOTTED_I + "]x.example"),
    ("*.[0-Z].Example.ORG", "*.[0-Z].example.org"),
    ("[0-Z]x.Example:443", "[0-Z]x.example"),
    ("[0-Z]x.Example" + IDEOGRAPHIC, "[0-Z]x.example"),
    ("[0-Z]x.example.", "[0-Z]x.example"),
    (fullwidth("[0-Z]x.example"), "[0-Z]x.example"),
    ("  [0-Z]x.example  ", "[0-Z]x.example"),
    ("[0-Z][A-C]x.example", "[0-Z][a-c]x.example"),
    # A negated range that turns over in lower case.
    ("[!Z-a]x.example", "[!Z-a]x.example"),
    ("[!A-_]x.example", "[!A-_]x.example"),
    ("*.[!Z-a].Example.ORG", "*.[!Z-a].example.org"),
    # A negated class names what it leaves out, not the capitals of it:
    # this one leaves ``a`` out and lets ``A`` in, and in lower case, its
    # range ``b`` alone, it would let ``a`` in.
    ("[!B-b[-`]x.example", "[!B-b[-`]x.example"),
    # An input method's stop in a class is the dot it stands for when the
    # class is judged. Judged with the stop itself the range is empty in
    # either case, so lower case passed for no wider, and ``[.-z]`` was
    # what the dot made of it.
    ("[" + IDEOGRAPHIC + "-Z]x.example", "[.-Z]x.example"),
    # One class kept and the one after it in lower case.
    (
        "[" + DOTTED_I + "Y-_][A-C]x.example",
        "[" + DOTTED_I + "Y-_][a-c]x.example",
    ),
]

#: ``(typed, stored)``: lower case is no wider, and is what is stored, as before.
AS_BEFORE = [
    ("[A-C]x.example", "[a-c]x.example"),
    ("[a-c]x.example", "[a-c]x.example"),
    ("[!A-Z]*", "[!a-z]*"),
    ("[A]x.example", "[a]x.example"),
    ("[A-z]x.example", "[a-z]x.example"),
    ("[A-_]x.example", "[a-_]x.example"),
    ("[!0-Z]x.example", "[!0-z]x.example"),
    ("[" + KELVIN + "]x.example", "[k]x.example"),
    ("*.[A-C].Example.ORG", "*.[a-c].example.org"),
    ("*.Example.ORG", "*.example.org"),
    ("[A-C]x.Example:443", "[a-c]x.example"),
    ("[::1]*", "[[]::1]*"),
    ("[A:B]*.Example", "[[]a:b]*.example"),
]


@pytest.mark.parametrize(
    "typed, stored",
    KEPT + AS_BEFORE,
    ids=[ascii(typed) for typed, _s in KEPT + AS_BEFORE],
)
def test_how_an_allow_with_a_class_is_stored(typed, stored):
    assert egress.rule_pattern(typed) == stored
    # Stored once: it is the text it would be stored as again.
    assert egress.rule_pattern(stored) == stored


#: What a class is typed with, for the sweeps below.
PIECES = ["A", "C", "Z", "a", "c", "z", "0", "9", "_", "-", ":", "K", KELVIN, DOTTED_I]
CLASSES = [
    "[" + bang + "".join(body) + "]"
    for size in (1, 2, 3)
    for body in itertools.product(PIECES, repeat=size)
    for bang in ("", "!")
]


def test_the_sweep_is_of_classes():
    """Each swept text is one bracket group to the matcher, and many change in lower case."""

    assert len(CLASSES) == len(set(CLASSES)) == 2 * (14 + 14**2 + 14**3)
    for cls in CLASSES:
        tokens = egress._glob_tokens(cls)
        assert len(tokens) == 1 and tokens[0][0] in ("class", "literal"), cls
    assert sum(cls.lower() != cls for cls in CLASSES) > 2000


def _first_is_a_bracketed_colon(cls: str) -> bool:
    """A first group holding a colon is read as an address's bracket (R6-REV-4)."""

    return ":" in cls


def test_no_allow_is_wider_than_the_class_typed_for_it():
    wider_in_lower_case = 0
    for cls in CLASSES:
        typed = cls + "x.example"
        stored = egress.rule_pattern(typed)
        for ch in ASKED_IN:
            if perm_match(ch + "x.example", stored):
                assert named(cls, ch), (typed, stored, ch)
        assert egress.rule_pattern(stored) == stored, (typed, stored)
        if _first_is_a_bracketed_colon(cls):
            assert stored.startswith("[[]"), (typed, stored)
            continue
        lowered = typed.lower()
        if all(
            named(cls, ch)
            for ch in ASKED_IN
            if fnmatch.fnmatchcase(ch + "x.example", lowered)
        ):
            # Lower case was no wider: stored as it was before.
            assert stored == lowered, (typed, stored)
        else:
            wider_in_lower_case += 1
            assert stored == typed, (typed, stored)

    assert wider_in_lower_case > 500, wider_in_lower_case


def test_a_class_inside_a_name_is_judged_the_same():
    """Not first, so with no bracket to read as an address's: every class of the sweep."""

    for cls in CLASSES:
        typed = "*." + cls + "x.Example"
        stored = egress.rule_pattern(typed)
        for ch in ASKED_IN:
            if perm_match("a." + ch + "x.example", stored):
                assert named(cls, ch), (typed, stored, ch)
        assert egress.rule_pattern(stored) == stored, (typed, stored)
        assert stored in ("*." + cls + "x.example", "*." + cls.lower() + "x.example")


def _denied(typed: str, host: str) -> bool:
    stored = egress.deny_rule_pattern(typed)
    return permissions._target_matches(TOOL, "deny", host, stored)


def test_no_deny_is_narrower_than_its_class_typed_or_in_lower_case():
    """A deny matches what the class matches as typed, and what it matched in lower case."""

    by_lower_case_alone = 0
    for cls in CLASSES:
        if cls == "[:]":
            # One colon in brackets, standing first, is no class to the
            # matcher and is stored the allow's way: a known gap, not this
            # change's.
            continue
        for typed in (cls + "x.example", "*." + cls + "x.Example"):
            lowered = typed.lower()
            for ch in ASKED_IN:
                host = lowered.replace(cls.lower(), ch, 1).replace("*", "a")
                as_typed = fnmatch.fnmatchcase(host, typed)
                in_lower_case = fnmatch.fnmatchcase(host, lowered)
                if as_typed or in_lower_case:
                    assert _denied(typed, host), (typed, host)
                    by_lower_case_alone += in_lower_case and not as_typed
            # An ask is read the same way.
            stored = egress.deny_rule_pattern(typed)
            assert permissions._target_matches(
                TOOL, "ask", "0x.example", stored
            ) == _denied(typed, "0x.example")

    assert by_lower_case_alone > 1000, by_lower_case_alone


def test_the_whole_text_in_lower_case_is_the_pieces_in_lower_case():
    """The reading a glob was stored by before: ``text.lower()``."""

    sigma = chr(0x3A3)
    for cls in CLASSES[::7]:
        for typed in (
            cls + "x.Example",
            "*." + cls + sigma + ".A" + sigma + cls,
            sigma + cls,
        ):
            assert egress._in_lower_case(typed, str.lower) == typed.lower(), ascii(
                typed
            )


# -- the gate ------------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as an earlier build stored it."""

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


@pytest.mark.parametrize(
    "typed, stored, opened, closed",
    [
        (
            "[0-Z]x.example",
            "[0-Z]x.example",
            ["1x.example"],
            ["ax.example", "_x.example"],
        ),
        ("[_-A]x.example", "[_-A]x.example", [], ["_x.example", "ax.example"]),
        (
            "[" + DOTTED_I + "]x.example",
            "[" + DOTTED_I + "]x.example",
            [],
            ["ix.example"],
        ),
        (
            "[!Z-a]x.example",
            "[!Z-a]x.example",
            ["bx.example"],
            ["ax.example", "_x.example"],
        ),
        (
            "[A-C]x.example",
            "[a-c]x.example",
            ["ax.example", "cx.example"],
            ["dx.example"],
        ),
        (
            "[!B-b[-`]x.example",
            "[!B-b[-`]x.example",
            ["cx.example", "1x.example"],
            ["ax.example", "bx.example", "_x.example"],
        ),
        (
            "[" + IDEOGRAPHIC + "-Z]x.example",
            "[.-Z]x.example",
            ["1x.example"],
            ["ax.example", "_x.example"],
        ),
    ],
    ids=[
        "a_range_to_a_capital",
        "an_empty_range",
        "a_dotted_capital_i",
        "negated",
        "as_before",
        "negated_and_let_in_by_lower_case",
        "a_stop_of_an_input_method_in_the_class",
    ],
)
def test_an_allow_typed_with_a_class_opens_what_it_names(
    daemon, typed, stored, opened, closed
):
    _config, store, _handler = daemon
    if typed == "[" + DOTTED_I + "]x.example":
        # Item 14: a class of one letter is that letter, and a host is never
        # written with this capital, so the allow matches no request and is
        # not saved.
        with pytest.raises(permissions.NetworkRuleRefused):
            _rule(store, typed, "allow")
        assert egress.rule_pattern(typed) == stored
        assert _stored(store) == set()
        return
    _rule(store, typed, "allow")

    for host in opened:
        assert _decides(store, host) == "allow", host
    for host in closed:
        assert _decides(store, host) != "allow", host
    assert _stored(store) == {(stored, "allow")}


@pytest.mark.parametrize(
    "typed, denied, open_",
    [
        # As before: what it matches in lower case is denied too.
        ("[0-Z]x.example", ["1x.example", "ax.example", "_x.example"], "-x.example"),
        ("[_-A]x.example", ["_x.example", "ax.example"], "bx.example"),
        ("[" + DOTTED_I + "]x.example", ["ix.example"], "jx.example"),
        ("[!Z-a]x.example", ["bx.example", "ax.example", "_x.example"], "x.example"),
        # A class first with a colon in it, and capitals: no reading matched.
        ("[A:B]*.Example", ["a.example", "bc.example"], "c.example"),
        ("[A:B]*.Example:443.", ["a.example"], "c.example"),
        # Capitals around a class typed in capitals: the class as typed too.
        ("[!A-Z]*.Example.ORG", ["x.example.org", "1.example.org"], "example.org"),
        # One class kept as typed and one in lower case, as an allow typed
        # with this text is stored: an underscore is in the first class as
        # typed alone, and ``a`` in the second in lower case alone.
        (
            "[" + DOTTED_I + "Y-_][A-C]x.example",
            ["_ax.example", "_bx.example", "iax.example"],
            "_dx.example",
        ),
    ],
    ids=ascii,
)
def test_a_deny_typed_with_a_class_denies_in_each_reading(daemon, typed, denied, open_):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    for host in denied:
        assert _decides(store, host) == "deny", host
    assert _decides(store, open_) == "allow"


def test_a_row_an_earlier_build_stored_in_lower_case_is_read_as_it_stands(daemon):
    """It is not rewritten: nothing says what was typed for it."""

    _config, store, _handler = daemon
    _saved_before(store, "[0-z]x.example", "allow")
    assert _decides(store, "ax.example") == "allow"
    assert _decides(store, "_x.example") == "allow"

    with store._lock:
        store._conn.execute("DELETE FROM permission_rules")
        store._conn.commit()
    _rule(store, "*", "allow")
    _saved_before(store, "[i" + chr(0x307) + "]x.example", "deny")
    assert _decides(store, "ix.example") == "deny"
    assert _decides(store, "jx.example") == "allow"
