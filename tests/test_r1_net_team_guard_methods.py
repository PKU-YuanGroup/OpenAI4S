"""The team guard walk, widened to every method and to query-scoped reads.

R1-NET-7 sent one real GET to every routable path that names a session,
artifact, version, project, share or memory. Its own docstring said what it
left out: every other method, and the routes that carry their scope in the
query string. This walk covers both, over real sockets, with real ids that
one member (alice) owns and a second member (bob) cannot see:

* every id-addressed route of those six kinds, sent by bob with each of
  POST / PUT / PATCH / DELETE, is answered 403 or 404 -- never a success,
  and never a handler's own answer (a 400 about the body means the request
  reached a handler before the guard did). A memory write names its scope in
  ``?project_id=``, so it is sent once per scope bob could name;
* every routable GET, sent by bob with alice's ids and a search term in the
  query string, returns none of alice's content (a project name, an upload's
  file name, a memory's text, a session name -- markers that appear nowhere
  in the request), while alice's own reads do return each of them;
* every method, sent by alice, is not refused by the team guard alone: a 403
  or 404 that a single-user daemon on the same data does not give is listed
  in `_NOT_OWNERSHIP` with the code it must carry, or it is a defect. Her
  writes really run, so process starts and off-loopback connections are
  refused for the length of the walk, and each owned resource's own DELETE
  is asked last.

Found nothing at d4039923: every refusal a member meets is the guard's, and
the owner's only team-mode refusals are role (``admin_only``) and deployment
(``local_project_folders_only``) answers.
"""

from __future__ import annotations

import base64
import inspect
import json
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest

from openai4s.server import local_auth, response_capture
from tests.test_r1_net_team_guard_coverage import (
    _concrete,
    _routable,
    _scoped_routes,
)
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _post,
    _TeamDaemon,
)

_MARKERS = {
    "project": "proj-marker-q7f3a",
    "file": "figure-marker-q7f3a.pdf",
    "memory": "memory-marker-q7f3a",
    "title": "title-marker-q7f3a",
}


def _send(port: int, method: str, path: str, *, cookie=None, token=None, body=None):
    payload = b"" if body is None else json.dumps(body).encode("utf-8")
    lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    if cookie is not None:
        lines.append(f"Cookie: {cookie}")
    if token is not None:
        lines.append(f"{local_auth.TOKEN_HEADER}: {token}")
    lines.append("Connection: close")
    if body is not None:
        lines += ["Content-Type: application/json", f"Content-Length: {len(payload)}"]
    conn = socket.create_connection(("127.0.0.1", port), timeout=30)
    try:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + payload)
        chunks: list[bytes] = []
        while True:
            block = conn.recv(65536)
            if not block:
                break
            chunks.append(block)
    finally:
        conn.close()
    raw = b"".join(chunks)
    head, _, rest = raw.partition(b"\r\n\r\n")
    return int(head.split(b"\r\n", 1)[0].split(b" ")[1]), rest


def _answer(status: int, body: bytes) -> tuple[int, object]:
    """A response without its per-request correlation id."""

    try:
        value = json.loads(body)
    except ValueError:
        return status, body
    if isinstance(value, dict):
        value.pop("request_id", None)
    return status, value


