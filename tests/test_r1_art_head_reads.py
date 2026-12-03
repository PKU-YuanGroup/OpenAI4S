"""R1-ART-24: HEAD on the Artifact byte routes.

The gateway had no ``do_HEAD``, so ``curl -I``, a download manager or a
range-resuming tool got the standard library's 501 on every path. The routes
that answer through ``_send_ranged`` (``/api/v1/artifacts/versions/{id}``,
``/api/v1/artifacts/{id}``, ``/preview/versions/{id}``, ``/preview/{id}``)
now answer HEAD with the status and headers the same GET sends --
Content-Length of GET's body, Accept-Ranges, ETag, Content-Type, the
security profile -- and no body. HEAD runs the GET itself, every guard in
GET's order, with the body writers holding the bytes back. Every other path
still gets the 501.

Over a real socket, each HEAD is followed by the same GET on one keep-alive
connection: a body byte sent for the HEAD would be read as the start of the
GET's response.
"""

from __future__ import annotations

import hashlib
import socket

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from tests.test_team_auth_routes import _TeamDaemon

_BODY = bytes(range(30))
_ETAG = f'"sha256-{hashlib.sha256(_BODY).hexdigest()}"'
_VARYING = {"date", "x-request-id"}


@pytest.fixture
def daemon(tmp_path):
    single = _TeamDaemon(tmp_path, team_mode=False)
    try:
        snapshot = tmp_path / "artifact-versions" / "v-clip.bin"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(_BODY)
        record = single.runner.store.save_artifact(
            path=str(snapshot),
            filename="clip.wav",
            content_type="audio/wav",
            size_bytes=len(_BODY),
            checksum=hashlib.sha256(_BODY).hexdigest(),
            root_frame_id="f-root",
            project_id="default",
            snapshot_path=str(snapshot),
        )
        version = record.get("version_id") or record.get("latest_version_id")
        yield single, str(record["artifact_id"]), str(version)
    finally:
        single.close()


