"""H-23: files the agent deleted stayed in the session's file list.

The agent removed two intermediate figures; "This session's files" still
listed them, ahead of the final figure, and the turn's evidence ledger said
``exists=true`` for them because it checked the frozen snapshot, which
outlives the working-directory file. The session listing now says which files
are gone and lists them last, a Cell that deleted one of the session's files
sends the refresh signal, and the ledger's ``exists`` is the working-directory
file while ``snapshot_available`` keeps saying whether the bytes are readable.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.artifacts import ArtifactManager
from openai4s.server.evidence_snapshot import collect_turn_evidence
from openai4s.store import get_store


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _get(cfg, runner, path):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-h23"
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


def _save(store, frame, pid, path: Path, name: str):
    payload = path.read_bytes() if path.is_file() else b"x"
    return store.save_artifact(
        path=str(path),
        filename=name,
        content_type="image/png",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        root_frame_id=frame,
        project_id=pid,
    )


def test_the_session_listing_marks_deleted_files_and_lists_them_last(server):
    cfg, runner = server
    store = runner.store
    store.create_project(name="h23", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "h23"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)
    for name in ("final.png", "draft_1.png", "draft_2.png"):
        (workspace / name).write_bytes(name.encode())
    # Saved oldest first, so the newest-first listing put the drafts on top.
    _save(store, frame, pid, workspace / "final.png", "final.png")
    _save(store, frame, pid, workspace / "draft_1.png", "draft_1.png")
    _save(store, frame, pid, workspace / "draft_2.png", "draft_2.png")
    # A file outside the working directory is never judged deleted.
    _save(store, frame, pid, cfg.data_dir / "elsewhere" / "upload.png", "upload.png")

    (workspace / "draft_1.png").unlink()
    (workspace / "draft_2.png").unlink()

    status, body = _get(cfg, runner, f"/frames/{frame}/artifacts")
    assert status == 200, body
    listed = [(row["filename"], row["exists"]) for row in body]
    assert sorted(listed[-2:]) == [("draft_1.png", False), ("draft_2.png", False)]
    assert sorted(listed[:-2]) == [("final.png", True), ("upload.png", True)]


def test_a_cell_that_deletes_a_session_file_sends_the_refresh(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    store = get_store(cfg.db_path)
    frame = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = cfg.data_dir / "agent-workspaces" / frame
    workspace.mkdir(parents=True)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda frame_id: workspace,
        broadcast=lambda frame_id, event: None,
        guess_content_type=lambda name: "image/png",
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    session = SimpleNamespace(
        root_frame_id=frame, project_id="default", workspace=workspace
    )
    (workspace / "draft.png").write_bytes(b"draft")
    (workspace / "scratch.tmp.txt").write_bytes(b"never registered")
    manager.register_file(session, workspace / "draft.png", "cell-1", lambda e: None)

    def run(remove: str) -> list[dict]:
        events: list[dict] = []
        before = manager.snapshot(workspace)
        (workspace / remove).unlink()
        manager.capture(session, 2, "cell-2", before, events.append, language="r")
        return events

    refresh = {"type": "artifact_created", "root_frame_id": frame}
    # Deleting a file the session never listed changes nothing it shows.
    assert refresh not in run("scratch.tmp.txt")
    assert run("draft.png") == [refresh]


def test_the_ledger_says_a_deleted_file_is_gone_but_its_bytes_are_readable(
    tmp_path,
):
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    store = get_store(cfg.db_path)
    frame = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = cfg.data_dir / "agent-workspaces" / frame
    workspace.mkdir(parents=True)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda frame_id: workspace,
        broadcast=lambda frame_id, event: None,
        guess_content_type=lambda name: "text/csv",
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    session = SimpleNamespace(
        root_frame_id=frame, project_id="default", workspace=workspace
    )
    kept = workspace / "kept.csv"
    gone = workspace / "gone.csv"
    kept.write_bytes(b"a\n1\n")
    gone.write_bytes(b"b\n2\n")
    produced = [
        manager.register_file(session, path, "cell-1", lambda e: None)
        for path in (kept, gone)
    ]
    gone.unlink()

    evidence = collect_turn_evidence(
        store,
        root_frame_id=frame,
        branch_id=frame,
        turn_id="turn-1",
        execution_id="exec-1",
        user_request="write two tables",
        candidate_answer="kept.csv",
        produced_artifacts=[{"version_id": row["version_id"]} for row in produced],
    )

    by_name = {row["filename"]: row for row in evidence["artifacts"]}
    assert (by_name["kept.csv"]["exists"], by_name["gone.csv"]["exists"]) == (
        True,
        False,
    )
    assert by_name["gone.csv"]["snapshot_available"] is True
    assert not [
        o for o in evidence["omissions"] if o["kind"] == "artifact_bytes_missing"
    ]
