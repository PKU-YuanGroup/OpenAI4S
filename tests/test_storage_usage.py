"""G-85: Settings -> Storage says where the data lives and what takes the space.

The data directory could only be moved by environment variable and sized from
a shell. ``GET /storage/usage`` reports its path and its bytes per category;
``POST /storage/cache/clear`` empties the one regenerable category.
"""

from __future__ import annotations

import os

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import storage_routes
from openai4s.server.errors import GatewayError
from openai4s.server.storage_usage import UsageCache, clear_cache, scan


def _write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


@pytest.fixture
def data_dir(tmp_path):
    root = tmp_path / "data"
    _write(root / "artifacts" / "f-1" / "plot.png", 1000)
    _write(root / "artifact-versions" / "v-1", 300)
    _write(root / "agent-workspaces" / "f-1" / "x.csv", 200)
    _write(root / "cache" / "matplotlib-fonts" / "k" / "fontlist.json", 50)
    _write(root / "logs" / "daemon.log", 10)
    _write(root / "openai4s.db", 20)
    _write(root / "notes.txt", 5)
    package = _write(root / "micromamba" / "pkgs" / "numpy" / "lib.so", 4000)
    linked = root / "environments" / "python" / "lib.so"
    linked.parent.mkdir(parents=True)
    os.link(package, linked)
    outside = _write(tmp_path / "outside" / "big.bin", 9000)
    (root / "agent-workspaces" / "f-1" / "link").symlink_to(outside)
    return root


def _by_id(result):
    return {row["id"]: row for row in result["categories"]}


def test_usage_is_split_by_category(data_dir):
    result = scan(data_dir)
    rows = _by_id(result)
    assert rows["artifacts"]["bytes"] == 1000
    assert rows["versions"]["bytes"] == 300
    assert rows["workspaces"]["bytes"] == 200  # the symlink is not followed
    assert rows["cache"]["bytes"] == 50 and rows["cache"]["clearable"] is True
    assert rows["logs"]["bytes"] == 10
    assert rows["database"]["bytes"] == 20
    assert rows["other"]["bytes"] == 5
    # A hard-linked package counts once, under whichever name is met first.
    assert rows["environments"]["bytes"] == 4000
    assert result["total_bytes"] == 1000 + 300 + 200 + 50 + 10 + 20 + 5 + 4000
    assert result["truncated"] is False
    assert result["data_dir"] == str(data_dir)
    assert [row["id"] for row in result["categories"] if row["clearable"]] == ["cache"]


def test_a_stores_data_dir_reports_nothing_under_other(tmp_path):
    """The Store keeps ``openai4s.db-journal`` beside the database, empty
    between writes. It is one of the database's files, as the page's copy for
    the category says, and not something under Other."""
    from openai4s.store import Store

    Store(Config(data_dir=tmp_path).db_path).close()
    assert (tmp_path / "openai4s.db-journal").is_file()

    rows = _by_id(scan(tmp_path))
    assert (rows["other"]["files"], rows["other"]["bytes"]) == (0, 0)
    assert rows["database"]["files"] == 2  # openai4s.db and its journal


def test_a_scan_over_budget_says_it_is_partial(data_dir):
    assert scan(data_dir, max_entries=3)["truncated"] is True


def test_clearing_the_cache_frees_it_and_nothing_else(data_dir, tmp_path):
    outside = _write(tmp_path / "keep" / "precious.txt", 77)
    (data_dir / "cache" / "escape").symlink_to(outside.parent)
    result = clear_cache(data_dir)
    assert result["ok"] is True
    assert result["freed_bytes"] == 50
    assert (data_dir / "cache").is_dir()
    assert list((data_dir / "cache").iterdir()) == []
    assert outside.read_bytes() == b"x" * 77  # a link inside was unlinked, not followed
    assert (data_dir / "artifacts" / "f-1" / "plot.png").exists()


def test_a_symlinked_cache_folder_is_refused(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    target = tmp_path / "elsewhere"
    _write(target / "file", 10)
    (root / "cache").symlink_to(target)
    result = clear_cache(root)
    assert result["ok"] is False
    assert (target / "file").exists()


def test_the_usage_is_reused_for_a_minute_unless_asked_again(data_dir):
    now = [0.0]
    calls = []

    def scanner(path):
        calls.append(path)
        return scan(path)

    cache = UsageCache(clock=lambda: now[0], ttl_s=60)
    assert cache.get(data_dir, scanner=scanner)["cached"] is False
    now[0] = 30
    assert cache.get(data_dir, scanner=scanner)["cached"] is True
    assert cache.get(data_dir, refresh=True, scanner=scanner)["cached"] is False
    now[0] = 200
    cache.get(data_dir, scanner=scanner)
    assert len(calls) == 3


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


def _call(handler, method, path, *, body=None, query=None):
    replies: list[tuple] = []
    handler._query = lambda: query or {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def test_the_routes_report_and_clear(tmp_path):
    runner, handler = _setup(tmp_path)
    try:
        _write(tmp_path / "cache" / "matplotlib-fonts" / "k" / "fontlist.json", 64)
        code, body = _call(handler, "GET", "/storage/usage")
        assert code == 200
        assert body["data_dir"] == str(tmp_path)
        assert _by_id(body)["cache"]["bytes"] == 64
        code, body = _call(handler, "POST", "/storage/cache/clear")
        assert code == 200
        assert body["freed_bytes"] == 64
        assert _by_id(body["usage"])["cache"]["bytes"] == 0
    finally:
        runner.store.close()


def test_a_team_member_may_not_read_or_clear(tmp_path, monkeypatch):
    runner, handler = _setup(tmp_path)
    try:
        monkeypatch.setattr(storage_routes.team_policy, "enabled", lambda _h: True)
        monkeypatch.setattr(storage_routes.team_policy, "is_admin", lambda _h: False)
        for method, path in (
            ("GET", "/storage/usage"),
            ("POST", "/storage/cache/clear"),
        ):
            with pytest.raises(GatewayError) as refused:
                _call(handler, method, path)
            assert refused.value.code == 403
            assert refused.value.error_code == "admin_only"
    finally:
        runner.store.close()


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    routes = http_routes()
    assert "/storage/usage" in routes
    assert "/storage/cache/clear" in routes
