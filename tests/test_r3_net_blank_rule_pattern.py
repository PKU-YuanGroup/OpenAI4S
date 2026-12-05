"""R3-NET-7: a network rule whose pattern is only spaces is not "every host".

R3-NET-6 stores a ``request_network_access`` rule under the host its pattern
names, and read a pattern that is empty once its spaces are stripped as
``*``. ``POST /permissions`` hands a pattern of spaces on as written (only a
missing or empty one is ``*`` there), so a pattern that named nothing and
matched no request before R3-NET-6 became a rule for every network request:

* as an allow, every host a page, a download or a Cell asked for was
  approved with no one asked;
* as a deny, every request was refused, and every host already approved was
  closed (R3-NET-1 reads a deny over a grant).

Now a pattern of only spaces is kept as written. It matches nothing, as it
did before, and the empty pattern is still ``*``.

Item 14: since a rule that matches nothing tells its author nothing, such a
pattern is no longer saved at all (``400 network_rule_refused``). A row a
release before that kept as spaces is read as it was: it matches nothing.

Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from tests import test_r1_net_approval_scope as _scope
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_rule_spellings import _post_rule
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = _scope.HOST
BLANK = "   "


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_a_pattern_of_spaces_is_not_saved(daemon, decision):
    """Item 14: refused, where it was kept as written; never ``*``."""

    _config, store, handler = daemon
    refused = look._refused(
        handler, scope="global", tool=TOOL, pattern=BLANK, decision=decision
    )
    assert (refused.code, refused.error_code) == (400, "network_rule_refused")
    assert store.get_permission_rules_for_tool(TOOL) == []


def test_an_allow_of_spaces_approves_no_request(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    look._kept_as_typed(store, BLANK, "allow")
    # No one attends this daemon (unattended approval is `deny`), so a request
    # passes only when a rule answers it.
    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is not True, result
    assert _reach(frame_a, HOST) == (False, False)


def test_a_deny_of_spaces_closes_no_host(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    look._kept_as_typed(store, BLANK, "deny")
    assert _reach(frame_a, HOST) == (True, True)


def test_the_empty_pattern_is_still_every_request(daemon):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern="", decision="deny"
    )
    assert store.get_permission_rule(rule_id)["pattern"] == "*"
