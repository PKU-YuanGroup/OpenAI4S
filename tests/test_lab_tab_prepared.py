"""G-132: the Lab tab waits for a prepared lab, not for an importable OpenMHS.

A source checkout carries OpenMHS as a submodule, so ``available`` was true on
every developer install and the Workbench showed the Lab tab to everyone. The
status route now also says whether the operator prepared the lab (started it
or added a device at least once), and the tab follows that.
"""

from __future__ import annotations

import io
import json
import types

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
    monkeypatch.setenv("OPENAI4S_MHS_LAB_DIR", str(tmp_path / "lab"))
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-lab-tab"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8")) if payload else None
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            "X-Request-Id": "req-lab-tab",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(b"")
        handler._route(method)
        return sent

    yield call
    runner.close()


def test_an_unavailable_lab_is_not_prepared(api, monkeypatch):
    monkeypatch.setenv("OPENAI4S_OPENMHS", "off")
    body = api("GET", "/mhs-lab/status")["body"]
    assert body["available"] is False
    assert body["prepared"] is False


@pytest.mark.stubbed_backend
def test_an_importable_lab_is_not_prepared_until_started_or_given_a_device(
    api, monkeypatch, tmp_path
):
    from openai4s.server import mhs_lab_routes

    # OpenMHS importable (as in a source checkout with the submodule): the
    # activity module is replaced, the `prepared` read is the real one.
    fake = types.SimpleNamespace(status=lambda: {"endpoints": [], "lims": []})
    monkeypatch.setattr(mhs_lab_routes, "_lab", lambda: fake)
    monkeypatch.setattr(mhs_lab_routes, "_revive_if_wanted", lambda: None)

    body = api("GET", "/mhs-lab/status")["body"]
    assert body["available"] is True
    assert body["prepared"] is False

    # A start writes lab.json, and it survives a stop.
    (tmp_path / "lab" / "lab.json").write_text("{}", encoding="utf-8")
    assert api("GET", "/mhs-lab/status")["body"]["prepared"] is True

    (tmp_path / "lab" / "lab.json").unlink()
    (tmp_path / "lab" / "devices.json").write_text(
        json.dumps({"devices": [{"id": "julabo", "package": "labs/julabo"}]}),
        encoding="utf-8",
    )
    assert api("GET", "/mhs-lab/status")["body"]["prepared"] is True