@pytest.fixture()
def world(tmp_path: Path, monkeypatch):
    # Belt and braces: nothing this walk sends may start a package build.
    from openai4s.kernel.env_provision import DAEMON_BUILDS_ENV

    monkeypatch.setenv(DAEMON_BUILDS_ENV, "off")
    team = _TeamDaemon(tmp_path)
    single = None
    try:
        team.seed_user("root", "fake-pw-r", role="admin")
        alice_user = team.seed_user("alice", "fake-pw-a")
        team.seed_user("bob", "fake-pw-b")
        store = team.store
        project = store.create_project(
            name=_MARKERS["project"], description="", context=""
        )
        pid = str(project["project_id"] if isinstance(project, dict) else project)
        # alice is a member of her project, not only a participant in it:
        # changing a project is membership (`may_administer_project`).
        store.governance.set_member(pid, alice_user["id"])
        alice = _login(team, "alice", "fake-pw-a")
        bob = _login(team, "bob", "fake-pw-b")
        status, raw = _post(
            team.port,
            "/api/v1/frames",
            {"project_id": pid, "title": _MARKERS["title"]},
            cookie=alice,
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
                "filename": _MARKERS["file"],
                "content_type": "application/pdf",
                "content_base64": base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode(),
            },
            cookie=alice,
        )
        assert status == 200, raw[:300]
        store.update_frame(fid, name=_MARKERS["title"])
        uploaded = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        aid = str(uploaded.get("artifact_id") or uploaded.get("id"))
        vid = str(store.get_artifact(aid)["latest_version_id"])
        store.begin_share_publish(
            share_id="share-alice",
            root_frame_id=fid,
            title="alice's",
            pending_snapshot_id="snapshot-alice",
        )
        memory = store.add_memory(
            content=_MARKERS["memory"], block="general", project_id=pid
        )
        status, raw = _send(
            team.port,
            "PUT",
            f"/api/v1/session-pins/{quote(fid)}",
            cookie=alice,
            body={},
        )
        assert status == 200, raw[:300]
        # A project bob takes part in (he owns a session there).
        own = store.create_project(name="bob-proj", description="", context="")
        own_pid = str(own["project_id"] if isinstance(own, dict) else own)
        status, raw = _post(
            team.port, "/api/v1/frames", {"project_id": own_pid}, cookie=bob
        )
        assert status == 200, raw[:300]
        # The same data, served without team mode: what a route answers
        # when no team guard applies.
        single = _TeamDaemon(tmp_path, team_mode=False)
        yield {
            "team": team,
            "single": single,
            "store": store,
            "alice": alice,
            "bob": bob,
            "ids": {
                "session": fid,
                "artifact": aid,
                "version": vid,
                "project": pid,
                "share": "share-alice",
                "memory": str(memory["memory_id"]),
                "own_project": own_pid,
            },
        }
    finally:
        if single is not None:
            single.close()
        team.close()


#: Writes a member may send with another member's id because they act on
#: the caller's own state only, and why. Each is checked below to leave the
#: owner's state alone and to answer exactly as it does for an unknown id.
_CALLER_OWN = {
    ("DELETE", "/session-pins/([^/]+)"): (
        "removes the id from the caller's own pin list; a pin of a session "
        "that has since become invisible must stay removable"
    ),
}


def _scopes(kind: str, ids: dict[str, str]) -> list[str]:
    """The query strings a write is sent with.

    A memory write states its scope in ``?project_id=`` and answers 400
    without one, before any lookup -- so it is sent once per scope a member
    could name: the owner's project, the two instance-wide tiers, and a
    project the member does take part in.
    """
    if kind != "memory":
        return [""]
    return [
        "?" + urlencode({"project_id": scope})
        for scope in (ids["project"], "global", "all", ids["own_project"])
    ]


def test_every_write_method_on_a_team_owned_id_refuses_a_second_member(world):
    team, ids, store = world["team"], world["ids"], world["store"]
    reached: list[str] = []
    exempt_seen: set[tuple[str, str]] = set()
    for route, path, kind, index in _scoped_routes():
        url = "/api/v1" + _concrete(path, kind, index, ids)
        for method in response_capture.PROBE_METHODS:
            if method == "GET":
                continue  # R1-NET-7's walk
            if (method, route) in _CALLER_OWN:
                exempt_seen.add((method, route))
                unknown = "/api/v1" + path
                assert _answer(
                    *_send(team.port, method, url, cookie=world["bob"], body={})
                ) == _answer(
                    *_send(team.port, method, unknown, cookie=world["bob"], body={})
                )
                continue
            # A memory edit checks its body before its lookup ("nothing to
            # update"), so it is sent one that would change the row.
            sent = {"content": "bob-was-here"} if kind == "memory" else {}
            for query in _scopes(kind, ids):
                status, body = _send(
                    team.port, method, url + query, cookie=world["bob"], body=sent
                )
                if status not in (403, 404):
                    reached.append(
                        f"{method} {url}{query} ({route}): {status} {body[:160]!r}"
                    )
    assert exempt_seen == set(_CALLER_OWN)
    assert not reached, "a second member's write reached past the guard:\n" + (
        "\n".join(reached)
    )
    # Nothing bob sent changed alice's things.
    assert store.get_frame(ids["session"]) is not None
    assert store.get_artifact(ids["artifact"]) is not None
    assert store.get_share("share-alice") is not None
    assert _MARKERS["memory"] in json.dumps(store.list_memories(ids["project"]))
    status, body = _send(
        team.port, "GET", "/api/v1/session-pins", cookie=world["alice"]
    )
    assert ids["session"] in body.decode(), body[:300]


