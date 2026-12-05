"""A ranged read is still a read: every guard a GET of artifact bytes meets,
a ``Range`` request meets too (R1 NET batch 3, item 2).

R1-ART-12 taught the two artifact byte routes (``GET /artifacts/{id}`` and
``GET /artifacts/versions/{id}``) to answer one ``Range`` with 206. A 206
carries the resource's bytes and its total size (``Content-Range: bytes
a-b/size``), so a 206 -- or a 416, which also states the size -- to a caller
who may not read the resource would be a leak. This walks both routes over
real sockets:

* team mode: the owner gets 206; another member gets the same 404 a plain
  GET gets, satisfiable range or not, with no ``Content-Range``; a guest is
  refused as for any other route; a request with no session gets 401;
* single-user mode: a missing or wrong access token is 401 before any range
  is read; the right one gets 206;
* the hosted share (``ShareRouter``) gates a ranged read behind a live
  share and serves only bytes the projection captured;
* a HEAD (a size without the bytes) gives a caller who may not read
  nothing either.

Found nothing to fix at d4039923. One gap, reported to the ART lane: the
gateway had no HEAD, so every caller got the stdlib's 501; R1-ART-24 added
it for these routes (tests/test_r1_art_head_reads.py).
A guard regression is caught: with `_team_guard_served_artifact`'s
visibility check removed, another member's ``Range`` on the version route
gets 206.
"""

from __future__ import annotations

import base64
import json
import socket
from pathlib import Path

import pytest

from openai4s.server import local_auth
from tests.test_share_router import _drain, _req
from tests.test_share_router import _setup as _share_setup
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _post,
    _TeamDaemon,
)

_BODY = bytes(range(30))


def _send(port, method, path, *, cookie=None, token=None, extra=None):
    lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    if cookie is not None:
        lines.append(f"Cookie: {cookie}")
    if token is not None:
        lines.append(f"{local_auth.TOKEN_HEADER}: {token}")
    lines += [f"{k}: {v}" for k, v in (extra or {}).items()]
    lines.append("Connection: close")
    with socket.create_connection(("127.0.0.1", port), timeout=20) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        data = b""
        while chunk := conn.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    headers = {}
    for line in head.decode("latin-1").split("\r\n")[1:]:
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    return status, headers, body


@pytest.fixture()
def world(tmp_path: Path):
    team = _TeamDaemon(tmp_path)
    single = None
    try:
        team.seed_user("root", "fake-pw-r", role="admin")
        team.seed_user("alice", "fake-pw-a")
        team.seed_user("bob", "fake-pw-b")
        team.seed_user("gwen", "fake-pw-g", role="guest")
        store = team.store
        project = store.create_project(name="p", description="", context="")
        pid = str(project["project_id"] if isinstance(project, dict) else project)
        alice = _login(team, "alice", "fake-pw-a")
        status, raw = _post(
            team.port, "/api/v1/frames", {"project_id": pid}, cookie=alice
        )
        assert status == 200, raw[:300]
        made = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        fid = str(made.get("frame_id") or made.get("id"))
        status, raw = _post(
            team.port,
            "/api/v1/uploads",
            {
                "frame_id": fid,
                "project_id": pid,
                "filename": "clip.bin",
                "content_type": "application/octet-stream",
                "content_base64": base64.b64encode(_BODY).decode(),
            },
            cookie=alice,
        )
        assert status == 200, raw[:300]
        uploaded = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        aid = str(uploaded.get("artifact_id") or uploaded.get("id"))
        vid = str(store.get_artifact(aid)["latest_version_id"])
        single = _TeamDaemon(tmp_path, team_mode=False)
        yield {
            "team": team,
            "single": single,
            "cookies": {
                "alice": alice,
                "bob": _login(team, "bob", "fake-pw-b"),
                "gwen": _login(team, "gwen", "fake-pw-g"),
                "root": _login(team, "root", "fake-pw-r"),
            },
            "routes": [f"/api/v1/artifacts/{aid}", f"/api/v1/artifacts/versions/{vid}"],
        }
    finally:
        if single is not None:
            single.close()
        team.close()


_RANGES = ("bytes=1-2", "bytes=-4", "bytes=99-")


def test_the_owner_and_an_admin_get_a_range(world):
    team = world["team"]
    for route in world["routes"]:
        for who in ("alice", "root"):
            status, headers, body = _send(
                team.port,
                "GET",
                route,
                cookie=world["cookies"][who],
                extra={"Range": "bytes=1-2"},
            )
            assert (status, body) == (206, _BODY[1:3]), (who, route, headers)
            assert headers["content-range"] == "bytes 1-2/30"


