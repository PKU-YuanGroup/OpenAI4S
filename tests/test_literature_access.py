"""G-95: literature access -- a library proxy prefix and publisher TDM keys.

There was nowhere to keep an institutional proxy prefix or a publisher
text-mining key. Settings -> Credentials now holds both: the keys through the
SecretBroker, sent by the daemon only to the publisher's own TDM API host;
the prefix as a plain setting the agent uses to give the user library links.
The agent is told what exists, never a key.

Not verifiable offline: whether a key or an institution actually grants full
text for an article. These tests stop at the request the daemon would send.
"""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

from openai4s import credentials_inventory, literature_access
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import get_store

KEY = "els-CANARY-0000-text-mining-key"
REPO = Path(__file__).resolve().parents[1]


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
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""
    raw: list[bytes] = []

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None, security=None):
            raw.append(payload)
            sent.update(code=code, body=json.loads(payload.decode("utf-8")))

        handler._send = _send
        handler.command = method
        handler.path = f"/api/v1{path}"
        data = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(data)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(data if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call, raw


def test_presets_and_proxy_on_the_credentials_page(tmp_path):
    runner, call, raw = _api(tmp_path)
    try:
        rows = {r["id"]: r for r in call("GET", "/credentials")["body"]["credentials"]}
        for cid in ("elsevier_api_key", "wiley_tdm_token", "literature_proxy"):
            assert rows[cid]["group"] == "literature"
            assert rows[cid]["configured"] is False
        assert rows["elsevier_api_key"]["sent_to"] == "api.elsevier.com"
        assert (
            call("PUT", "/credentials/elsevier_api_key", {"value": KEY})["code"] == 200
        )
        bad = call(
            "PUT",
            "/credentials/literature_proxy",
            {"value": "http://proxy.example.edu/login?url="},
        )
        assert bad["code"] == 400
        assert (
            call(
                "PUT",
                "/credentials/literature_proxy",
                {"value": "https://proxy.example.edu/x"},
            )["code"]
            == 400
        )
        good = call(
            "PUT",
            "/credentials/literature_proxy",
            {"value": "https://login.ezproxy.example.edu/login?url="},
        )
        rows = {r["id"]: r for r in good["body"]["credentials"]}
        assert (
            rows["literature_proxy"]["display"]
            == "https://login.ezproxy.example.edu/login?url="
        )
        assert rows["elsevier_api_key"]["configured"] is True
        assert KEY.encode() not in b"".join(raw)
        call("DELETE", "/credentials/literature_proxy")
        assert literature_access.proxy_prefix(runner.store) == ""
    finally:
        runner.close()


def test_the_key_goes_only_to_the_publisher_api_and_the_agent_is_told_what_exists(
    tmp_path,
):
    store = get_store(tmp_path / "openai4s.db")
    assert literature_access.prompt_line(store) == ""
    credentials_inventory.save(store, "elsevier_api_key", KEY)
    literature_access.set_proxy_prefix(
        store, "https://login.ezproxy.example.edu/login?url="
    )
    table = credentials_inventory.headers_for_fetch(
        store, "https://api.elsevier.com/content/article/doi/10.1016/j.x.2020.1"
    )
    assert table["api.elsevier.com"] == {"X-ELS-APIKey": KEY}
    assert (
        credentials_inventory.headers_for_fetch(
            store, "https://www.sciencedirect.com/x"
        )
        is None
    )
    line = literature_access.prompt_line(store)
    assert "Elsevier" in line and "Wiley" not in line
    assert "fetch_publisher_fulltext" in line
    assert "https://login.ezproxy.example.edu/login?url=https://doi.org/<DOI>" in line
    assert KEY not in line
    assert (
        literature_access.proxy_link("https://p.example.edu/login?url=", "10.1/abc")
        == "https://p.example.edu/login?url=https://doi.org/10.1/abc"
    )
    assert literature_access.proxy_link(
        "https://p.example.edu/go?u={url}", "10.1/a b"
    ).endswith("u=https%3A%2F%2Fdoi.org%2F10.1%2Fa%2520b")


def _sidecar():
    spec = importlib.util.spec_from_file_location(
        "litrev_kernel_under_test", REPO / "skills" / "literature-review" / "kernel.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "doi, publisher, host",
    [
        ("10.1016/j.cell.2020.01.001", "elsevier", "api.elsevier.com"),
        ("https://doi.org/10.1002/anie.202000001", "wiley", "api.wiley.com"),
        ("10.1111/nph.16000", "wiley", "api.wiley.com"),
    ],
)
def test_the_literature_helper_maps_a_doi_to_its_publisher_api(doi, publisher, host):
    found = _sidecar().publisher_fulltext_url(doi)
    assert found[0] == publisher
    assert found[1].startswith(f"https://{host}/")


def test_the_literature_helper_reports_a_refusal_instead_of_guessing(monkeypatch):
    kernel = _sidecar()
    assert kernel.publisher_fulltext_url("10.1038/nature12373") is None
    calls = []

    class _Host:
        def web_fetch(self, url, **options):
            calls.append(url)
            return {"error": "HTTP 401 Unauthorized"}

    monkeypatch.setattr(kernel, "lr_sdk", lambda: _Host())
    result = kernel.fetch_publisher_fulltext("10.1016/j.cell.2020.01.001")
    assert result == {
        "ok": False,
        "publisher": "elsevier",
        "reason": "HTTP 401 Unauthorized",
    }
    assert calls and calls[0].startswith("https://api.elsevier.com/")
