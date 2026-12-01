"""What Settings -> Connectors offers a user (lane VM: G-118, G-115, G-116, G-117)."""

from __future__ import annotations

import io
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import connector_catalog
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import get_store


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call


# ---- G-118: the demo MCP server is a developer's ---------------------------


def test_the_directory_offers_the_demo_server_only_under_the_developer_flag(
    tmp_path, monkeypatch
):
    monkeypatch.delenv(connector_catalog.DEMO_CONNECTOR_ENV, raising=False)
    _runner, call = _api(tmp_path)
    ids = [
        item["id"] for item in call("GET", "/connectors/directory")["body"]["directory"]
    ]
    assert "example" not in ids
    assert "protein-design" in ids  # the rest of the directory is unchanged

    monkeypatch.setenv(connector_catalog.DEMO_CONNECTOR_ENV, "1")
    ids = [
        item["id"] for item in call("GET", "/connectors/directory")["body"]["directory"]
    ]
    assert ids[0] == "example"


def _boot(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_mod, "_seed_demo_session", lambda *a, **k: None)
    httpd = gateway_mod.build_app_server(Config(data_dir=tmp_path, port=0))
    httpd.server_close()
    httpd.runner.close()
    return get_store(Config(data_dir=tmp_path).db_path)


def test_a_fresh_boot_seeds_no_demo_connector(tmp_path, monkeypatch):
    monkeypatch.delenv(connector_catalog.DEMO_CONNECTOR_ENV, raising=False)
    store = _boot(tmp_path, monkeypatch)
    assert store.get_connector("example") is None


def test_a_developer_boot_still_seeds_the_demo_connector(tmp_path, monkeypatch):
    monkeypatch.setenv(connector_catalog.DEMO_CONNECTOR_ENV, "1")
    store = _boot(tmp_path, monkeypatch)
    assert store.get_connector("example")["name"] == "Example"


def test_an_earlier_untouched_seed_is_retired_but_a_users_edit_stays(
    tmp_path, monkeypatch
):
    cfg = Config(data_dir=tmp_path)
    gateway_mod._seed_example_connector(cfg)  # what an older boot left behind
    store = get_store(cfg.db_path)
    assert store.get_connector("example") is not None

    monkeypatch.delenv(connector_catalog.DEMO_CONNECTOR_ENV, raising=False)
    _boot(tmp_path, monkeypatch)
    assert get_store(cfg.db_path).get_connector("example") is None

    # A row the user changed is theirs, flag or not.
    gateway_mod._seed_example_connector(cfg)
    get_store(cfg.db_path).patch_connector("example", name="My calculator")
    _boot(tmp_path, monkeypatch)
    assert get_store(cfg.db_path).get_connector("example")["name"] == "My calculator"


@pytest.mark.parametrize("value", ["", "0", "false", "off"])
def test_the_flag_is_off_unless_said(value):
    assert not connector_catalog.demo_connector_enabled(
        {connector_catalog.DEMO_CONNECTOR_ENV: value}
    )
