"""G-94: Settings -> Credentials, one list of the stored secrets.

Keys were spread over Models, Network, Connectors, Compute and Storage, and
some (a GitHub token, a scholarly API key) had nowhere to go. The page lists
every credential with where it is managed, saves its own entries through the
same SecretBroker, and never returns a value -- asserted on the secret's
bytes, not on field names.
"""

from __future__ import annotations

import io
import json

import pytest

from openai4s import credentials_inventory, webtools
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

CANARIES = {
    # Not shaped like real tokens: the source secret scan would flag them.
    "github": "CANARY-github-0000-token-value",
    "s2": "s2-CANARY-0000-semantic-scholar-key",
    "custom": "CANARY-custom-0000-lab-instrument-key",
    "llm": "CANARY-llm-0000-key-for-the-list",
}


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
    raw_responses: list[bytes] = []

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None, security=None):
            raw_responses.append(payload)
            sent.update(code=code, body=json.loads(payload.decode("utf-8")))

        handler._send = _send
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

    return runner, call, raw_responses


def test_no_route_ever_returns_a_saved_value(tmp_path):
    runner, call, raw = _api(tmp_path)
    try:
        runner.store.set_secret_setting("llm_api_key", CANARIES["llm"], scope="llm")
        assert (
            call("PUT", "/credentials/github_token", {"value": CANARIES["github"]})[
                "code"
            ]
            == 200
        )
        assert (
            call(
                "PUT",
                "/credentials/semantic_scholar_api_key",
                {"value": CANARIES["s2"]},
            )["code"]
            == 200
        )
        added = call(
            "POST",
            "/credentials/custom",
            {"name": "lab_lims", "value": CANARIES["custom"]},
        )
        assert added["code"] == 200
        listed = call("GET", "/credentials")
        assert listed["code"] == 200
        rows = {row["id"]: row for row in listed["body"]["credentials"]}
        assert rows["github_token"]["configured"] is True
        assert rows["github_token"]["source"] == "saved"
        assert rows["github_token"]["managed_on"] == "credentials"
        assert rows["github_token"]["sent_to"] == "api.github.com"
        assert rows["custom_LAB_LIMS"]["configured"] is True
        assert rows["llm_api_key"]["configured"] is True
        assert rows["llm_api_key"]["managed_on"] == "models"
        assert rows["tavily_api_key"]["configured"] is False
        # Every page that saves secrets is represented, pointing at its tab.
        tabs = {row["managed_on"] for row in rows.values()}
        assert {"models", "network", "storage", "experiments", "credentials"} <= tabs
        # The canary bytes appear in no response, whichever route answered.
        blob = b"".join(raw)
        for value in CANARIES.values():
            assert value.encode() not in blob
        # Stored behind the broker, not in the clear in the settings row.
        assert CANARIES["github"] not in (
            runner.store.get_setting(credentials_inventory.setting_key("github_token"))
            or ""
        )
    finally:
        runner.close()


def test_the_page_saves_only_its_own_entries_and_removes_them(tmp_path):
    runner, call, _raw = _api(tmp_path)
    try:
        refused = call("PUT", "/credentials/llm_api_key", {"value": "x"})
        assert refused["code"] == 404
        assert refused["body"]["code"] == "credential_not_here"
        assert call("PUT", "/credentials/github_token", {"value": "  "})["code"] == 400
        assert (
            call("POST", "/credentials/custom", {"name": "1bad", "value": "v"})["code"]
            == 400
        )
        call("POST", "/credentials/custom", {"name": "LAB_KEY", "value": "v-1"})
        call("PUT", "/credentials/github_token", {"value": "tok-1"})
        call("DELETE", "/credentials/github_token")
        removed = call("DELETE", "/credentials/custom_LAB_KEY")
        rows = {row["id"]: row for row in removed["body"]["credentials"]}
        assert rows["github_token"]["configured"] is False
        assert "custom_LAB_KEY" not in rows
        assert runner.store.get_secret_setting(
            credentials_inventory.setting_key("github_token"), scope="credentials"
        ) in ("", None)
    finally:
        runner.close()


def test_a_saved_key_goes_only_to_its_own_host(tmp_path):
    runner, call, _raw = _api(tmp_path)
    try:
        call("PUT", "/credentials/github_token", {"value": "tok-abc"})
        table = credentials_inventory.headers_for_fetch(
            runner.store, "https://api.github.com/repos/x/y"
        )
        assert table == {"api.github.com": {"Authorization": "Bearer tok-abc"}}
        # Not for another host, a look-alike, or plain http.
        for url in (
            "https://github.com/x/y",
            "https://api.github.com.evil.example/x",
            "http://api.github.com/x",
        ):
            assert credentials_inventory.headers_for_fetch(runner.store, url) is None
        with webtools.bound_headers(table):
            base = {"User-Agent": "t"}
            assert webtools._hop_headers(base, "https://api.github.com/x")[
                "Authorization"
            ]
            # A redirect hop to another host goes without it.
            assert "Authorization" not in webtools._hop_headers(
                base, "https://codeload.github.com/x"
            )
            assert "Authorization" not in webtools._hop_headers(
                base, "http://api.github.com/x"
            )
        # Outside the block nothing is added.
        assert webtools._hop_headers({}, "https://api.github.com/x") == {}
    finally:
        runner.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("path", ["/credentials", "/credentials/github_token"])
def test_a_team_member_is_refused(tmp_path, monkeypatch, path):
    from openai4s.server import team_policy

    monkeypatch.setattr(team_policy, "may_change_instance_config", lambda _self: False)
    runner, call, _raw = _api(tmp_path)
    try:
        method = "GET" if path == "/credentials" else "PUT"
        refused = call(method, path, {"value": "x"} if method == "PUT" else None)
        assert refused["code"] == 403
        assert refused["body"]["code"] == "admin_only"
    finally:
        runner.close()
