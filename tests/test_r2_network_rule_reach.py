"""R2-13: a saved rule opens a host only when it names that host.

R1-NET-13 made a saved allow rule for ``request_network_access`` the grant
itself, read live by the Host tools and by the kernel egress proxy. It read
the rule through ``resolve_permission``, which also answers ``allow`` for a
rule whose tool or pattern is a wildcard. So one broad rule -- "allow every
tool" (``*`` / ``*``), "approve every network request"
(``request_network_access`` / ``*``) or ``*.example`` -- opened every host it
matches to the session's tools *and to whatever code runs in its kernel*,
with no request made and nothing recorded. Before R1-NET-13 such a rule only
answered the request card: a host still opened one explicit, audited
``request_network_access`` call at a time.

Now only a rule written for this tool with a host as its pattern -- what the
approval card saves -- is a grant in itself. A wildcard rule keeps its old
meaning: the request passes without a card, and what it puts in effect is a
grant bound to the asking session.

Offline: ``granted.example`` resolves through a stub to a public address
dialled at the test's own loopback server.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.security import egress_proxy
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
site = _scope.site
_sessions = _scope._sessions
_covered = _scope._covered
_rows = _scope._rows

HOST = _scope.HOST

WILDCARD_RULES = [
    ("*", "*"),  # "allow every tool"
    ("request_network_access", "*"),  # "approve every network request"
    ("request_network_access", "*.example"),  # a glob, not a host
    ("request_network_access", "granted.*"),
    ("*", HOST),  # another tool family's target that happens to read as a host
]


@pytest.mark.parametrize("tool,pattern", WILDCARD_RULES)
@pytest.mark.parametrize("scope", ["global", "project", "conversation"])
def test_a_wildcard_rule_opens_no_host_by_itself(daemon, scope, tool, pattern):
    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    store.set_permission_rule(
        scope=scope,
        scope_id={"conversation": frame_a, "project": "default"}.get(scope, ""),
        tool=tool,
        pattern=pattern,
        decision="allow",
    )
    # Nothing was requested: neither the Host tools nor the session's kernel
    # reach the host, nor any other host the wildcard would match.
    assert not _covered(frame_a)
    for other in ("exfil.example", "evil.invalid"):
        assert not egress_proxy.policy_decision(other, 443, frame_id=frame_a).allowed
        assert not egress.domain_in_allowlist(other, frame_id=frame_a)


@pytest.mark.parametrize("tool,pattern", WILDCARD_RULES[:3])
def test_a_request_a_wildcard_rule_approves_is_a_session_grant(
    daemon, site, tool, pattern
):
    config, store, handler = daemon
    url, hits = site
    a, b, frame_a, frame_b = _sessions(config, store)
    store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern=pattern, decision="allow"
    )
    # The rule still answers the card: the request passes with no one asked.
    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is True, result
    assert HOST in result["granted"]

    served = a("web_fetch", [{"url": url, "format": "text"}])
    assert "error" not in served, served
    assert len(hits) == 1
    assert _covered(frame_a)
    # ...for the session that asked, and no further.
    assert not _covered(frame_b)
    assert not egress_proxy.policy_decision(HOST, 443).allowed
    # It is a runtime grant: listed once for its session, gone after a restart.
    mine = [g for g in _rows(handler) if g["host"] == HOST]
    assert len(mine) == 1 and mine[0]["scope"] == "session", mine
    assert mine[0]["root_frame_id"] == frame_a and "rule_id" not in mine[0]
    egress.reset_grants()
    assert not _covered(frame_a)


def test_a_rule_naming_the_host_is_the_grant(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, frame_b = _sessions(config, store)
    store.set_permission_rule(
        scope="conversation",
        scope_id=frame_a,
        tool="request_network_access",
        pattern=HOST,
        decision="allow",
    )
    assert _covered(frame_a)
    assert not _covered(frame_b)
    # A subdomain is covered, as a grant of the name covers it.
    assert egress_proxy.policy_decision(f"data.{HOST}", 443, frame_id=frame_a).allowed
    # The request's own answer names the host as granted: the model reads it.
    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is True and HOST in result["granted"], result
    # Nothing was added beside the rule: removing the rule closes the host.
    for rule in store.get_permission_rules(scope="conversation", scope_id=frame_a):
        store.delete_permission_rule(rule["rule_id"])
    assert not _covered(frame_a)


def test_a_deny_vetoes_a_rule_naming_the_host(daemon):
    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    store.set_permission_rule(
        scope="conversation",
        scope_id=frame_a,
        tool="request_network_access",
        pattern=HOST,
        decision="allow",
    )
    assert _covered(frame_a)
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern="*",
        decision="deny",
    )
    assert not _covered(frame_a)
    assert not egress_proxy.policy_decision(
        f"data.{HOST}", 443, frame_id=frame_a
    ).allowed


def test_a_builtin_host_is_answered_without_reading_the_session(daemon, monkeypatch):
    """The catalog answers first: a built-in host costs no store read."""

    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    builtin = next(
        iter(sorted(egress.builtin_domains() - egress.exact_builtin_domains()))
    )

    def refuse(*_args, **_kwargs):
        raise AssertionError("a built-in host read the session")

    monkeypatch.setattr(egress, "_session_of", refuse)
    assert egress.domain_in_allowlist(f"https://{builtin}/", frame_id=frame_a)
