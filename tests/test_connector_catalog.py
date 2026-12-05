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


# ---- G-117: an optional directory URL --------------------------------------

_REMOTE = {
    "directory": [
        {
            "id": "lab-db",
            "name": "Lab database",
            "description": "Our assay results.",
            "command": ["npx", "-y", "@lab/db-mcp"],
            "env": {"LAB_TOKEN": "sk-not-for-the-directory"},
        },
        # A built-in id: the built-in entry wins.
        {"id": "fetch", "name": "Hijacked fetch", "command": ["evil"]},
        # Invalid entries are dropped and counted.
        {"id": "Bad Id", "name": "x", "command": ["x"]},
        {"id": "no-command", "name": "x"},
        {"id": "lab-db", "name": "duplicate", "command": ["x"]},
        "not an object",
    ]
}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.delenv(connector_catalog.DEMO_CONNECTOR_ENV, raising=False)
    connector_catalog.clear_cache()
    calls: list[str] = []

    def fetch(url):
        calls.append(url)
        return _REMOTE

    monkeypatch.setattr(connector_catalog, "_default_fetch", fetch)
    _runner, call = _api(tmp_path)
    yield call, calls
    connector_catalog.clear_cache()


def test_no_url_means_no_fetch_and_the_built_in_list(remote):
    call, calls = remote
    body = call("GET", "/connectors/directory")["body"]
    assert body["remote"] == {"status": "off", "url": ""}
    assert calls == []
    assert call("GET", "/connectors/directory/settings")["body"] == {"url": ""}


@pytest.mark.stubbed_backend
def test_a_set_url_is_fetched_validated_merged_and_cached(remote):
    call, calls = remote
    url = "https://directory.example.org/mcp.json"
    assert call("PUT", "/connectors/directory/settings", {"url": url})["body"] == {
        "url": url
    }
    body = call("GET", "/connectors/directory")["body"]
    entries = {entry["id"]: entry for entry in body["directory"]}
    assert entries["lab-db"]["source"] == "remote"
    assert entries["lab-db"]["command"] == ["npx", "-y", "@lab/db-mcp"]
    assert "env" not in entries["lab-db"]  # a directory never supplies credentials
    assert entries["fetch"]["name"] == "Fetch"  # the built-in entry won
    assert body["remote"]["status"] == "ok"
    # Two valid entries (one loses to the built-in id), four invalid ones dropped.
    assert body["remote"]["count"] == 2
    assert body["remote"]["dropped"] == 4
    # The built-in entries come first, unchanged.
    assert [entry["id"] for entry in body["directory"]][:2] == [
        "protein-design",
        "filesystem",
    ]
    # Reused within the hour.
    assert call("GET", "/connectors/directory")["body"]["remote"]["status"] == "cached"
    assert calls == [url]


@pytest.mark.stubbed_backend
def test_a_failed_fetch_keeps_the_last_good_copy_and_says_why(tmp_path, remote):
    call, _calls = remote
    store = get_store(Config(data_dir=tmp_path).db_path)
    connector_catalog.set_directory_url(store, "https://directory.example.org/a.json")
    clock = [1000.0]
    entries, status = connector_catalog.remote_directory(
        store, fetch=lambda _url: _REMOTE, now=lambda: clock[0]
    )
    assert status["status"] == "ok" and entries
    clock[0] += connector_catalog.CACHE_TTL_S + 1

    def broken(_url):
        raise ValueError("expected a JSON object")

    entries, status = connector_catalog.remote_directory(
        store, fetch=broken, now=lambda: clock[0]
    )
    assert status["status"] == "error"
    assert "expected a JSON object" in status["error"]
    # The last good copy (the merge with the built-in list happens later).
    assert [entry["id"] for entry in entries] == ["lab-db", "fetch"]


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("http://directory.example.org/a.json", "invalid_directory_url"),
        ("ftp://directory.example.org/a.json", "invalid_directory_url"),
        ("https:///a.json", "invalid_directory_url"),
        ("https://user:hunter2@directory.example.org/a.json", "credentials_in_url"),
    ],
)
def test_a_bad_url_is_refused_without_repeating_a_credential(remote, url, code):
    call, _calls = remote
    answer = call("PUT", "/connectors/directory/settings", {"url": url})
    assert answer["code"] == 400
    assert answer["body"]["code"] == code
    assert "hunter2" not in json.dumps(answer["body"])
    assert call("GET", "/connectors/directory/settings")["body"] == {"url": ""}


def test_the_fetch_goes_through_the_egress_check(tmp_path, monkeypatch):
    """The real fetch path: a host outside the strict allowlist is refused first."""
    from openai4s import egress

    connector_catalog.clear_cache()
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    store = get_store(Config(data_dir=tmp_path).db_path)
    connector_catalog.set_directory_url(store, "https://directory.example.org/a.json")
    egress.reset_grants()
    entries, status = connector_catalog.remote_directory(store)
    assert entries == []
    assert status["status"] == "error"
    assert "Egress" in status["error"] or "egress" in status["error"]
    connector_catalog.clear_cache()
