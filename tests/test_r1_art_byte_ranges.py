"""R1-ART-12: the artifact byte routes answer a single byte range.

A browser asks for ranges to seek in audio and video (Safari will not play a
medium from a server that ignores them), and its PDF viewer and a resumed
download ask too. At 2751faf0 `GET /artifacts/versions/{id}` and
`GET /artifacts/{id}` ignored `Range` and sent the whole file with 200 and no
`Accept-Ranges`. They now answer one range with 206 and `Content-Range`, an
unsatisfiable one with 416, and anything else (several ranges, another unit,
an `If-Range` no validator here confirms; R1-ART-22 gave the exact read one)
with the whole body. The team and byte guards still run before a byte is
read.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _TeamDaemon,
)
from tests.test_team_isolation_hardening import _create_session, _pid

_BODY = bytes(range(10)) * 3  # 30 bytes


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.fixture
def served(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    versions = tmp_path / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    snapshot = versions / "v-clip.bin"
    snapshot.write_bytes(_BODY)
    record = runner.store.save_artifact(
        path=str(snapshot),
        filename="clip.wav",
        content_type="audio/wav",
        size_bytes=len(_BODY),
        checksum=hashlib.sha256(_BODY).hexdigest(),
        root_frame_id="f-root",
        project_id="default",
        snapshot_path=str(snapshot),
    )
    try:
        yield cfg, runner, record
    finally:
        runner.close()


def _get(cfg, runner, path, headers=None):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-r1art12"
    reply: dict = {"headers": {}}
    handler.wfile = io.BytesIO()
    handler.send_response = lambda code, *a: reply.update(code=code)
    handler.send_header = lambda key, value: reply["headers"].__setitem__(key, value)
    handler.end_headers = lambda: None
    handler.command = "GET"
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
        **(headers or {}),
    }
    handler._route("GET")
    return reply["code"], reply["headers"], handler.wfile.getvalue()


def _routes(record):
    version = record.get("version_id") or record.get("latest_version_id")
    return [f"/artifacts/versions/{version}", f"/artifacts/{record['artifact_id']}"]


@pytest.mark.parametrize("which", [0, 1], ids=["exact_version", "current"])
@pytest.mark.parametrize("staged", [False, True], ids=["in_memory", "staged_stream"])
def test_one_range_is_answered_with_206(served, monkeypatch, which, staged):
    cfg, runner, record = served
    if staged:
        monkeypatch.setattr(gateway_mod, "_STATIC_STREAM_BYTES", 4)
    route = _routes(record)[which]

    status, headers, body = _get(cfg, runner, route)
    assert (status, body) == (200, _BODY)
    assert headers["Accept-Ranges"] == "bytes"

    for spec, first, last in (
        ("bytes=2-5", 2, 5),
        ("bytes=25-", 25, 29),
        ("bytes=-4", 26, 29),
        ("bytes=28-1000", 28, 29),
        ("BYTES = 0-0", 0, 0),
    ):
        status, headers, body = _get(cfg, runner, route, {"Range": spec})
        assert status == 206, spec
        assert body == _BODY[first : last + 1], spec
        assert headers["Content-Range"] == f"bytes {first}-{last}/30", spec
        assert headers["Content-Length"] == str(last - first + 1), spec
        assert headers["Accept-Ranges"] == "bytes"
        assert headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("which", [0, 1], ids=["exact_version", "current"])
def test_an_unsatisfiable_range_is_416_and_others_get_the_whole_body(served, which):
    cfg, runner, record = served
    route = _routes(record)[which]

    for spec in ("bytes=30-", "bytes=99-100", "bytes=-0"):
        status, headers, body = _get(cfg, runner, route, {"Range": spec})
        assert status == 416, spec
        assert headers["Content-Range"] == "bytes */30"
        assert json.loads(body)["code"] == "range_not_satisfiable"

    for request in (
        {"Range": "bytes=0-1,4-5"},
        {"Range": "items=0-1"},
        {"Range": "bytes=5-2"},
        {"Range": "bytes=" + "9" * 5000 + "-"},
        {"Range": "bytes=0-1", "If-Range": '"anything"'},
    ):
        status, headers, body = _get(cfg, runner, route, request)
        assert (status, body) == (200, _BODY), request


@pytest.fixture()
def team(tmp_path: Path):
    node = _TeamDaemon(tmp_path)
    node.seed_user("alice", "fake-pw-a")
    node.seed_user("bob", "fake-pw-b")
    node.store.create_project(name="proj-one", description="", context="")
    try:
        yield node
    finally:
        node.close()


def _raw_get(port, path, cookie, extra=""):
    import socket

    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(
            (
                f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Cookie: {cookie}\r\n{extra}Connection: close\r\n\r\n"
            ).encode()
        )
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode("latin-1"), body


def test_the_team_guard_runs_before_a_range_is_read(team):
    alice = _login(team, "alice", "fake-pw-a")
    bob = _login(team, "bob", "fake-pw-b")
    versions = Path(team.cfg.data_dir) / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    snapshot = versions / "v-team.bin"
    snapshot.write_bytes(_BODY)
    record = team.store.save_artifact(
        path=str(snapshot),
        filename="clip.wav",
        content_type="audio/wav",
        size_bytes=len(_BODY),
        checksum=hashlib.sha256(_BODY).hexdigest(),
        root_frame_id=_create_session(team, alice),
        project_id=_pid(team),
        snapshot_path=str(snapshot),
    )
    route = f"/api/v1{_routes(record)[0]}"

    status, head, body = _raw_get(team.port, route, alice, "Range: bytes=1-2\r\n")
    assert (status, body) == (206, _BODY[1:3])
    # Another member learns nothing, satisfiable range or not.
    for spec in ("bytes=1-2", "bytes=99-"):
        status, head, body = _raw_get(team.port, route, bob, f"Range: {spec}\r\n")
        assert status == 404, (spec, head)
        assert "Content-Range" not in head
