"""R1-ART-6: in team mode a version's page preview and vector twin reach their owner.

`GET /artifacts/versions/{id}/page-preview` (H-90) and `/vector` (G-101,
widened to every saved raster figure by H-21) each check the caller against
the version's session themselves (`_team_guard_served_artifact`). But the
path-based team guard in front of them read `versions` as an Artifact id,
found none, and let only a bare `versions/{id}` through, so in team mode
both answered 404 to everyone, the owner and the admin included: a PDF card
never showed its page and a figure's PDF could not be downloaded. Another
member must still get 404, exactly as for an unknown version.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from openai4s.storage.artifacts import PAGE_PREVIEW_SUFFIX
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _get,
    _login,
    _TeamDaemon,
)
from tests.test_team_isolation_hardening import _create_session, _pid

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_PDF = b"%PDF-1.4\n% a figure\n%%EOF\n"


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


def _pdf_version_with_extras(daemon, root_frame_id: str) -> str:
    """A PDF version whose snapshot has a page preview and a vector twin."""

    versions = Path(daemon.cfg.data_dir) / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    snapshot = versions / "v-figure.png"
    snapshot.write_bytes(_PNG)
    Path(str(snapshot) + PAGE_PREVIEW_SUFFIX).write_bytes(_PNG)
    Path(str(snapshot) + ".vector.pdf").write_bytes(_PDF)
    record = daemon.store.save_artifact(
        path=str(snapshot),
        filename="figure.png",
        content_type="image/png",
        size_bytes=len(_PNG),
        checksum=hashlib.sha256(_PNG).hexdigest(),
        root_frame_id=root_frame_id,
        project_id=_pid(daemon),
        snapshot_path=str(snapshot),
    )
    return str(record.get("version_id") or record.get("latest_version_id"))


@pytest.mark.parametrize(
    "suffix,body", [("page-preview", _PNG), ("vector", _PDF)], ids=["preview", "twin"]
)
def test_the_owner_gets_a_version_extra_and_another_member_does_not(
    daemon, suffix, body
):
    alice = _login(daemon, "alice", "fake-pw-a")
    bob = _login(daemon, "bob", "fake-pw-b")
    root = _login(daemon, "root", "fake-pw-r")
    version_id = _pdf_version_with_extras(daemon, _create_session(daemon, alice))
    route = f"/api/v1/artifacts/versions/{quote(version_id, safe='')}/{suffix}"

    status, raw = _get(daemon.port, route, cookie=alice)
    assert status == 200, raw.split(b"\r\n\r\n", 1)[-1][:300]
    assert raw.endswith(body)

    status, raw = _get(daemon.port, route, cookie=root)
    assert status == 200, raw.split(b"\r\n\r\n", 1)[-1][:300]

    status, raw = _get(daemon.port, route, cookie=bob)
    assert status == 404, raw[:300]
    assert not raw.endswith(body)
    unknown = f"/api/v1/artifacts/versions/v-does-not-exist/{suffix}"
    unknown_status, other = _get(daemon.port, unknown, cookie=bob)
    assert unknown_status == 404
    # Not an existence oracle: a foreign version reads like an unknown one.
    assert _without_request_id(raw) == _without_request_id(other)


def _without_request_id(raw: bytes) -> dict:
    document = json.loads(raw.split(b"\r\n\r\n", 1)[1].decode("utf-8"))
    document.pop("request_id", None)
    return document
