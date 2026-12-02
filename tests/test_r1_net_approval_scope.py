"""R1-NET-13: a network approval reaches only as far as the person chose.

An approved ``request_network_access`` used to add a process-wide grant
(``egress.grant_domain``) whatever the card's scope, so after session A
approved a host "for this session" -- or "once" -- every other session of the
daemon reached that host until it restarted: session B's Host ``web_fetch``
was served without a card and the kernel egress proxy let B's Cell through.
A card answered for the session also left a saved rule, so revoking either
row Settings -> Network showed left the other in effect.

Now what an approval puts in effect follows its scope:

* "once" (or an approval with no rule behind it) is a grant bound to the
  asking session's root frame, consulted with the asking session's id: never
  another session, never a caller that names none;
* "this session" / project / "always" is the saved rule itself, read live by
  the Host tools and the kernel proxy, so it goes when the rule goes and a
  restart keeps it;
* one row per approval in ``GET /network/settings``, one revoke.

Offline: ``granted.example`` resolves through a stub to a public address
dialled at the test's own loopback server.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.security import egress_proxy
from tests import test_r1_net_grant_lifecycle as _lifecycle

# The daemon (Store + gateway handler, egress mode `ask`, unattended `deny`)
# and the stub site are the R1-NET-12 test's own fixtures.
daemon = _lifecycle.daemon
site = _lifecycle.site
_call = _lifecycle._call
_rows = _lifecycle._rows

HOST = "granted.example"


def _sessions(config, store):
    from openai4s.host_dispatch import build_dispatcher

    a = store.new_frame(kind="turn")
    b = store.new_frame(kind="turn")
    return (
        build_dispatcher(config, frame_id=a),
        build_dispatcher(config, frame_id=b),
        a,
        b,
    )


def _approve(store, disp, frame, scope):
    """The card for ``request_network_access(HOST)`` answered with ``scope``."""

    if scope != "once":
        store.set_permission_rule(
            scope=scope,
            scope_id={"conversation": frame, "project": "default"}.get(scope, ""),
            tool="request_network_access",
            pattern=HOST,
            decision="allow",
        )
        result = disp("request_network_access", [{"domain": HOST}])
    else:
        # "Only this call": the gate is passed once, nothing is saved.
        import os

        os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "allow"
        try:
            result = disp("request_network_access", [{"domain": HOST}])
        finally:
            os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "deny"
    assert result.get("ok") is True, result


def _fetch(disp, url):
    return disp("web_fetch", [{"url": url, "format": "text"}])


@pytest.mark.parametrize("scope", ["once", "conversation"])
def test_another_session_is_not_covered_by_a_session_approval(daemon, site, scope):
    config, store, _handler = daemon
    url, hits = site
    a, b, frame_a, frame_b = _sessions(config, store)
    _approve(store, a, frame_a, scope)

    served = _fetch(a, url)
    assert "error" not in served, served
    assert len(hits) == 1
    assert egress_proxy.policy_decision(HOST, 443, frame_id=frame_a).allowed

    # Session B: asked (refused, no one attends), never served; the proxy
    # refuses B's Cell; a caller that names no session is not covered.
    refused = _fetch(b, url)
    assert "error" in refused and HOST in refused["error"], refused
    assert len(hits) == 1
    assert not egress_proxy.policy_decision(HOST, 443, frame_id=frame_b).allowed
    assert not egress_proxy.policy_decision(HOST, 443).allowed
    assert egress.ask_host(f"https://{HOST}/") == HOST

    # A delegated child of session A is session A.
    child = store.new_frame(parent_id=frame_a, kind="delegate")
    assert egress_proxy.policy_decision(HOST, 443, frame_id=child).allowed


def _covered(frame) -> bool:
    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame):
        host_side = egress.ask_host(f"https://{HOST}/") is None
    proxy_side = egress_proxy.policy_decision(HOST, 443, frame_id=frame).allowed
    assert host_side == proxy_side, (host_side, proxy_side)
    return host_side


@pytest.mark.parametrize("scope", ["once", "conversation"])
def test_one_revoke_removes_everything_one_approval_put_in_effect(daemon, scope):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve(store, a, frame_a, scope)
    assert _covered(frame_a)
    rows = [g for g in _rows(handler) if g["host"] == HOST]
    assert len(rows) == 1, rows  # one approval, one row
    assert rows[0]["scope"] == "session" and rows[0]["root_frame_id"] == frame_a
    code, _ = _call(handler, rows[0]["revoke"]["method"], rows[0]["revoke"]["path"])
    assert code == 200
    assert [g for g in _rows(handler) if g["host"] == HOST] == []
    assert not _covered(frame_a)


def test_a_restart_forgets_a_grant_and_keeps_a_saved_rule(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, frame_b = _sessions(config, store)
    _approve(store, a, frame_a, "once")
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern="always.example",
        decision="allow",
    )
    assert _covered(frame_a)
    egress.reset_grants()  # what a restart leaves of the runtime grants
    assert not _covered(frame_a)
    # "Always" keeps its meaning: every session, with no call to make first.
    for frame in (frame_a, frame_b):
        proxy = egress_proxy.policy_decision("always.example", 443, frame_id=frame)
        assert proxy.allowed
    # ...but a caller that names no session is still answered by nothing.
    assert not egress_proxy.policy_decision("always.example", 443).allowed


def test_a_project_rule_covers_the_projects_sessions_only(daemon):
    config, store, _handler = daemon
    _a, _b, frame_a, frame_b = _sessions(config, store)  # project "default"
    elsewhere = store.new_frame(kind="turn", project_id="proj-other")
    store.set_permission_rule(
        scope="project",
        scope_id="default",
        tool="request_network_access",
        pattern=HOST,
        decision="allow",
    )
    assert _covered(frame_a) and _covered(frame_b)
    assert not _covered(elsewhere)
    # A subdomain is covered as a grant of the name would cover it.
    sub = egress_proxy.policy_decision(f"data.{HOST}", 443, frame_id=frame_a)
    assert sub.allowed