def test_a_query_scoped_read_returns_none_of_another_members_content(world):
    team, ids = world["team"], world["ids"]
    query = urlencode(
        {
            "project_id": ids["project"],
            "frame_id": ids["session"],
            "root_frame_id": ids["session"],
            "artifact_id": ids["artifact"],
            "version_id": ids["version"],
            # A search term every marker contains, though no marker is it.
            "q": "marker-q7f3a",
        }
    )
    # The markers are alice's to see: the walk would prove nothing if her
    # own reads did not return them somewhere.
    seen_by_owner: dict[str, list[str]] = {}
    leaks: list[str] = []
    for route, path in _routable():
        url = f"/api/v1{path}?{query}"
        status, body = _send(team.port, "GET", url, cookie=world["bob"])
        text = body.decode("utf-8", "replace")
        found = sorted(name for name, marker in _MARKERS.items() if marker in text)
        if found:
            leaks.append(f"GET {url} ({route}): {status} carries {found}")
        _status, own = _send(team.port, "GET", url, cookie=world["alice"])
        own_text = own.decode("utf-8", "replace")
        for name, marker in _MARKERS.items():
            if marker in own_text:
                seen_by_owner.setdefault(name, []).append(route)
    assert set(seen_by_owner) == set(_MARKERS), seen_by_owner
    assert not leaks, "a second member reads another member's content:\n" + (
        "\n".join(leaks)
    )


