"""R9-REV-2: a URL typed for a rule with a stop after it names its host.

A URL pasted into a sentence brings the sentence's full stop with it.
``https://example.org:443.`` has been stored as ``example.org`` since
R3-NET-6: the stop goes from the end, and what is left is read as the URL.
That last reading was reached only by a text with no ``*``, ``?`` or ``[`` in
it. A URL with one was read as a glob first, and two kinds of URL have one in
their authority:

* an IPv6 host, in its brackets: ``https://[2606:4700:4700::1111]:443.``
* a ``*`` before an ``@``: ``https://*@example.org:443.``

``urlsplit`` takes neither ``443.`` for a port nor a dot after a bracket, so
no host was read, and the text went on as a glob. Typed as a deny it was kept
as typed, with its bracket group a character class, and denied nothing: with
a rule allowing every host, the address it was typed for stayed open. Typed
as an allow it was stored once as ``https://[...]:443``, which no request
matches, and as the address when that was stored again.

Now the stop goes from the end of a URL before it is given up as one, as it
does from a name, and from before it as well. The fifth independent review
found both.

Offline: nothing here is fetched.
"""

from __future__ import annotations

import urllib.parse

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon

TOOL = "request_network_access"
ADDRESS = "2606:4700:4700::1111"
#: The stops an input method types for a full stop (R5-REV-1).
IDEOGRAPHIC = chr(0x3002)
FULLWIDTH = chr(0xFF0E)
HALFWIDTH = chr(0xFF61)


def test_what_urlsplit_makes_of_a_stop_after_the_port():
    """The premise: a port is digits, so there is no host to read."""

    with pytest.raises(ValueError):
        urllib.parse.urlsplit(f"https://[{ADDRESS}]:443.").port
    with pytest.raises(ValueError):
        urllib.parse.urlsplit("https://*@example.org:443.").port


#: ``(typed, stored)``: an IPv6 URL with a stop after it.
AN_ADDRESS = [
    (f"https://[{ADDRESS}]:443.", ADDRESS),
    (f"https://[{ADDRESS}]:443" + IDEOGRAPHIC, ADDRESS),
    (f"https://[{ADDRESS}]:443" + FULLWIDTH, ADDRESS),
    (f"https://[{ADDRESS}]:443" + HALFWIDTH, ADDRESS),
    (f"https://[{ADDRESS}]:443..", ADDRESS),
    (f"https://[{ADDRESS}].", ADDRESS),
    (f"https://[{ADDRESS}]" + IDEOGRAPHIC, ADDRESS),
    (f"https://[{ADDRESS}]:.", ADDRESS),
    (f"HTTPS://[{ADDRESS.upper()}]:443.", ADDRESS),
    ("https://[2606:4700:4700:0:0:0:0:1111]:443.", ADDRESS),
    ("http://[::1]:8080.", "::1"),
    ("https://[::ffff:1.1.1.1]:443.", "1.1.1.1"),
    ("https://[fe80::1%25eth0]:443.", "fe80::1%eth0"),
    (f"  https://[{ADDRESS}]:443.  ", ADDRESS),
    (f"https://user@[{ADDRESS}]:443.", ADDRESS),
]

#: ``(typed, stored)``: a wildcard before the ``@``.
BEFORE_THE_AT = [
    ("https://*@example.org:443.", "example.org"),
    ("https://*@example.org:443" + IDEOGRAPHIC, "example.org"),
    ("https://*@Example.ORG:8443.", "example.org"),
    ("https://u*r:p@example.org:443.", "example.org"),
    ("https://*@example.org.:443.", "example.org"),
    ("https://*@b" + chr(0xFC) + "cher.example:443.", "xn--bcher-kva.example"),
]


