"""The Lab panel's routes through the real gateway, with OpenMHS turned off.

`OPENAI4S_OPENMHS=off` makes the lab unavailable at request time whether or
not a checkout is importable, so these responses are the same on a developer
machine with the `third_party/OpenMHS` submodule and in CI without it. No
service is replaced: the shapes recorded here are the real ones.
"""

from __future__ import annotations

import io
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        return None


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_OPENMHS", "off")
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
        handler._correlation_id = "req-lab"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8")) if payload else None
            )
        )
        handler._send_static_bytes = (
            lambda code, payload, ctype, extra, security: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        handler.headers = {
            "Content-Length": str(len(raw)),
            "Content-Type": "application/json",
            "X-Request-Id": "req-lab",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw)
        handler._route(method)
        return sent

    yield call
    runner.close()


def test_status_reports_how_to_set_up_openmhs(api):
    sent = api("GET", "/mhs-lab/status")
    assert sent["code"] == 200
    body = sent["body"]
    assert body["available"] is False
    assert body["setup"] == "POST /api/v1/mhs-lab/setup"
    assert body["openmhs"]["checkout"] is None
    assert body["openmhs"]["pinned_ref"]


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/mhs-lab/activity", None),
        ("GET", "/mhs-lab/results", None),
        ("GET", "/mhs-lab/verify", None),
        ("GET", "/mhs-lab/card", None),
        ("GET", "/mhs-lab/market?q=pump", None),
        ("POST", "/mhs-lab/devices", {"package": "labs/tiagocoutinho__julabo"}),
        ("DELETE", "/mhs-lab/devices/julabo", None),
        ("POST", "/mhs-lab/start", {}),
        ("POST", "/mhs-lab/stop", {}),
        ("POST", "/mhs-lab/estop", {"endpoint": "all"}),
        ("POST", "/mhs-lab/reset", {"endpoint": "assay"}),
    ],
)
def test_every_other_route_says_the_lab_is_unavailable(api, method, path, body):
    sent = api(method, path, body)
    assert sent["code"] == 404
    assert sent["body"]["code"] == "mhs_lab_unavailable"


def test_setup_needs_discovery_on_and_an_explicit_confirmation(api, monkeypatch):
    sent = api("POST", "/mhs-lab/setup", {"confirm": True})
    assert sent["code"] == 409
    assert sent["body"]["code"] == "mhs_lab_disabled"
    monkeypatch.setenv("OPENAI4S_OPENMHS", "/nonexistent/openmhs")
    sent = api("POST", "/mhs-lab/setup", {})
    assert sent["code"] == 400
    assert sent["body"]["code"] == "confirm_required"


@pytest.mark.parametrize(
    "path,body",
    [
        ("/mhs-lab/start", {}),
        ("/mhs-lab/devices", {"package": "julabo"}),
    ],
)
def test_a_superseded_start_returns_conflict(api, monkeypatch, path, body):
    from openai4s.mhs_lab import supervisor
    from openai4s.server import mhs_lab_routes

    monkeypatch.setattr(mhs_lab_routes, "_lab", lambda: object())

    def superseded(*args, **kwargs):
        raise supervisor.LabStartSuperseded(
            "Lab start was superseded by a later stop or restart"
        )

    monkeypatch.setattr(supervisor, "start", superseded)
    monkeypatch.setattr(supervisor, "add_device", superseded)
    sent = api("POST", path, body)
    assert sent["code"] == 409
    assert sent["body"]["code"] == "lab_start_superseded"


@pytest.mark.parametrize(
    ("backend", "via", "prepare", "code", "status"),
    [
        ("hardware", "mcp", "none", "invalid_backend", 400),
        (1, "mcp", "none", "invalid_backend", 400),
        (None, "mcp", "none", "invalid_backend", 400),
        ("sim", "mcp", "no-sim", "sim_record_missing", 409),
        ("sim", "mhs", "surface", "sim_surface_unavailable", 409),
        ("sim", "mcp", "no-command", "sim_command_missing", 409),
        ("sim", "mcp", "no-runtime", "sim_runtime_missing", 409),
        ("sim", "mcp", "not-built", "sim_env_not_built", 409),
    ],
)
def test_post_device_refuses_a_sim_backend_with_a_stable_code(
    api, monkeypatch, tmp_path, backend, via, prepare, code, status
):
    from openai4s.mhs_lab import supervisor
    from openai4s.server import mhs_lab_routes
    from tests.test_mhs_lab_lifecycle import _arm_sim

    monkeypatch.setattr(mhs_lab_routes, "_lab", lambda: object())
    if prepare == "no-sim":
        _arm_sim(monkeypatch, tmp_path, sim=False, runtime=False)
    elif prepare == "surface":
        _arm_sim(monkeypatch, tmp_path, help_ok=False, runtime=False)
    elif prepare == "no-command":
        _arm_sim(monkeypatch, tmp_path, help_ok=False, runtime=False)
    elif prepare == "no-runtime":
        monkeypatch.delenv("MHS_SIM_RUNTIME", raising=False)
        _arm_sim(
            monkeypatch,
            tmp_path,
            runtime=False,
            which=lambda name: None,
        )
    elif prepare == "not-built":
        _arm_sim(monkeypatch, tmp_path, listing=[])
    sent = api(
        "POST",
        "/mhs-lab/devices",
        {"package": "pump", "via": via, "backend": backend},
    )
    assert sent["code"] == status
    assert sent["body"]["code"] == code
    assert sent["body"]["status"] == status
    assert sent["body"]["request_id"] == "req-lab"
    assert sent["body"]["error"]
    assert supervisor.installed_devices() == []


@pytest.mark.stubbed_backend
def test_post_device_stores_fake_by_default_and_sim_when_asked(
    api, monkeypatch, tmp_path
):
    from openai4s.mhs_lab import supervisor
    from openai4s.server import mhs_lab_routes
    from tests.test_mhs_lab_lifecycle import _arm_sim

    monkeypatch.setattr(mhs_lab_routes, "_lab", lambda: object())
    monkeypatch.setattr(
        supervisor,
        "_start_endpoints",
        lambda generation: ({}, {"endpoints": []}, None),
    )
    _arm_sim(monkeypatch, tmp_path, sim=False, runtime=False)
    sent = api("POST", "/mhs-lab/devices", {"package": "pump"})
    assert sent["code"] == 200
    assert sent["body"]["device"]["backend"] == "fake"
    assert "sim_env" not in sent["body"]["device"]
    _arm_sim(monkeypatch, tmp_path)
    sent = api("POST", "/mhs-lab/devices", {"package": "pump", "backend": "sim"})
    assert sent["code"] == 200
    assert sent["body"]["added"] is True
    assert sent["body"]["device"]["backend"] == "sim"
    assert sent["body"]["device"]["sim_runtime"]
