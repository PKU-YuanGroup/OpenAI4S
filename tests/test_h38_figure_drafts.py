"""H-38: one figure redrawn over several Cells is one Artifact with drafts.

A run produced three similar figures with no draft marks, so which one was
the deliverable had to be guessed from the name. A redraw of the same figure
is a new version of the same Artifact (H-16 names it stably); each capture
record carries ``version_number`` (which draft it saved) and the session
listing carries ``version_count`` and the current ``version_number``, so a
step can say "draft 2 of 3" or "final".
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.artifacts import ArtifactManager


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _get(cfg, runner, path):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-h38"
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


def test_each_draft_is_numbered_and_the_listing_names_the_current_one(server):
    cfg, runner = server
    store = runner.store
    store.create_project(name="h38", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "h38"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda frame_id: workspace,
        broadcast=lambda frame_id, event: None,
        guess_content_type=lambda name: "image/png",
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    session = SimpleNamespace(root_frame_id=frame, project_id=pid, workspace=workspace)
    figure = workspace / "auto_figures" / "Growth_curve.png"
    figure.parent.mkdir()
    table = workspace / "summary.csv"
    table.write_bytes(b"a\n1\n")

    drafts = []
    for cell, payload in enumerate((b"draft one", b"draft two", b"draft three"), 1):
        figure.write_bytes(payload)
        drafts.append(
            manager.register_file(session, figure, f"cell-{cell}", lambda e: None)
        )
    manager.register_file(session, table, "cell-1", lambda e: None)

    assert len({d["artifact_id"] for d in drafts}) == 1
    assert [d["version_number"] for d in drafts] == [1, 2, 3]

    status, body = _get(cfg, runner, f"/frames/{frame}/artifacts")
    assert status == 200, body
    rows = {row["filename"]: row for row in body}
    fig = rows["auto_figures/Growth_curve.png"]
    assert (fig["version_count"], fig["version_number"]) == (3, 3)
    assert fig["version_id"] == drafts[-1]["version_id"]
    assert (
        rows["summary.csv"]["version_count"],
        rows["summary.csv"]["version_number"],
    ) == (1, 1)


def test_a_restored_draft_is_the_current_one(server):
    cfg, runner = server
    store = runner.store
    store.create_project(name="h38r", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "h38r"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)
    path = workspace / "fig.png"
    saved = []
    for payload in (b"one", b"two"):
        path.write_bytes(payload)
        saved.append(
            store.save_artifact(
                path=str(path),
                filename="fig.png",
                content_type="image/png",
                size_bytes=len(payload),
                checksum=hashlib.sha256(payload).hexdigest(),
                root_frame_id=frame,
                project_id=pid,
                artifact_id=saved[0]["artifact_id"] if saved else None,
            )
        )
    versions = store.list_versions(saved[0]["artifact_id"])
    assert len(versions) == 2
    first = versions[-1]["version_id"]  # newest first
    with store._lock:
        store._conn.execute(
            "UPDATE artifacts SET latest_version_id=? WHERE artifact_id=?",
            (first, saved[0]["artifact_id"]),
        )
        store._conn.commit()

    status, body = _get(cfg, runner, f"/frames/{frame}/artifacts")
    assert status == 200, body
    assert (body[0]["version_count"], body[0]["version_number"]) == (2, 1)
