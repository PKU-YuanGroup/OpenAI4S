"""R3-NET-1: a saved deny rule wins over a host a session was granted.

R2-13 reads a saved allow rule for ``request_network_access`` the way the
card's own gate reads it, so a deny vetoes it (``test_a_deny_vetoes_a_rule_
naming_the_host``). A grant -- what an approval given "once", unattended or
by the Guardian puts in effect, bound to the asking session, or an
operator's grant with no session -- was read with no rule at all. So:

* a person who approved a host once and then wrote a deny rule for it (in
  any scope) still had it open to the session's Host tools and to the
  kernel egress proxy, until the daemon stopped;
* a deny written as a glob (``*.granted.example``) did not stop a card for
  ``granted.example`` (the glob does not match that name), and the grant
  that card left then opened ``data.granted.example``, which the deny names.

Now a grant answers a host only when no deny rule for the asking session
matches the host or a name between it and the granted one.

Offline: nothing here dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s import egress
from openai4s.security import egress_proxy
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
_sessions = _scope._sessions

HOST = _scope.HOST
SUB = "data." + HOST


def _reach(frame: str | None, host: str) -> bool:
    """Whether the Host tools and the kernel egress proxy reach ``host``."""

    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame):
        host_side = egress.ask_host(f"https://{host}/") is None
    proxy_side = egress_proxy.policy_decision(host, 443, frame_id=frame).allowed
    assert host_side == proxy_side, (host, host_side, proxy_side)
    return host_side


def _approve_once(disp, domain: str = HOST) -> None:
    os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "allow"
    try:
        result = disp("request_network_access", [{"domain": domain}])
    finally:
        os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "deny"
    assert result.get("ok") is True, result


def _deny(store, pattern, scope="global", scope_id=""):
    return store.set_permission_rule(
        scope=scope,
        scope_id=scope_id,
        tool="request_network_access",
        pattern=pattern,
        decision="deny",
    )


@pytest.mark.parametrize("scope", ["global", "project", "conversation"])
def test_a_deny_written_after_a_grant_closes_the_host(daemon, scope):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a)
    assert _reach(frame_a, HOST) and _reach(frame_a, SUB)

    rule = _deny(
        store,
        HOST,
        scope=scope,
        scope_id={"conversation": frame_a, "project": "default"}.get(scope, ""),
    )
    # The host and every name below it, for the Host tools and the proxy.
    assert not _reach(frame_a, HOST)
    assert not _reach(frame_a, SUB)

    # A veto, not a revoke: the grant answers again once the deny is gone.
    store.delete_permission_rule(rule)
    assert _reach(frame_a, HOST) and _reach(frame_a, SUB)


def test_a_glob_deny_still_wins_over_a_grant_given_after_it(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _deny(store, "*." + HOST)
    # The glob does not name HOST itself, so its card is answered ...
    _approve_once(a)
    assert _reach(frame_a, HOST)
    # ... and the grant it leaves does not reach what the deny names.
    assert not _reach(frame_a, SUB)
    assert not _reach(frame_a, "a.b." + HOST)


def test_another_sessions_deny_leaves_this_sessions_grant(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, frame_b = _sessions(config, store)
    _approve_once(a)
    _deny(store, HOST, scope="conversation", scope_id=frame_b)
    assert _reach(frame_a, HOST) and _reach(frame_a, SUB)


def test_a_deny_wins_over_an_operator_grant(daemon):
    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    egress.grant_domain(HOST)  # no session: an operator's grant
    egress.grant_domain("192.0.2.7")
    assert _reach(frame_a, HOST) and _reach(None, HOST)
    assert egress_proxy.policy_decision("192.0.2.7", 443, frame_id=frame_a).allowed

    _deny(store, HOST)
    _deny(store, "192.0.2.7")
    assert not _reach(frame_a, HOST) and not _reach(None, HOST)
    assert not _reach(frame_a, SUB)
    assert not egress_proxy.policy_decision("192.0.2.7", 443, frame_id=frame_a).allowed
    assert not egress.address_granted("192.0.2.7", frame_id=frame_a)


def test_a_deny_for_another_name_leaves_the_grant(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a)
    _deny(store, "other." + HOST)
    _deny(store, "elsewhere.example")
    assert _reach(frame_a, HOST) and _reach(frame_a, SUB)
    assert not _reach(frame_a, "other." + HOST)