@pytest.fixture()
def no_spawn_no_egress(monkeypatch):
    """Refuse, and record, any process start or off-loopback connection.

    The owner's writes really run their handlers. Sent with an empty body
    almost all of them stop at validation, but a few would start a kernel or
    call the model; this walk must do neither.
    """

    attempts: list[str] = []

    def refuse_spawn(self, args, *a, **kw):
        attempts.append(f"spawn {args!r}"[:200])
        raise OSError("process start refused by this walk")

    real_connect = socket.socket.connect

    def loopback_only(self, address):
        host = address[0] if isinstance(address, tuple) else None
        if host is not None and host not in ("127.0.0.1", "::1", "localhost"):
            attempts.append(f"connect {address!r}")
            raise OSError("off-loopback connection refused by this walk")
        return real_connect(self, address)

    real_getaddrinfo = socket.getaddrinfo

    def loopback_names(host, *a, **kw):
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            attempts.append(f"resolve {host!r}")
            raise socket.gaierror("name resolution refused by this walk")
        return real_getaddrinfo(host, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", refuse_spawn)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "getaddrinfo", loopback_names)
    return attempts


def _owner_order(item: tuple[str, str, str, int]) -> tuple[int, int, str]:
    """Deepest paths first and the owned resources' own DELETEs last.

    A DELETE of ``/frames/{id}`` takes every ``/frames/{id}/...`` route
    with it, so each sub-resource is asked before the thing it hangs off.
    """

    route, path, kind, _index = item
    last = ("memory", "share", "artifact", "version", "session", "project")
    return (-path.count("/"), last.index(kind), route)


#: Owner requests a team daemon refuses for a reason other than whose
#: resource it is, with the refusal's code. The walk checks the code, so an
#: ownership refusal cannot hide behind one of these.
_NOT_OWNERSHIP = {
    ("POST", "/frames/([^/]+)/kernel/install"): (
        "admin_only",
        "installing into the shared kernel environment is an instance-wide "
        "change (team_policy, M4)",
    ),
    ("POST", "/sessions/([^/]+)/compute"): (
        "admin_only",
        "cluster placement uses the daemon's own identity and credentials",
    ),
    **{
        (method, route): (
            "local_project_folders_only",
            "a team daemon serves no project folder to anyone, the admin "
            "included (docs/webapp-api.md); a single-user daemon behind a "
            "trusted proxy answers the same",
        )
        for method, route in (
            ("GET", "/projects/([^/]+)/file"),
            ("GET", "/projects/([^/]+)/files"),
            ("GET", "/projects/([^/]+)/history"),
            ("GET", "/projects/([^/]+)/history/([^/]+)"),
            ("GET", "/projects/([^/]+)/history/([^/]+)/file"),
            ("POST", "/projects/([^/]+)/history"),
        )
    },
}


# R2-22: this walk refuses every process start and off-loopback connection
# (`no_spawn_no_egress`), so a handler that would probe an interpreter, run the
# sandbox self-test or start a kernel answers down its failure path instead.
# Those answers are this test's, not the routes': the recorder is paused so
# none of them is frozen into docs/response-schemas.json as a contract.
@pytest.mark.stubbed_backend
def test_the_owner_is_not_refused_by_the_guard_alone(no_spawn_no_egress, world):
    """Every method, by the owner: a 403 or 404 a single-user daemon on the
    same data does not give is the team guard's alone -- a defect unless it
    is in `_NOT_OWNERSHIP` with the code it must carry."""

    team, single, ids = world["team"], world["single"], world["ids"]
    guard_refusals: list[str] = []
    not_ownership_seen: set[tuple[str, str]] = set()
    asked: set[tuple[str, str]] = set()
    scoped = sorted(_scoped_routes(), key=_owner_order)
    for method in response_capture.PROBE_METHODS:  # GET first: it changes nothing
        for route, path, kind, index in scoped:
            url = "/api/v1" + _concrete(path, kind, index, ids)
            if kind == "memory":
                url += "?" + urlencode({"project_id": ids["project"]})
            if (method, url) in asked:
                # Two inventory entries can name one path; asking twice would
                # meet the first request's DELETE, not the guard.
                continue
            asked.add((method, url))
            sent = (
                None
                if method == "GET"
                else ({"content": "alice-edit"} if kind == "memory" else {})
            )
            status, body = _send(
                team.port, method, url, cookie=world["alice"], body=sent
            )
            if status not in (403, 404):
                continue
            alone, alone_body = _send(
                single.port, method, url, token=single.token, body=sent
            )
            if alone == status:
                continue
            expected = _NOT_OWNERSHIP.get((method, route))
            if expected is not None and _answer(status, body)[1].get("code") == (
                expected[0]
            ):
                not_ownership_seen.add((method, route))
                continue
            guard_refusals.append(
                f"{method} {url} ({route}): owner {status} {body[:120]!r}, "
                f"single-user {alone} {alone_body[:120]!r}"
            )
    assert len(asked) > 300
    assert not guard_refusals, "the team guard alone refuses the owner:\n" + (
        "\n".join(guard_refusals)
    )
    assert not_ownership_seen == set(_NOT_OWNERSHIP)


def test_a_walk_that_refuses_process_starts_publishes_no_response_shape():
    """R2-22: every test here that takes `no_spawn_no_egress` pauses the recorder.

    Without the marker the owner walk's answers -- given with every process
    start refused -- were recorded as the routes' own (twelve refused starts
    on the machine that found this: interpreter probes, the sandbox self-test,
    a kernel).
    """

    refusing = [
        fn
        for name, fn in vars(sys.modules[__name__]).items()
        if name.startswith("test_")
        and callable(fn)
        and "no_spawn_no_egress" in inspect.signature(fn).parameters
    ]
    assert refusing, "the fixture is unused: retire this check with it"
    for fn in refusing:
        marks = {mark.name for mark in getattr(fn, "pytestmark", [])}
        assert "stubbed_backend" in marks, fn.__name__
