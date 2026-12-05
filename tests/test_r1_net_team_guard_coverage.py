"""R1-NET-7: every routable GET that names a team-owned resource is guarded, and only guarded.

R1-NET-2 and R1-ART-6 were the same defect found twice: in team mode the
gateway's path-based scope guard read `versions` in
`/artifacts/versions/{id}/page-preview` as an artifact id, found none, and
answered 404 to every caller -- the session's owner and an administrator
included -- before the route's own guard ran. Each was fixed and tested on
its own; nothing would have caught the next route of that shape.

This test walks the inventory the contract capture walks
(`contract.http_routes()`, concretised by `response_capture.concrete_path`,
skipping only what `response_capture.unroutable` says cannot be driven) and,
for every route whose path names a session, an artifact, a version, a
project, a share or a memory, sends a real GET over a socket, with real ids
owned by one member:

* a second member, who cannot see that session or project, gets 403 or 404;
* the owner does not get a 404 that the guard alone caused: if the owner's
  answer is 404, the same request to a single-user daemon on the same data
  must be a 404 as well (the route itself refusing, e.g. a POST-only route
  or an unknown sub-id), not a success the team guard took away.

Shares and memories have no id-addressed GET today (their id routes are
PUT/DELETE and PATCH/DELETE/POST), so for them every caller gets the
dispatcher's own 404; a GET added later is checked like the rest. Routes
that carry their scope in the query string (``/memory?project_id=``) or name
no id (lists), and every method other than GET, are walked by
``tests/test_r1_net_team_guard_methods.py``.

Every route that addresses some other id is in `_OTHER_IDS` with the reason
it is not one of those six; a new id-addressed prefix fails here until
someone decides which list it belongs on. A route of one of the six kinds
that cannot be driven generically would go in `_EXEMPT` with its reason;
it is empty because none needed it.
"""

from __future__ import annotations

import base64
import json
import socket
from pathlib import Path
from urllib.parse import quote

import pytest

from openai4s.server import contract, response_capture
from openai4s.server.artifacts import VECTOR_TWIN_SUFFIX
from openai4s.storage.artifacts import PAGE_PREVIEW_SUFFIX
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _post,
    _TeamDaemon,
)

#: Kind of the first id a concrete path names, by the segments before it.
_KINDS = (
    (("artifacts", "versions"), "version"),
    (("artifacts",), "artifact"),
    (("frames",), "session"),
    (("sessions",), "session"),
    # A per-user pin of a session; the id is a session id.
    (("session-pins",), "session"),
    (("projects",), "project"),
    (("team", "projects"), "project"),
    (("shares",), "share"),
    (("memory",), "memory"),
)

#: Id-addressed prefixes that are not a session, artifact, version, project,
#: share or memory -- and why. A new prefix fails `test_every_id_route_is_decided`
#: until it is added here or to `_KINDS`.
_OTHER_IDS = {
    "/agents/": "a built-in or saved specialist, instance-wide",
    "/annotations/": (
        "a session's pin, guarded by _team_guard_owned_resource "
        "(tests/test_team_isolation_hardening.py); not one of the six kinds"
    ),
    "/compute/jobs/": "a daemon-level job; admin-only surface (team_policy)",
    "/compute/providers/": "a BYOC provider, instance config",
    "/compute/remote/": "a remote compute host, instance config",
    "/connectors/": "an MCP connector, instance config",
    "/connectors/science-sources/": "a science connector, instance config",
    "/credentials/": "a stored credential, instance config",
    "/folders/": (
        "a project folder, guarded by _team_guard_owned_resource; "
        "not one of the six kinds"
    ),
    "/mhs-lab/devices/": "a simulated lab device, instance-wide",
    "/model-profiles/": "a saved model profile, instance config",
    "/network/grants/": "a process-wide network grant, instance config (R1-NET-5)",
    "/notes/": (
        "a project note, guarded by _team_guard_owned_resource; "
        "not one of the six kinds"
    ),
    "/object-storage/exports/": "an object-storage export, instance config",
    "/orchestration/jobs/": (
        "a cluster workload; its handler scopes it to the member who "
        "submitted it (orchestration_routes)"
    ),
    "/permissions/": (
        "a permission rule; DELETE checks the rule's own scope, and there "
        "is no GET by id"
    ),
    "/skills/": "a Skill name, instance-wide catalog",
    "/skills/catalog/": "a Skill name, instance-wide catalog",
    "/specialists/": "a specialist name, instance-wide",
    "/team/invites/": "an invite, administrator's",
    "/team/users/": "a user account, administrator's",
}

#: Routes of the six kinds that cannot be driven generically, with the
#: reason. Empty: every one of them could be.
_EXEMPT: dict[str, str] = {}


def _routable() -> list[tuple[str, str]]:
    return [
        (route, response_capture.concrete_path(route))
        for route in sorted(contract.http_routes())
        if not response_capture.unroutable(route)
    ]


def _addresses_an_id(route: str, path: str) -> bool:
    return route.replace("\\", "") != path


def _kind(path: str) -> tuple[str, int] | None:
    """The kind of the first id ``path`` names, and that segment's index."""

    parts = path.split("/")[1:]
    for head, kind in _KINDS:
        n = len(head)
        if tuple(parts[:n]) == head and len(parts) > n:
            return kind, n
    return None


def _prefix(path: str) -> str:
    """The literal head of an id-addressed path (``/compute/jobs/``)."""

    parts = path.split("/")[1:]
    head: list[str] = []
    for part in parts:
        if part in ("probe-id", "1") or part.startswith("probe"):
            break
        head.append(part)
    return "/" + "/".join(head) + "/"


