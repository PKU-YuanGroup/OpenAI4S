"""R5-REV-1: a bracketed address with text after it is not a rule for every host.

R3-NET-6 stores a ``request_network_access`` rule typed as a bracketed IPv6
address under the address, read by ``urlsplit``. That refuses anything after
the bracket that is not a port, so ``[::1]。`` -- the address with an input
method's full stop after it -- named no host, and ``rule_pattern`` returned
the empty pattern. The empty pattern is the matcher's ``*``:

* as an allow, every host a page, a download or a Cell asked for was approved
  with no one asked, and Settings -> Network listed the rule as ``*``;
* as a deny, every request was refused and every host already approved was
  closed (R3-NET-1 reads a deny over a grant).

``[::1]x``, ``[::1]]`` and ``[::1]@evil.example`` did the same. Now a stop
after the bracket is not part of the address, and with other text after it
the pattern names no address. Nothing that holds no star is stored as the
empty pattern or as ``*``.

R6-REV-4: such a pattern was first kept as typed, and this file said that
"equals no host". It does not: kept as typed, the matcher reads the bracket
group as a character class, and ``[::1]evil.example`` answered
``1evil.example``. It is stored with its bracket as a literal now
(``[[]::1]evil.example``); ``tests/test_r6_rev_network_rule_reading.py``
holds the cases.

Item 14: stored that way an allow matches no host, so it is not saved at all
(``400 network_rule_refused``); one typed with a stop after the bracket is
the address and is saved as before.

Offline: nothing here dials out.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_rule_spellings import _post_rule
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "blocked.example"
OTHER = "evil.example"
#: What an input method types for a full stop: ideographic, fullwidth, halfwidth.
STOPS = ["。", "．", "｡"]
#: After the bracket: text that is neither a port nor a stop.
NO_PORT = ["x", "]", "。x", "x。", "@evil.example", "evil.example", "/8", " x"]


@pytest.mark.parametrize("stop", [*STOPS, ".", "。。", ".。", "。."])
def test_a_stop_after_the_bracket_is_not_part_of_the_address(stop):
    assert egress.rule_pattern("[::1]" + stop) == "::1"
    assert egress.rule_pattern("[2001:DB8::1]" + stop) == "2001:db8::1"
    assert egress.rule_pattern(" [::1]" + stop + " ") == "::1"
    # R8-REV-1: a mapped address is stored as the IPv4 address it is dialled as.
    assert egress.rule_pattern("[::ffff:1.2.3.4]" + stop) == "1.2.3.4"
    assert egress.rule_pattern("[64:ff9b::1.2.3.4]" + stop) == "64:ff9b::102:304"


@pytest.mark.parametrize("after", NO_PORT)
def test_other_text_after_the_bracket_is_no_address_and_no_class(after):
    typed = "[::1]" + after
    stored = egress.rule_pattern(typed)

    # R6-REV-4: the bracket is stored as the literal it was typed as.
    assert stored.startswith("[[]::1]"), stored
    assert egress.rule_matches_nothing(stored) is True
    # As the matcher reads it, it answers no host: not the address, and not
    # a name that begins with a character of the bracket group.
    for host in (OTHER, HOST, "::1", "localhost", "1x", ":x", "1" + after.strip()):
        assert not perm_match(host, stored), (typed, host)


def test_the_bracketed_forms_that_were_right_stay_as_they_were():
    assert egress.rule_pattern("[::1]") == "::1"
    assert egress.rule_pattern("[::1]:8080") == "::1"
    assert egress.rule_pattern("[2001:DB8::1]:443") == "2001:db8::1"
    assert egress.rule_pattern("[2001:4860:4860::8888]") == "2001:4860:4860::8888"
    # Brackets around what is no address are a glob's character class, as before.
    assert egress.rule_pattern("[A-Z].example.org") == "[a-z].example.org"
    assert egress.rule_pattern("[::1") == "[::1"


#: Pieces a pattern box can be handed, none of them a star.
PIECES = [
    "?",
    ".",
    "。",
    "．",
    "｡",
    "[",
    "]",
    ":",
    "/",
    "@",
    "::1",
    "[::1]",
    "a",
    "A",
    "example.org",
    "\u3000",
    "\u200b",
    "://",
    "http",
    "-",
    "1",
    "%",
    "#",
    "\\",
]


def test_nothing_without_a_star_is_stored_as_every_host():
    typed_patterns = [
        "".join(pair) for n in (1, 2) for pair in itertools.product(PIECES, repeat=n)
    ]
    typed_patterns += [
        "[::1]" + "".join(pair) for pair in itertools.product(PIECES, repeat=2)
    ]
    assert len(typed_patterns) > 1000

    wrong = []
    for typed in typed_patterns:
        if not typed.strip():
            continue  # only spaces: R3-NET-7 keeps it as typed
        stored = egress.rule_pattern(typed)
        if stored in ("", "*") or perm_match(OTHER, stored):
            wrong.append((typed, stored))

    assert wrong == []


@pytest.mark.parametrize("after", ["。", "．", "x", "]", "@evil.example"])
def test_an_allow_typed_that_way_approves_no_other_host(daemon, after):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    typed = "[::1]" + after
    if after in STOPS:
        rule_id = _post_rule(
            handler, scope="global", tool=TOOL, pattern=typed, decision="allow"
        )
        assert store.get_permission_rule(rule_id)["pattern"] not in ("", "*")
    else:
        # Item 14: stored with a literal bracket it matches no host, so it is
        # not saved.
        refused = look._refused(
            handler, scope="global", tool=TOOL, pattern=typed, decision="allow"
        )
        assert refused.error_code == "network_rule_refused"
        assert store.get_permission_rules_for_tool(TOOL) == []
    # No one attends this daemon (unattended approval is `deny`), so a request
    # passes only when a rule answers it.
    result = a("request_network_access", [{"domain": OTHER}])
    assert result.get("ok") is not True, result
    assert _reach(frame_a, OTHER) == (False, False)
    # And the page does not say every host is answered.
    assert "*" not in [grant["host"] for grant in _rows(handler)]


@pytest.mark.parametrize("after", ["。", "x"])
def test_a_deny_typed_that_way_closes_no_other_host(daemon, after):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)

    _post_rule(
        handler, scope="global", tool=TOOL, pattern="[::1]" + after, decision="deny"
    )

    assert _reach(frame_a, HOST) == (True, True)


@pytest.mark.parametrize("stop", STOPS)
def test_the_rule_typed_with_a_stop_is_the_rule_for_the_address(daemon, stop):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern="[::1]" + stop, decision="allow"
    )

    assert store.get_permission_rule(rule_id)["pattern"] == "::1"
    (row,) = [grant for grant in _rows(handler) if grant.get("rule_id") == rule_id]
    assert (row["host"], row["effect"]) == ("::1", "grant")
