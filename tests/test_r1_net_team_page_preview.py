"""R1-NET-2: in team mode a PDF figure's page preview (H-90) reaches its owner.

`GET /artifacts/versions/{version_id}/page-preview` sits under the
`/artifacts/` prefix, so the gateway's path-based team scope guard reads
`versions` as an artifact id, finds none, and answered 404 "artifact not
found" for every caller -- the session's owner and an administrator
included -- before the route's own byte guard (`_team_guard_served_artifact`,
which resolves the version's session) ever ran. The card in the file
library therefore never showed the page in team mode. The figure's vector
twin (G-101, `.../vector`) sat behind the same line and failed the same way.

Pinned here, for both routes: the owner and an administrator get the bytes;
another member gets the same 404 as for an unknown version, so neither route
is an existence oracle.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from openai4s.server.artifacts import VECTOR_TWIN_SUFFIX
from openai4s.storage.artifacts import PAGE_PREVIEW_SUFFIX
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _get,
    _login,
    _post,
    _TeamDaemon,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
_TWIN = b"%PDF-1.4\n% vector twin\n%%EOF\n"


@pytest.fixture()
def daemon(tmp_path: Path):
    node = _TeamDaemon(tmp_path)
    node.seed_user("root", "fake-pw-r", role="admin")
    node.seed_user("alice", "fake-pw-a")
    node.seed_user("bob", "fake-pw-b")
    node.store.create_project(name="proj-one", description="", context="")
    try:
        yield node
    finally:
        node.close()


def _body(raw: bytes) -> dict:
    return json.loads(raw.split(b"\r\n\r\n", 1)[1].decode("utf-8"))


def _shape(raw: bytes) -> dict:
    body = _body(raw)
    body.pop("request_id", None)
    return body


@pytest.mark.parametrize(
    "suffix, name, data",
    [
        ("page-preview", PAGE_PREVIEW_SUFFIX, _PNG),
        ("vector", VECTOR_TWIN_SUFFIX, _TWIN),
    ],
    ids=["page-preview", "vector"],
)
def test_the_owner_and_an_admin_get_the_version_bytes_and_others_do_not(
    daemon, suffix, name, data
):
    pid = str(daemon.store.list_projects()[0]["project_id"])
    alice = _login(daemon, "alice", "fake-pw-a")
    bob = _login(daemon, "bob", "fake-pw-b")
    root = _login(daemon, "root", "fake-pw-r")
    status, raw = _post(
        daemon.port, "/api/v1/frames", {"project_id": pid}, cookie=alice
    )
    assert status == 200, raw[:300]
    fid = str(_body(raw).get("frame_id") or _body(raw).get("id"))
    status, raw = _post(
        daemon.port,
        "/api/v1/uploads",
        {
            "frame_id": fid,
            "project_id": pid,
            "filename": "volcano.pdf",
            "content_type": "application/pdf",
            "content_base64": base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode("ascii"),
        },
        cookie=alice,
    )
    assert status == 200, raw[:300]
    artifact_id = _body(raw).get("artifact_id") or _body(raw).get("id")
    version_id = daemon.store.get_artifact(artifact_id)["latest_version_id"]
    snapshot = daemon.store.version_meta(version_id)["snapshot_path"]
    Path(snapshot + name).write_bytes(data)

    route = f"/api/v1/artifacts/versions/{quote(version_id, safe='')}/{suffix}"
    for who, cookie in (("owner", alice), ("admin", root)):
        status, raw = _get(daemon.port, route, cookie=cookie)
        assert status == 200, (who, raw[-300:])
        assert raw.endswith(data), who

    unknown = f"/api/v1/artifacts/versions/v-does-not-exist/{suffix}"
    status, raw = _get(daemon.port, route, cookie=bob)
    assert status == 404 and data not in raw
    hidden = _shape(raw)
    status, raw = _get(daemon.port, unknown, cookie=bob)
    assert status == 404 and _shape(raw) == hidden