def test_another_member_gets_the_plain_gets_404_for_every_range(world):
    team, bob = world["team"], world["cookies"]["bob"]
    for route in world["routes"]:
        plain = _send(team.port, "GET", route, cookie=bob)
        assert plain[0] == 404, route
        for spec in _RANGES:
            status, headers, body = _send(
                team.port, "GET", route, cookie=bob, extra={"Range": spec}
            )
            assert status == 404, (route, spec)
            assert "content-range" not in headers, (route, spec)
            # The size (30) must not leak. The body's random `request_id` may
            # spell "30" by chance, so it is left out of that check.
            said = json.loads(body)
            request_id = said.pop("request_id", None)
            assert request_id, body
            assert _BODY[1:3] not in body and "30" not in json.dumps(said), (
                route,
                spec,
            )
            assert said["error"] == json.loads(plain[2])["error"]


def test_a_guest_and_an_anonymous_caller_are_refused_before_a_range(world):
    team = world["team"]
    for route in world["routes"]:
        for spec in _RANGES:
            status, headers, _ = _send(
                team.port,
                "GET",
                route,
                cookie=world["cookies"]["gwen"],
                extra={"Range": spec},
            )
            assert status == 403 and "content-range" not in headers, (route, spec)
            status, headers, _ = _send(team.port, "GET", route, extra={"Range": spec})
            assert status == 401 and "content-range" not in headers, (route, spec)


def test_the_access_token_gates_a_range_in_single_user_mode(world):
    single = world["single"]
    for route in world["routes"]:
        for token in (None, "not-the-token"):
            for spec in _RANGES:
                status, headers, body = _send(
                    single.port, "GET", route, token=token, extra={"Range": spec}
                )
                assert status == 401, (route, token, spec)
                assert "content-range" not in headers
                assert _BODY[1:3] not in body
        status, headers, body = _send(
            single.port, "GET", route, token=single.token, extra={"Range": "bytes=-4"}
        )
        assert (status, body) == (206, _BODY[-4:])
        assert headers["accept-ranges"] == "bytes"


def test_a_ranged_read_of_a_share_needs_a_live_share_and_a_captured_artifact(
    tmp_path,
):
    _store, service, router, sid = _share_setup(tmp_path)
    view = json.loads(_drain(router.handle(_req(sid, "/api/view"))))
    sha = view["artifacts"][0]["sha256"]
    ranged = {"range": "bytes=0-3"}
    assert (
        router.handle(_req(sid, f"/api/artifacts/{sha}", headers=ranged))["status"]
        == 206
    )
    # A well-formed id the projection did not capture.
    absent = router.handle(_req(sid, f"/api/artifacts/{'0' * 64}", headers=ranged))
    assert absent["status"] == 404 and "Content-Range" not in absent["headers"]
    unknown = router.handle(
        _req("zzzzzzzzzzzzzzzzzzzzzzzzzz", f"/api/artifacts/{sha}", headers=ranged)
    )
    service.revoke(sid)
    revoked = router.handle(_req(sid, f"/api/artifacts/{sha}", headers=ranged))
    assert unknown["status"] == revoked["status"] == 404
    assert "Content-Range" not in revoked["headers"]
    assert _drain(unknown) == _drain(revoked)


def test_a_head_tells_a_caller_who_may_not_read_nothing(world):
    """HEAD states a size without the bytes, so it is a read too.

    At d4039923 the gateway had no HEAD at all (every caller got the
    stdlib's 501); R1-ART-24 runs a HEAD on these routes as the GET, with
    no body. Whatever HEAD is, a caller who may not read the resource gets
    no success, no size and no body: its HEAD says what its GET's refusal
    says, Content-Length included. The owner's HEAD states the range.
    """

    single, team = world["single"], world["team"]
    for route in world["routes"]:
        for port, credential in (
            (team.port, {"cookie": world["cookies"]["bob"]}),
            (team.port, {"cookie": world["cookies"]["gwen"]}),
            (team.port, {}),
            (single.port, {}),
            (single.port, {"token": "not-the-token"}),
        ):
            status, headers, body = _send(
                port, "HEAD", route, extra={"Range": "bytes=1-2"}, **credential
            )
            assert status >= 400, (route, credential, status)
            assert body == b""
            assert "content-range" not in headers
            assert "accept-ranges" not in headers
            refused = _send(
                port, "GET", route, extra={"Range": "bytes=1-2"}, **credential
            )
            assert status == refused[0], (route, credential)
            assert headers["content-length"] == str(len(refused[2]))
        for port, credential in (
            (team.port, {"cookie": world["cookies"]["alice"]}),
            (single.port, {"token": single.token}),
        ):
            status, headers, body = _send(
                port, "HEAD", route, extra={"Range": "bytes=1-2"}, **credential
            )
            assert (status, body) == (206, b""), (route, credential)
            assert headers["content-range"] == "bytes 1-2/30"
            assert headers["content-length"] == "2"
            assert headers["accept-ranges"] == "bytes"
