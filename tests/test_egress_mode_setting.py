"""G-88: the egress mode is a setting the Network page switches while running.

It used to be read from ``OPENAI4S_EGRESS`` only, so the page could hand over
nothing but a restart command. ``OPENAI4S_EGRESS``, when set, still wins, and
the route refuses to save a mode the variable would override.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import network_routes, team_policy
from openai4s.server.errors import GatewayError
from openai4s.store import get_store


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    st = get_store(Config(data_dir=tmp_path).db_path)
    egress.attach_settings_store(st)
    yield st
    egress.attach_settings_store(None)


def test_precedence_is_env_then_setting_then_default(store, monkeypatch):
    assert egress.egress_mode() == egress.DEFAULT_EGRESS_MODE
    assert egress.egress_mode_source() == "default"

    egress.set_stored_egress_mode(store, "allowlist")
    assert egress.egress_mode() == "allowlist"
    assert egress.egress_mode_source() == "setting"

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    assert egress.egress_mode() == "off"
    assert egress.egress_mode_source() == "env"

    # A blank variable is unset, not "off".
    monkeypatch.setenv("OPENAI4S_EGRESS", "  ")
    assert egress.egress_mode() == "allowlist"
    # An unknown spelling in the variable keeps its fail-open meaning.
    monkeypatch.setenv("OPENAI4S_EGRESS", "maybe")
    assert egress.egress_mode() == "off"


def test_the_switch_applies_to_the_next_request(store):
    assert egress.domain_allowed("https://evil.example/x") is True
    egress.set_stored_egress_mode(store, "allowlist")
    assert egress.domain_allowed("https://evil.example/x") is False
    with pytest.raises(egress.EgressBlocked):
        egress.check_url("https://evil.example/x")
    assert egress.domain_allowed("https://eutils.ncbi.nlm.nih.gov/x") is True
    egress.set_stored_egress_mode(store, "off")
    assert egress.domain_allowed("https://evil.example/x") is True


def test_an_unknown_stored_value_or_a_closed_store_means_the_default(store):
    store.set_setting(egress.EGRESS_MODE_SETTING, "sideways")
    assert egress.egress_mode() == egress.DEFAULT_EGRESS_MODE
    egress.set_stored_egress_mode(store, "allowlist")
    store.close()
    assert egress.egress_mode() == egress.DEFAULT_EGRESS_MODE
    with pytest.raises(ValueError):
        egress.set_stored_egress_mode(store, "sideways")


def _setup(tmp_path):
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
    return runner, handler


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def test_the_route_reads_and_switches_the_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    runner, handler = _setup(tmp_path)
    code, body = _call(handler, "GET", "/network/settings")
    assert code == 200
    assert body["egress"]["mode"] == egress.DEFAULT_EGRESS_MODE
    assert body["egress"]["source"] == "default"
    assert body["egress"]["modes"] == list(egress.EGRESS_MODES)

    code, body = _call(
        handler, "PUT", "/network/settings", body={"egress_mode": "allowlist"}
    )
    assert code == 200
    assert body["egress"] == {
        **body["egress"],
        "mode": "allowlist",
        "source": "setting",
        "stored": "allowlist",
    }
    # Applied without a restart: the daemon's own check now refuses.
    assert egress.domain_allowed("https://evil.example/") is False
    assert runner.store.get_setting(egress.EGRESS_MODE_SETTING) == "allowlist"


def test_the_route_refuses_a_mode_the_environment_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    runner, handler = _setup(tmp_path)
    code, body = _call(handler, "GET", "/network/settings")
    assert body["egress"]["source"] == "env"
    assert body["egress"]["env_value"] == "allowlist"
    with pytest.raises(GatewayError) as refused:
        _call(handler, "PUT", "/network/settings", body={"egress_mode": "off"})
    assert refused.value.code == 409
    assert refused.value.error_code == "egress_mode_env_locked"
    assert runner.store.get_setting(egress.EGRESS_MODE_SETTING) is None
    assert egress.egress_mode() == "allowlist"


@pytest.mark.parametrize("value", ["sideways", "", None, 1, ["off"]])
def test_the_route_refuses_an_unknown_mode(tmp_path, monkeypatch, value):
    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    runner, handler = _setup(tmp_path)
    with pytest.raises(GatewayError) as refused:
        _call(handler, "PUT", "/network/settings", body={"egress_mode": value})
    assert refused.value.code == 400
    assert refused.value.error_code == "invalid_egress_mode"
    assert runner.store.get_setting(egress.EGRESS_MODE_SETTING) is None


def test_a_team_member_cannot_switch_it():
    assert team_policy.is_instance_config("PUT", "/network/settings")
    assert not team_policy.is_instance_config("GET", "/network/settings")


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    assert "/network/settings" in http_routes()
    assert {spec.name for spec in network_routes.ROUTES} == {
        "network.settings.get",
        "network.settings.put",
        # R1-NET-5: revoke a process-wide grant.
        "network.grants.revoke",
        # R3-NET-3: revoke one session's grant, for that session alone.
        "network.session_grants.revoke",
    }
