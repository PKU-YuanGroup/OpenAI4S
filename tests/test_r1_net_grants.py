"""R1-NET-5: every network grant in effect is listed, and a process-wide one can be revoked.

An approved ``request_network_access`` widens the allowlist for the whole
daemon (``egress.grant_domain``) until it stops -- any session, the Host
tools and the kernel egress proxy alike, even when the card was answered
"once". Settings -> Network showed those hosts as a bare line and offered
no way to take one back short of a restart; the hosts approved by a saved
``request_network_access`` rule, and the proxy's per-Cell approvals, were
not on that page at all.

Pinned here through the route the page reads (``GET /network/settings``):
``grants`` lists each grant with its scope (``once`` / ``session`` /
``saved_rule`` / ``process``) and where it came from;
``DELETE /network/grants/{host}`` revokes a process-wide grant, and the very
next request to that host asks again (Host tools and proxy) -- no restart.
A host that is not granted is a 404; a team member cannot revoke.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import network_routes, team_policy
from openai4s.server.errors import GatewayError


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, hub, runner))
    egress.attach_settings_store(runner.store)
    egress.reset_grants()
    runner._r1_config = config
    try:
        yield runner, handler
    finally:
        egress.reset_grants()
        egress.attach_settings_store(None)


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def _grant_through_the_card(runner, frame_id: str, host: str) -> None:
    """An approved request_network_access, exactly as the agent gets one."""

    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(runner._r1_config)
    disp.frame_id = frame_id
    # The card was answered with a rule for this conversation.
    disp.store.set_permission_rule(
        scope="conversation",
        scope_id=frame_id,
        tool="request_network_access",
        pattern=host,
        decision="allow",
    )
    result = disp("request_network_access", [{"domain": host}])
    assert result.get("ok") is True, result


def test_the_settings_route_lists_a_process_wide_grant_with_its_origin(daemon):
    runner, handler = daemon
    _grant_through_the_card(runner, "frame-grants", "granted.example")
    code, body = _call(handler, "GET", "/network/settings")
    assert code == 200
    process = [g for g in body["grants"] if g["scope"] == "process"]
    assert [g["host"] for g in process] == ["granted.example"]
    assert process[0]["source"] == "request_network_access"
    assert process[0]["root_frame_id"] == "frame-grants"
    assert process[0]["revoke"] == {
        "method": "DELETE",
        "path": "/network/grants/granted.example",
    }


def test_saved_network_rules_are_listed_by_scope(daemon):
    runner, handler = daemon
    store = runner.store
    store.set_permission_rule(
        scope="conversation",
        scope_id="frame-a",
        tool="request_network_access",
        pattern="conv.example",
        decision="allow",
    )
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern="everywhere.example",
        decision="allow",
    )
    # A refusal rule is not a grant.
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern="never.example",
        decision="deny",
    )
    code, body = _call(handler, "GET", "/network/settings")
    listed = {
        (g["host"], g["scope"], g.get("rule_scope")): g
        for g in body["grants"]
        if g["scope"] in ("session", "saved_rule")
    }
    assert set(listed) == {
        ("conv.example", "session", "conversation"),
        ("everywhere.example", "saved_rule", "global"),
    }
    conv = listed[("conv.example", "session", "conversation")]
    assert conv["root_frame_id"] == "frame-a"
    assert conv["revoke"]["method"] == "DELETE"
    assert conv["rule_id"] in conv["revoke"]["path"]


def test_a_revoked_grant_stops_working_for_the_next_request(daemon):
    from openai4s.security import egress_proxy

    runner, handler = daemon
    _grant_through_the_card(runner, "frame-revoke", "granted.example")
    url = "https://granted.example/data.json"
    assert egress.ask_host(url) is None
    assert egress_proxy.policy_decision("granted.example", 443).allowed

    code, body = _call(handler, "DELETE", "/network/grants/granted.example")
    assert code == 200
    assert [g for g in body["grants"] if g["scope"] == "process"] == []
    # The next request asks again: the Host tools and the Cell proxy alike.
    assert egress.ask_host(url) == "granted.example"
    assert not egress_proxy.policy_decision("granted.example", 443).allowed
    assert "granted.example" not in egress.granted_domains()


def test_revoking_a_host_that_is_not_granted_is_a_404(daemon):
    _runner, handler = daemon
    with pytest.raises(GatewayError) as missing:
        _call(handler, "DELETE", "/network/grants/nothing.example")
    assert missing.value.code == 404
    assert missing.value.error_code == "grant_not_found"


def test_revoking_is_the_administrators_in_team_mode():
    assert team_policy.is_instance_config("DELETE", "/network/grants/x.example")
    assert {spec.name for spec in network_routes.ROUTES} >= {
        "network.grants.revoke",
    }


def test_an_approval_given_once_is_listed_while_its_cell_runs(daemon, monkeypatch):
    from types import SimpleNamespace

    from openai4s.security import egress_ask, egress_proxy

    _runner, handler = daemon
    proxy = egress_proxy.EgressProxy(asks=egress_ask.EgressAsks())
    monkeypatch.setattr(egress_proxy, "_SHARED", proxy)
    proxy.asks._answers[("frame-cell", "cell.example", "cell-1")] = (
        egress_ask.AskOutcome(True, "approved", remember=True, cell_only=True)
    )
    running = {"cell": "cell-1"}
    proxy._leases["token"] = SimpleNamespace(
        context=lambda: egress_ask.EgressContext(
            frame_id="frame-cell", cell_id=running["cell"], store=None
        )
    )
    _code, body = _call(handler, "GET", "/network/settings")
    once = [g for g in body["grants"] if g["scope"] == "once"]
    assert once == [
        {
            "host": "cell.example",
            "root_frame_id": "frame-cell",
            "cell_id": "cell-1",
            "scope": "once",
            "source": "approval card (a Cell's egress request)",
            "revoke": None,
        }
    ]
    running["cell"] = "cell-2"  # that Cell ended; the approval is spent
    _code, body = _call(handler, "GET", "/network/settings")
    assert [g for g in body["grants"] if g["scope"] == "once"] == []


def test_a_team_member_sees_only_grants_of_sessions_they_may_read(daemon, monkeypatch):
    runner, _handler = daemon
    store = runner.store
    _grant_through_the_card(runner, "frame-other", "granted.example")
    store.set_permission_rule(
        scope="conversation",
        scope_id="frame-mine",
        tool="request_network_access",
        pattern="mine.example",
        decision="allow",
    )
    member = type("Identity", (), {"is_admin": False})()
    monkeypatch.setattr(
        team_policy,
        "may_use_session",
        lambda _store, _identity, session: session == "frame-mine",
    )
    grants = network_routes.grants_in_effect(store, member)
    # frame-other's own conversation rule (made by the helper) is not shown,
    # and the process-wide grant is shown without the session it came from.
    assert {(g["host"], g["scope"]) for g in grants} == {
        ("granted.example", "process"),
        ("mine.example", "session"),
    }
    process = next(g for g in grants if g["scope"] == "process")
    assert "root_frame_id" not in process