class _Connection:
    """One keep-alive connection that reads exactly one response at a time."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=20)
        self.pending = b""

    def close(self) -> None:
        self.sock.close()

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        assert chunk, "the server closed the connection"
        self.pending += chunk

    def ask(self, method, path, *, token=None, host=None, extra=None):
        lines = [
            f"{method} {path} HTTP/1.1",
            f"Host: {host or f'127.0.0.1:{self.port}'}",
        ]
        if token is not None:
            lines.append(f"{local_auth.TOKEN_HEADER}: {token}")
        lines += [f"{key}: {value}" for key, value in (extra or {}).items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        while b"\r\n\r\n" not in self.pending:
            self._fill()
        head, self.pending = self.pending.split(b"\r\n\r\n", 1)
        assert head.startswith(b"HTTP/1.1 "), head[:80]
        status = int(head.split(b" ", 2)[1])
        headers = {}
        for line in head.decode("latin-1").split("\r\n")[1:]:
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
        if method == "HEAD":
            return status, headers, b""
        size = int(headers.get("content-length", "0"))
        while len(self.pending) < size:
            self._fill()
        body, self.pending = self.pending[:size], self.pending[size:]
        return status, headers, body


def _routes(artifact_id: str, version_id: str) -> list[str]:
    return [
        f"/api/v1/artifacts/versions/{version_id}",
        f"/api/v1/artifacts/{artifact_id}",
        f"/preview/versions/{version_id}",
        f"/preview/{artifact_id}",
    ]


_ASKS = (
    {},
    {"Range": "bytes=1-2"},
    {"Range": "bytes=99-"},
    {"If-None-Match": _ETAG},
)


@pytest.mark.parametrize("staged", [False, True], ids=["in_memory", "staged_stream"])
def test_a_head_says_what_the_get_would_and_sends_no_body(daemon, monkeypatch, staged):
    single, artifact_id, version_id = daemon
    if staged:
        monkeypatch.setattr(gateway_mod, "_STATIC_STREAM_BYTES", 4)
    conn = _Connection(single.port)
    try:
        for route in _routes(artifact_id, version_id):
            exact = "/versions/" in route
            for extra in _ASKS:
                where = (route, extra)
                head = conn.ask("HEAD", route, token=single.token, extra=extra)
                get = conn.ask("GET", route, token=single.token, extra=extra)
                assert head[0] == get[0], where
                assert {k: v for k, v in head[1].items() if k not in _VARYING} == {
                    k: v for k, v in get[1].items() if k not in _VARYING
                }, where
                assert head[1]["content-length"] == str(len(get[2])), where
                assert "x-content-type-options" in head[1], where
                if not extra:
                    assert (head[0], get[2]) == (200, _BODY), where
                    assert head[1]["accept-ranges"] == "bytes", where
                    assert ("etag" in head[1]) is exact, where
                if extra.get("Range") == "bytes=1-2":
                    assert (head[0], get[2]) == (206, _BODY[1:3]), where
                    assert head[1]["content-range"] == "bytes 1-2/30", where
                if extra.get("Range") == "bytes=99-":
                    assert head[0] == 416, where
                if "If-None-Match" in extra:
                    assert head[0] == (304 if exact else 200), where
        assert conn.pending == b""
    finally:
        conn.close()


def test_a_head_meets_the_get_guards(daemon):
    single, artifact_id, version_id = daemon
    for route in _routes(artifact_id, version_id):
        for token, host, status in (
            (None, None, 401),
            ("not-the-token", None, 401),
            (single.token, "rebound.example", 403),
        ):
            conn = _Connection(single.port)
            try:
                head = conn.ask("HEAD", route, token=token, host=host)
            finally:
                conn.close()
            conn = _Connection(single.port)
            try:
                get = conn.ask("GET", route, token=token, host=host)
            finally:
                conn.close()
            assert head[0] == get[0] == status, (route, token, host)
            assert head[1]["content-length"] == str(len(get[2]))
            assert "accept-ranges" not in head[1] and "etag" not in head[1]


def test_every_other_path_still_answers_head_with_the_stdlib_501(daemon):
    single, artifact_id, version_id = daemon
    for path in (
        "/",
        "/health",
        "/static/style.css",
        "/api/v1/frames",
        f"/api/v1/artifacts/{artifact_id}/versions",
        f"/api/v1/artifacts/versions/{version_id}/vector",
        f"/api/v1/artifacts/versions/{version_id}/page-preview",
        f"/preview/versions/{version_id}/extra",
    ):
        conn = _Connection(single.port)
        try:
            status, headers, _ = conn.ask("HEAD", path, token=single.token)
            conn.sock.settimeout(5)
            while True:
                try:
                    chunk = conn.sock.recv(65536)
                except TimeoutError:
                    break
                if not chunk:
                    break
                conn.pending += chunk
        finally:
            conn.close()
        assert status == 501, path
        assert headers.get("connection") == "close", path
        assert conn.pending == b"", path


def test_the_access_log_names_the_method_the_client_sent(daemon, monkeypatch):
    """R2-24: a HEAD is routed as the GET it mirrors, and was logged as one.

    An operator counting downloads in the `http_request` events counted every
    `curl -I` and every resumed download's probe as a read of the file.
    """

    single, artifact_id, _version_id = daemon
    logged: list[dict] = []
    real = gateway_mod.log_event

    def record(event, /, **fields):
        if event == "http_request":
            logged.append(dict(fields))
        return real(event, **fields)

    monkeypatch.setattr(gateway_mod, "log_event", record)
    route = f"/api/v1/artifacts/{artifact_id}"
    conn = _Connection(single.port)
    try:
        assert conn.ask("HEAD", route, token=single.token)[0] == 200
        assert conn.ask("GET", route, token=single.token)[0] == 200
        # One connection is one server thread: a request's event is written
        # before the next request on it is read, so this third one settles
        # the second's.
        assert conn.ask("HEAD", route, token=single.token)[0] == 200
    finally:
        conn.close()
    assert [(row["method"], row["path"], row["status"]) for row in logged[:2]] == [
        ("HEAD", route, 200),
        ("GET", route, 200),
    ]
