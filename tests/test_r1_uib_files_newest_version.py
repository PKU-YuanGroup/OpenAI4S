"""R1-UIB-11: the session listing says when each file's current version was saved.

"Newest first" in the Files panel sorted by ``created_at``, which is when the
Artifact was first made: a file rewritten a minute ago stayed below one made
after its first draft. ``GET /frames/{id}/artifacts`` rows now carry
``version_created_at`` (the current version's save time), which the panel
sorts by.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _get(cfg, runner, path):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-r1-uib-11"
    sent: dict = {}
    handler._send = lambda code, body, ctype, extra=None, security=None: sent.update(
        code=code, body=body
    )
    handler.command = "GET"
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
    }
    handler._route("GET")
    return sent["code"], json.loads(sent["body"].decode("utf-8"))


@pytest.fixture
def server(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        yield cfg, runner
    finally:
        runner.close()


def _save(store, frame, pid, workspace, name, payload, artifact_id=None):
    path = workspace / name
    path.write_bytes(payload)
    return store.save_artifact(
        path=str(path),
        filename=name,
        content_type="text/csv",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        root_frame_id=frame,
        project_id=pid,
        artifact_id=artifact_id,
    )


def _pin_times(store, version_id, artifact_id, ms, *, first=False):
    """Fix one version's save time (and the Artifact's own, for a first draft)."""
    with store._lock:
        store._conn.execute(
            "UPDATE artifact_versions SET created_at=? WHERE version_id=?",
            (ms, version_id),
        )
        if first:
            store._conn.execute(
                "UPDATE artifacts SET created_at=? WHERE artifact_id=?",
                (ms, artifact_id),
            )
        store._conn.commit()


def test_the_session_listing_says_when_the_current_version_was_saved(server):
    cfg, runner = server
    store = runner.store
    store.create_project(name="r1uib11", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "r1uib11"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)

    # A made first, B second, then A rewritten.
    a1 = _save(store, frame, pid, workspace, "order_a.csv", b"x\n1\n")
    _pin_times(store, a1["version_id"], a1["artifact_id"], 1_000, first=True)
    b1 = _save(store, frame, pid, workspace, "order_b.csv", b"x\n2\n")
    _pin_times(store, b1["version_id"], b1["artifact_id"], 2_000, first=True)
    a2 = _save(
        store,
        frame,
        pid,
        workspace,
        "order_a.csv",
        b"x\n1\n3\n",
        artifact_id=a1["artifact_id"],
    )
    assert a2["artifact_id"] == a1["artifact_id"]
    _pin_times(store, a2["version_id"], a2["artifact_id"], 3_000)

    status, body = _get(cfg, runner, f"/frames/{frame}/artifacts")
    assert status == 200, body
    rows = {row["filename"]: row for row in body}
    a, b = rows["order_a.csv"], rows["order_b.csv"]
    # `created_at` is still when each file was first made ...
    assert (a["created_at"], b["created_at"]) == (
        "1970-01-01T00:00:01.000Z",
        "1970-01-01T00:00:02.000Z",
    )
    # ... and the new field is when its current version was saved.
    assert a["version_id"] == a2["version_id"]
    assert a["version_created_at"] == "1970-01-01T00:00:03.000Z"
    assert b["version_created_at"] == "1970-01-01T00:00:02.000Z"


def test_a_restored_draft_reports_its_own_save_time(server):
    """The current version, not the newest one: a restored first draft."""
    cfg, runner = server
    store = runner.store
    store.create_project(name="r1uib11r", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "r1uib11r"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)
    first = _save(store, frame, pid, workspace, "fig.csv", b"one")
    _pin_times(store, first["version_id"], first["artifact_id"], 5_000, first=True)
    second = _save(
        store,
        frame,
        pid,
        workspace,
        "fig.csv",
        b"two",
        artifact_id=first["artifact_id"],
    )
    _pin_times(store, second["version_id"], second["artifact_id"], 9_000)
    with store._lock:
        store._conn.execute(
            "UPDATE artifacts SET latest_version_id=? WHERE artifact_id=?",
            (first["version_id"], first["artifact_id"]),
        )
        store._conn.commit()

    status, body = _get(cfg, runner, f"/frames/{frame}/artifacts")
    assert status == 200, body
    assert body[0]["version_id"] == first["version_id"]
    assert body[0]["version_created_at"] == "1970-01-01T00:00:05.000Z"