@pytest.mark.parametrize(
    "typed, stored",
    AN_ADDRESS + BEFORE_THE_AT,
    ids=[ascii(typed) for typed, _stored in AN_ADDRESS + BEFORE_THE_AT],
)
def test_a_url_with_a_stop_after_it_is_stored_as_its_host(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored
    # Stored once: what is stored is the text it would be stored as again.
    assert egress.rule_pattern(stored) == stored
    assert not egress.rule_matches_nothing(stored)


@pytest.mark.parametrize(
    "typed, stored",
    AN_ADDRESS + BEFORE_THE_AT,
    ids=[ascii(typed) for typed, _stored in AN_ADDRESS + BEFORE_THE_AT],
)
def test_the_same_url_without_the_stop_is_stored_the_same(typed, stored):
    """The stop adds nothing and takes nothing away."""

    bare = typed.strip().rstrip("." + IDEOGRAPHIC + FULLWIDTH + HALFWIDTH)
    assert bare != typed.strip()
    assert egress.rule_pattern(bare) == stored


#: ``(typed, stored)``: a stop before the URL as well, or only there. A stop
#: goes from before a name as it does from after it (R5-REV-1), and a URL
#: with neither a bracket nor a wildcard in it was read that way already.
A_STOP_BEFORE_IT = [
    (f".https://[{ADDRESS}]:443.", ADDRESS),
    (f".https://[{ADDRESS}]:443", ADDRESS),
    (f"..https://[{ADDRESS}]:443..", ADDRESS),
    (f".https://[{ADDRESS}].", ADDRESS),
    (f".https://[{ADDRESS}]", ADDRESS),
    (IDEOGRAPHIC + f"https://[{ADDRESS}]:443" + IDEOGRAPHIC, ADDRESS),
    (FULLWIDTH + f"https://[{ADDRESS}]:443", ADDRESS),
    (".https://*@example.org:443.", "example.org"),
    (".https://*@example.org:443", "example.org"),
]


@pytest.mark.parametrize(
    "typed, stored",
    A_STOP_BEFORE_IT,
    ids=[ascii(typed) for typed, _stored in A_STOP_BEFORE_IT],
)
def test_a_url_with_a_stop_before_it_is_stored_as_its_host(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored


#: Read as before: each of these was stored this way without the change.
AS_BEFORE = [
    (".https://example.org:443.", "example.org"),
    (".https://example.org", "example.org"),
    (f"https://[{ADDRESS}]:443", ADDRESS),
    (f"[{ADDRESS}]:443.", ADDRESS),
    (f"[{ADDRESS}].", ADDRESS),
    ("https://example.org:443.", "example.org"),
    ("https://example.org.", "example.org"),
    ("https://example.org/a/page.", "example.org"),
    ("https://example.org/a?b=[c].", "example.org"),
    # A URL whose host is a glob is no host's URL: kept as a glob.
    ("https://*.example.org:443.", "https://*.example.org:443"),
    ("https://*.example.org/", "https://*.example.org/"),
    # A stop inside the authority is not a sentence's: no URL has a port
    # written ``443.``, and the text is left to match nothing.
    (f"https://[{ADDRESS}]:443./x", f"https://[{ADDRESS}]:443./x"),
]


@pytest.mark.parametrize(
    "typed, stored", AS_BEFORE, ids=[ascii(typed) for typed, _stored in AS_BEFORE]
)
def test_what_was_read_before_is_read_the_same(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored


def test_a_text_left_as_a_glob_matches_nothing_and_says_so():
    for typed in (f"https://[{ADDRESS}]:443./x", "https://*.example.org:443."):
        assert egress.rule_matches_nothing(egress.rule_pattern(typed))


# -- the gate ------------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as a build before this one stored it: the text as typed."""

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
    "typed",
    [
        f"https://[{ADDRESS}]:443.",
        f"https://[{ADDRESS}]:443" + IDEOGRAPHIC,
        f"https://[{ADDRESS}].",
        f"https://[{ADDRESS}]" + IDEOGRAPHIC,
        f".https://[{ADDRESS}]:443.",
        f".https://[{ADDRESS}]",
    ],
    ids=ascii,
)
def test_a_deny_typed_as_an_address_url_with_a_stop_denies_the_address(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _stored(store) == {("*", "allow"), (ADDRESS, "deny")}
    assert _decides(store, ADDRESS) == "deny"
    assert _decides(store, "2606:4700:4700::1001") == "allow"


def test_an_allow_typed_that_way_opens_the_address_the_first_time(daemon):
    _config, store, _handler = daemon
    _rule(store, f"https://[{ADDRESS}]:443.", "allow")

    assert _stored(store) == {(ADDRESS, "allow")}
    assert _decides(store, ADDRESS) == "allow"
    assert _decides(store, "2606:4700:4700::1001") != "allow"


def test_a_deny_typed_with_a_star_before_the_at_denies_the_host(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "https://*@example.org:443.", "deny")

    assert _stored(store) == {("*", "allow"), ("example.org", "deny")}
    assert _decides(store, "example.org") == "deny"
    assert _decides(store, "example.com") == "allow"


@pytest.mark.parametrize(
    "kept, denied, open_",
    [
        (f"https://[{ADDRESS}]:443.", ADDRESS, "2606:4700:4700::1001"),
        (f"https://[{ADDRESS}]" + IDEOGRAPHIC, ADDRESS, "2606:4700:4700::1001"),
        ("https://*@example.org:443.", "example.org", "example.com"),
    ],
    ids=ascii,
)
def test_a_deny_saved_that_way_by_an_earlier_build_denies_now(
    daemon, kept, denied, open_
):
    """The gate reads a kept text both ways (R7-REV-3), and one now names the host."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, kept, "deny")

    assert _decides(store, denied) == "deny"
    assert _decides(store, open_) == "allow"


def test_an_allow_saved_that_way_by_an_earlier_build_opens_nothing(daemon):
    """An allow answers where both readings match, and the kept text matches no host."""

    _config, store, _handler = daemon
    _saved_before(store, f"https://[{ADDRESS}]:443.", "allow")

    assert _decides(store, ADDRESS) != "allow"
    assert egress.rule_matches_nothing(f"https://[{ADDRESS}]:443.")
