"""R3-NET-6: a network rule is kept under the host it names, however it is typed.

The card and the Host tools ask about a host as a client dials it -- lower
case, without a trailing dot or port, its ASCII (IDNA) form (R1-NET-12) --
and a saved rule for ``request_network_access`` is matched against that ask
by ``fnmatchcase``. The card's own suggestion is already in that form, but
the card's pattern box and Settings -> Permissions (``POST /permissions``)
are free text, and what was typed was stored as typed. So a rule written
``Example.ORG``, ``example.org.``, ``.example.org``, ``example.org:443``,
``https://example.org/x``, `` example.org``, ``bücher.example`` or
``[2001:4860:4860::8888]``:

* as an allow, was listed on Settings -> Network as a host in effect
  (``effect: "grant"``) and opened nothing -- every request asked again;
* as a deny, denied nothing: a host approved once stayed open to the Host
  tools and the kernel egress proxy.

Now such a pattern is stored as the host it names (a leading dot, the
``no_proxy`` way of saying "and below", is the name itself, which already
covers the names below it), and a glob is stored in lower case.

Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "example.org"
SUB = "a.example.org"


def _post_rule(handler, **body) -> str:
    """``POST /permissions`` -- what Settings -> Permissions sends."""

    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: dict(body)
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api("POST", "/permissions")
    code, reply = replies[-1]
    assert code == 200 and reply["ok"], reply
    return str(reply["rule_id"])


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("Example.ORG", HOST),
        ("example.org.", HOST),
        (".example.org", HOST),
        ("example.org:443", HOST),
        ("https://Example.org/x", HOST),
        ("  example.org ", HOST),
        ("bücher.example", "xn--bcher-kva.example"),
        ("[2001:4860:4860::8888]", "2001:4860:4860::8888"),
        ("*.Example.ORG", "*.example.org"),
        ("*", "*"),
    ],
)
def test_a_network_rule_is_stored_as_the_host_it_names(daemon, typed, stored):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern=typed, decision="allow"
    )
    assert store.get_permission_rule(rule_id)["pattern"] == stored


def test_another_tools_pattern_is_kept_as_typed(daemon):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler,
        scope="global",
        tool="read_file",
        pattern="Data/X.csv",
        decision="allow",
    )
    assert store.get_permission_rule(rule_id)["pattern"] == "Data/X.csv"


@pytest.mark.parametrize(
    "typed", ["Example.ORG", ".example.org", "https://example.org/x"]
)
def test_an_allow_typed_by_hand_opens_what_its_row_says(daemon, typed):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _post_rule(handler, scope="global", tool=TOOL, pattern=typed, decision="allow")
    (row,) = [r for r in _rows(handler) if r.get("rule_id")]
    assert (row["host"], row["effect"]) == (HOST, "grant")
    assert _reach(frame_a, HOST) == (True, True)
    assert _reach(frame_a, SUB) == (True, True)


@pytest.mark.parametrize(
    "typed", ["Example.ORG", "example.org.", "https://example.org/x"]
)
def test_a_deny_typed_by_hand_wins(daemon, typed):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)
    _post_rule(handler, scope="global", tool=TOOL, pattern=typed, decision="deny")
    assert _reach(frame_a, HOST) == (False, False)
    assert _reach(frame_a, SUB) == (False, False)


def test_one_host_typed_two_ways_is_one_rule(daemon):
    _config, store, handler = daemon
    first = _post_rule(
        handler, scope="global", tool=TOOL, pattern=HOST, decision="allow"
    )
    second = _post_rule(
        handler, scope="global", tool=TOOL, pattern="Example.ORG.", decision="deny"
    )
    assert first == second
    assert store.get_permission_rule(first)["decision"] == "deny"
    assert egress.rule_names_host(store.get_permission_rule(first)["pattern"])
