"""G-5: `status` and `/health` say how the daemon is doing, not just "ok".

`/health` answered `{"status": "ok", "model": ...}`; `status --json` had no
uptime, no sandbox state, no memory and no count of running sessions. Now
`/health` carries those safe operational facts (no path, no id: the route is
unauthenticated), and `status` prints them in `--json` and in its text block.
"""

from __future__ import annotations

import importlib
import json
import threading
import urllib.request
from types import SimpleNamespace

import pytest

from openai4s import __version__
from openai4s.config import Config
from openai4s.server import health


def _cli():
    return importlib.import_module("openai4s.cli.main")


class _Runner:
    def running_frames(self):
        return {"f-1", "f-2"}


def test_health_payload_carries_the_safe_facts(tmp_path):
    cfg = Config(data_dir=tmp_path)
    health.mark_started()
    payload = health.health_payload(cfg, _Runner())

    assert payload["status"] == "ok" and payload["model"] == cfg.llm.model
    assert payload["version"] == __version__
    assert isinstance(payload["uptime_s"], int) and payload["uptime_s"] >= 0
    assert payload["rss_mb"] is None or payload["rss_mb"] > 0
    assert payload["active_sessions"] == 2
    assert set(payload["sandbox"]) == {"mode", "active", "backend"}
    # unauthenticated: no path, no id
    text = json.dumps(payload)
    assert str(tmp_path) not in text and "f-1" not in text


@pytest.mark.parametrize(
    ("resolved", "active"),
    [
        ({"mode": "off", "backend": "none", "self_test": "not_run"}, False),
        ({"mode": "auto", "backend": "none", "self_test": "not_run"}, False),
        ({"mode": "auto", "backend": "seatbelt", "self_test": "not_run"}, True),
        ({"mode": "enforce", "backend": "bwrap", "self_test": "failed"}, False),
    ],
)
def test_sandbox_active_means_a_working_boundary(monkeypatch, resolved, active):
    monkeypatch.setattr("openai4s.diagnostics._resolved_sandbox", lambda: resolved)
    state = health.sandbox_state()
    assert state["mode"] == resolved["mode"] and state["active"] is active


def test_uptime_counts_from_the_start():
    health.mark_started(1000.0)
    assert health.uptime_s(now=1065.0) == 65
    assert health.format_uptime(65) == "1m 5s"
    assert health.format_uptime(3 * 3600 + 120) == "3h 2m"
    assert health.format_uptime(None) == "-"


def test_the_health_route_serves_it(tmp_path, monkeypatch):
    import socket

    from openai4s.server import gateway

    monkeypatch.setattr(gateway, "_seed_demo_session", lambda *a, **k: None)
    # A real port: the Host allowlist compares the request's port to config's.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    httpd = gateway.build_app_server(Config(data_dir=tmp_path, port=free))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=10) as response:
            body = json.loads(response.read().decode("utf-8"))
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert body["status"] == "ok"
    assert {"version", "uptime_s", "rss_mb", "active_sessions", "sandbox"} <= set(body)
    assert body["active_sessions"] == 0
    assert str(tmp_path) not in json.dumps(body)


def _status(monkeypatch, tmp_path, body: dict, *, as_json: bool):
    cli = _cli()
    cfg = Config(data_dir=tmp_path, host="127.0.0.1", port=8760)

    class _Health:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        @staticmethod
        def read():
            return json.dumps(body).encode()

    monkeypatch.setattr(cli, "get_config", lambda **_: cfg)
    monkeypatch.setattr(cli, "_read_pid", lambda _cfg: 4321)
    monkeypatch.setattr(cli, "_daemon_alive", lambda _cfg, _pid: True)
    monkeypatch.setattr(
        cli, "_recorded_endpoint", lambda _cfg, _pid: ("127.0.0.1", 8811)
    )
    monkeypatch.setattr(
        cli,
        "_recorded_state",
        lambda _cfg: {"pid": 4321, "version": "9.9", "started_at": 1},
    )
    monkeypatch.setattr(cli, "_open_daemon", lambda *_a, **_k: _Health())
    return cli.cmd_status(SimpleNamespace(json=as_json))


_BODY = {
    "status": "ok",
    "model": "demo",
    "version": "9.9",
    "uptime_s": 8040,
    "rss_mb": 312.5,
    "active_sessions": 1,
    "sandbox": {"mode": "auto", "active": True, "backend": "seatbelt"},
}


def test_status_json_has_the_runtime_fields(tmp_path, monkeypatch, capsys):
    assert _status(monkeypatch, tmp_path, _BODY, as_json=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == "9.9"
    assert payload["uptime_s"] == 8040
    assert payload["sandbox"] == {"mode": "auto", "active": True, "backend": "seatbelt"}
    assert payload["rss_mb"] == 312.5
    assert payload["active_sessions"] == 1
    assert payload["data_dir"] == str(tmp_path) and payload["port"] == 8811


def test_plain_status_shows_the_same_in_a_short_block(tmp_path, monkeypatch, capsys):
    assert _status(monkeypatch, tmp_path, _BODY, as_json=False) == 0
    out = capsys.readouterr().out
    assert "  version  : 9.9" in out
    assert "  uptime   : 2h 14m" in out
    assert "  sandbox  : auto (active)" in out
    assert "  memory   : 312.5 MB" in out
    assert "  sessions : 1 running a turn" in out
    assert f"  data_dir : {tmp_path}" in out
    assert "8811" in out.splitlines()[0]


def test_an_older_daemon_still_gets_an_uptime_from_its_statefile(
    tmp_path, monkeypatch, capsys
):
    old = {"status": "ok", "model": "demo"}
    assert _status(monkeypatch, tmp_path, old, as_json=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload["uptime_s"], int) and payload["uptime_s"] > 0
    assert payload["sandbox"] is None and payload["active_sessions"] is None