def _scoped_routes() -> list[tuple[str, str, str, int]]:
    scoped = []
    for route, path in _routable():
        if not _addresses_an_id(route, path):
            continue
        found = _kind(path)
        if found is not None and route not in _EXEMPT:
            scoped.append((route, path, found[0], found[1]))
    return scoped


def test_every_id_route_is_decided():
    undecided = sorted(
        route
        for route, path in _routable()
        if _addresses_an_id(route, path)
        and _kind(path) is None
        and _prefix(path) not in _OTHER_IDS
    )
    assert not undecided, (
        "an id-addressed route is neither one of the guarded kinds nor listed "
        f"in _OTHER_IDS with a reason: {undecided}"
    )
    # Neither list keeps an entry nothing matches any more.
    known = {route for route, _path in _routable()}
    assert set(_EXEMPT) <= known
    used = {
        _prefix(path)
        for route, path in _routable()
        if _addresses_an_id(route, path) and _kind(path) is None
    }
    assert set(_OTHER_IDS) <= used, sorted(set(_OTHER_IDS) - used)


def _status(port: int, path: str, *, cookie=None, token=None) -> int:
    from openai4s.server import local_auth

    lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    if cookie is not None:
        lines.append(f"Cookie: {cookie}")
    if token is not None:
        lines.append(f"{local_auth.TOKEN_HEADER}: {token}")
    lines.append("Connection: close")
    conn = socket.create_connection(("127.0.0.1", port), timeout=20)
    try:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        head = b""
        while b"\r\n" not in head:
            block = conn.recv(4096)
            if not block:
                break
            head += block
    finally:
        conn.close()
    return int(head.split(b"\r\n", 1)[0].split(b" ")[1])


@pytest.fixture()
def world(tmp_path: Path):
    team = _TeamDaemon(tmp_path)
    single = None
    try:
        team.seed_user("root", "fake-pw-r", role="admin")
        team.seed_user("alice", "fake-pw-a")
        team.seed_user("bob", "fake-pw-b")
        store = team.store
        project = store.create_project(name="alice-proj", description="", context="")
        pid = str(project["project_id"] if isinstance(project, dict) else project)
        alice = _login(team, "alice", "fake-pw-a")
        bob = _login(team, "bob", "fake-pw-b")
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
                "filename": "figure.pdf",
                "content_type": "application/pdf",
                "content_base64": base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode(),
            },
            cookie=alice,
        )
        assert status == 200, raw[:300]
        uploaded = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        aid = str(uploaded.get("artifact_id") or uploaded.get("id"))
        vid = str(store.get_artifact(aid)["latest_version_id"])
        # The version's page preview (H-90) and vector twin (G-101), so the
        # version-addressed routes have something to serve (R1-NET-2).
        snapshot = store.version_meta(vid)["snapshot_path"]
        Path(snapshot + PAGE_PREVIEW_SUFFIX).write_bytes(
            b"\x89PNG\r\n\x1a\n" + bytes(24)
        )
        Path(snapshot + VECTOR_TWIN_SUFFIX).write_bytes(b"%PDF-1.4\n%%EOF\n")
        store.begin_share_publish(
            share_id="share-alice",
            root_frame_id=fid,
            title="alice's",
            pending_snapshot_id="snapshot-alice",
        )
        memory = store.add_memory(content="alice", block="general", project_id=pid)
        # The same data, served without team mode: what the route itself
        # answers when no team guard applies.
        single = _TeamDaemon(tmp_path, team_mode=False)
        yield {
            "team": team,
            "single": single,
            "alice": alice,
            "bob": bob,
            "ids": {
                "session": fid,
                "artifact": aid,
                "version": vid,
                "project": pid,
                "share": "share-alice",
                "memory": str(memory["memory_id"]),
            },
        }
    finally:
        if single is not None:
            single.close()
        team.close()


def _concrete(path: str, kind: str, index: int, ids: dict[str, str]) -> str:
    parts = path.split("/")[1:]
    parts[index] = quote(ids[kind], safe="")
    # A version named after its artifact (`/artifacts/{a}/versions/{v}/...`).
    for i in range(index + 1, len(parts) - 1):
        if parts[i] == "versions" and parts[i + 1] == "probe-id":
            parts[i + 1] = quote(ids["version"], safe="")
    return "/" + "/".join(parts)


def test_a_member_is_refused_and_the_owner_is_not_refused_by_the_guard_alone(world):
    scoped = _scoped_routes()
    kinds = {kind for _route, _path, kind, _i in scoped}
    # The walk really reaches every kind it promises.
    assert kinds == {"session", "artifact", "version", "project", "share", "memory"}
    team, single = world["team"], world["single"]
    leaks: list[str] = []
    guard_404s: list[str] = []
    for route, path, kind, index in scoped:
        url = "/api/v1" + _concrete(path, kind, index, world["ids"])
        other = _status(team.port, url, cookie=world["bob"])
        if other not in (403, 404):
            leaks.append(f"{route} -> {url}: member got {other}")
        owner = _status(team.port, url, cookie=world["alice"])
        if owner == 404:
            alone = _status(single.port, url, token=single.token)
            if alone != 404:
                guard_404s.append(f"{route} -> {url}: owner 404, single-user {alone}")
    assert not leaks, "a second member reads another member's resource:\n" + "\n".join(
        leaks
    )
    assert not guard_404s, "the team guard alone answers the owner 404:\n" + "\n".join(
        guard_404s
    )
