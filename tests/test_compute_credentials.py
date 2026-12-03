"""G-82: a provider's key is saved from Settings -> Compute, never shown again.

Connecting NVIDIA NIM meant restarting the daemon with ``NVIDIA_API_KEY`` in
its environment ("there is nothing to set up on this page"). A provider's
declared secret can now be saved through the credentials broker, reaches the
helper over the channel the manager already uses, and is never returned to
the browser. The connection test makes one authenticated read; here its
opener is injected, so nothing leaves the machine.
"""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute import credentials
from openai4s.compute.manager import ComputeManager
from openai4s.config import Config, LLMConfig
from openai4s.server import compute_credentials_routes
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.store import get_store

SKILLS = Path(__file__).resolve().parents[1] / "skills"
CANARY = "nvapi-canary-7f3e1d"


@pytest.fixture
def store(tmp_path):
    db = get_store(tmp_path / "db.sqlite")
    yield db
    db.close()


def test_the_nvidia_provider_declares_its_keys():
    assert credentials.declared_secrets(SKILLS, "nvidia") == [
        "NGC_API_KEY",
        "NVIDIA_API_KEY",
    ]
    assert credentials.declared_secrets(SKILLS, "nope") == []


def test_a_saved_key_resolves_and_the_environment_wins(store):
    names = ["NVIDIA_API_KEY"]
    credentials.save(store, names, "NVIDIA_API_KEY", "  " + CANARY + "  ")
    assert credentials.resolve(store, "NVIDIA_API_KEY", {}) == (CANARY, "saved")
    assert credentials.resolve(
        store, "NVIDIA_API_KEY", {"NVIDIA_API_KEY": "from-env"}
    ) == (
        "from-env",
        "environment",
    )
    assert credentials.describe(store, names, {}) == [
        {"name": "NVIDIA_API_KEY", "configured": True, "source": "saved"}
    ]
    credentials.save(store, names, "NVIDIA_API_KEY", "")
    assert credentials.resolve(store, "NVIDIA_API_KEY", {}) == ("", None)


def test_only_a_declared_single_line_secret_can_be_saved(store):
    with pytest.raises(credentials.CredentialError) as unknown:
        credentials.save(store, ["NVIDIA_API_KEY"], "LLM_API_KEY", "x")
    assert unknown.value.code == "unknown_secret"
    with pytest.raises(credentials.CredentialError) as multi:
        credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", "a\nb")
    assert multi.value.code == "invalid_secret"


def test_the_helper_gets_a_saved_key_over_its_credential_channel(store, monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NGC_API_KEY", raising=False)
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    manager = SimpleNamespace(_store=store)
    prov = {"meta": {"secret_env": ["NGC_API_KEY", "NVIDIA_API_KEY"]}}
    assert ComputeManager._provider_creds(manager, prov) == {"NVIDIA_API_KEY": CANARY}


class _Response:
    def __init__(self, status, body=b""):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_MODELS = json.dumps(
    {
        "data": [
            {"id": "nvidia/nv-embed-v1"},
            {"id": "acme/retired-chat"},
            {"id": "acme/chat-small"},
        ]
    }
).encode()


def _refused(status):
    return urllib.error.HTTPError("u", status, "no", {}, io.BytesIO())


def _service(chat, seen, models=_MODELS):
    """The service as it behaves: anyone may read the model list (200 with or
    without a key), and only a chat request is judged on the key. ``chat`` is
    the outcome of that request, or a function of the model asked."""

    def open_url(request, timeout):
        seen.append(request)
        if request.get_method() == "GET":
            if isinstance(models, Exception):
                raise models
            return _Response(200, models)
        outcome = chat(json.loads(request.data)["model"]) if callable(chat) else chat
        if isinstance(outcome, Exception):
            raise outcome
        return _Response(outcome)

    return open_url


def test_the_connection_test_judges_the_key_on_a_request_the_service_authenticates(
    store,
):
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    seen: list = []
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(200, seen)
    )
    assert result == {"ok": True, "code": "ok", "status": 200, "source": "saved"}
    listing, chat = seen
    # The list is public: it is read without the key.
    assert listing.full_url == "https://integrate.api.nvidia.com/v1/models"
    assert listing.get_header("Authorization") is None
    assert chat.full_url == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert chat.get_header("Authorization") == "Bearer " + CANARY
    body = json.loads(chat.data)
    # The smallest request there is, to a likely chat model (not the embedder).
    assert body["max_tokens"] == 1 and body["model"] == "acme/retired-chat"


def test_a_key_the_service_does_not_know_is_refused_although_the_list_answers_200(
    store,
):
    """Found against the live service: `GET /v1/models` answered 200 to a
    made-up key (and to no key at all), so the button said "Connected" for any
    string. A chat request with that key is refused with 403."""
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    seen: list = []
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(_refused(403), seen)
    )
    assert result == {
        "ok": False,
        "code": "key_refused",
        "status": 403,
        "source": "saved",
    }
    assert [request.get_method() for request in seen] == ["GET", "POST"]
    assert CANARY not in json.dumps(result)


