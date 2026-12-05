"""R4-GATE-2: a catalog host is never listed as closed by a deny rule.

R3-NET-8 marks a Settings -> Network grant row ``closed_by_deny: true``
("A deny rule closes this host; it cannot be reached now") when a saved deny
rule matches its host. But a host in a switched-on allowlist category is
answered by the catalog before any rule is read (R2-13; R3-NET-1 kept it
so: "a deny for a catalog host is not read here"). A grant or allow rule
for such a host with a deny beside it was marked closed while the session's
Host tools and its kernel's egress proxy both still reached it -- the page
told a person their deny had blocked a host it had not.

The flag is checked against the two sides the session really uses: the Host
tools (``egress.ask_host`` under the session's frame) and the kernel egress
proxy (``egress_proxy.policy_decision``). Offline: nothing here dials out.
"""

from __future__ import annotations

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once, _deny
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
#: In the built-in `ncbi` category, by suffix (`ncbi.nlm.nih.gov`).
CATALOG_HOST = "eutils.ncbi.nlm.nih.gov"


def _row(handler, host: str = CATALOG_HOST) -> dict:
    (row,) = [g for g in _rows(handler) if g["host"] == host]
    return row


def test_a_catalog_host_approved_once_and_denied_is_not_listed_as_closed(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, CATALOG_HOST)
    _deny(store, CATALOG_HOST)

    # The catalog answers before the deny is read, on both sides ...
    assert _reach(frame_a, CATALOG_HOST) == (True, True)
    # ... so the row does not say the host cannot be reached.
    assert "closed_by_deny" not in _row(handler)


def test_a_catalog_host_named_by_a_rule_and_denied_is_not_listed_as_closed(daemon):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    store.set_permission_rule(
        scope="project",
        scope_id="default",
        tool=TOOL,
        pattern=CATALOG_HOST,
        decision="allow",
    )
    _deny(store, CATALOG_HOST)

    assert _reach(frame_a, CATALOG_HOST) == (True, True)
    assert "closed_by_deny" not in _row(handler)


def test_with_its_category_switched_off_the_deny_closes_it_and_says_so(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    egress.set_category_enabled(store, "ncbi", False)
    _approve_once(a, CATALOG_HOST)
    assert _reach(frame_a, CATALOG_HOST) == (True, True)
    assert "closed_by_deny" not in _row(handler)

    _deny(store, CATALOG_HOST)

    assert _reach(frame_a, CATALOG_HOST) == (False, False)
    assert _row(handler)["closed_by_deny"] is True