def test_a_retired_or_non_chat_model_is_skipped_for_the_next_one(store):
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    seen: list = []
    answers = {"acme/retired-chat": _refused(410), "acme/chat-small": 200}
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(answers.__getitem__, seen)
    )
    assert result["ok"] is True and result["status"] == 200
    asked = [json.loads(r.data)["model"] for r in seen if r.get_method() == "POST"]
    assert asked == ["acme/retired-chat", "acme/chat-small"]

    # Every listed model turns the request down: the key was never accepted,
    # so this is not a success, and it stops after a bounded number of tries.
    seen.clear()
    many = json.dumps({"data": [{"id": f"acme/m{i}"} for i in range(9)]}).encode()
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(_refused(404), seen, many)
    )
    assert result["ok"] is False and result["code"] == "http_error"
    assert result["status"] == 404
    assert len(seen) == 1 + credentials.TEST_MODEL_TRIES


def test_a_list_with_nothing_to_ask_never_sends_the_key(store):
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    seen: list = []
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(200, seen, b'{"data": []}')
    )
    assert result["ok"] is False and result["code"] == "http_error"
    assert [request.get_method() for request in seen] == ["GET"]
    assert all(r.get_header("Authorization") is None for r in seen)


@pytest.mark.parametrize("where", ["listing", "chat"])
def test_an_unreachable_service_says_so_without_the_key(store, where):
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    down = urllib.error.URLError("connection refused " + CANARY)
    opener = (
        _service(200, [], models=down) if where == "listing" else _service(down, [])
    )
    result = credentials.connectivity_test("nvidia", store, environ={}, opener=opener)
    assert result["ok"] is False and result["code"] == "unreachable"
    assert CANARY not in json.dumps(result)


def test_no_key_or_a_blocked_host_never_calls_out(store, monkeypatch):
    seen: list = []
    assert (
        credentials.connectivity_test(
            "nvidia", store, environ={}, opener=_service(200, seen)
        )["code"]
        == "not_configured"
    )
    credentials.save(store, ["NVIDIA_API_KEY"], "NVIDIA_API_KEY", CANARY)
    from openai4s import egress

    def blocked(url):
        raise egress.EgressBlocked("blocked by allowlist")

    monkeypatch.setattr(egress, "check_url", blocked)
    result = credentials.connectivity_test(
        "nvidia", store, environ={}, opener=_service(200, seen)
    )
    assert result["code"] == "egress_blocked"
    assert seen == []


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

    runner = gateway_mod.SessionRunner(config, _Hub(), start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, _Hub(), runner))
    return runner, handler


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


@pytest.mark.stubbed_backend
def test_the_routes_save_report_and_test_but_never_return_the_key(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NGC_API_KEY", raising=False)
    runner, handler = _setup(tmp_path)
    try:
        code, body = _call(handler, "GET", "/compute/providers/nvidia/credentials")
        assert code == 200 and body["test_available"] is True
        assert {row["name"]: row["configured"] for row in body["secrets"]} == {
            "NGC_API_KEY": False,
            "NVIDIA_API_KEY": False,
        }
        code, body = _call(
            handler,
            "PUT",
            "/compute/providers/nvidia/credentials",
            body={"name": "NVIDIA_API_KEY", "value": CANARY},
        )
        assert code == 200
        assert CANARY not in json.dumps(body)
        assert {
            "name": "NVIDIA_API_KEY",
            "configured": True,
            "source": "saved",
        } in body["secrets"]
        seen: list = []
        # R7-LEAD-7: the test has an opener of its own (it follows no redirect).
        monkeypatch.setattr(
            credentials,
            "_test_opener",
            lambda: SimpleNamespace(open=_service(200, seen)),
        )
        code, body = _call(handler, "POST", "/compute/providers/nvidia/test")
        # The public list, then the one request that carries the key.
        assert body["ok"] is True and len(seen) == 2
        with pytest.raises(GatewayError) as unknown:
            _call(handler, "GET", "/compute/providers/nope/credentials")
        assert unknown.value.code == 404
    finally:
        runner.store.close()


def test_a_team_member_may_not_see_or_set_them(tmp_path, monkeypatch):
    runner, handler = _setup(tmp_path)
    try:
        monkeypatch.setattr(
            compute_credentials_routes.team_policy, "enabled", lambda _h: True
        )
        monkeypatch.setattr(
            compute_credentials_routes.team_policy, "is_admin", lambda _h: False
        )
        with pytest.raises(GatewayError) as refused:
            _call(
                handler,
                "PUT",
                "/compute/providers/nvidia/credentials",
                body={"name": "NVIDIA_API_KEY", "value": CANARY},
            )
        assert refused.value.code == 403
    finally:
        runner.store.close()


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    routes = http_routes()
    assert any(
        "/compute/providers/" in route and route.endswith("/credentials")
        for route in routes
    )
