"""R1-ART-11: a FIFO at a snapshotless version's path does not hang a route.

A version without a snapshot (a legacy row, a restore or materialisation
before its backfill) is read at its workspace path, which a Cell controls. A
Cell that leaves a FIFO there made three routes wait forever for a writer at
0019f67f: the session file list and the project artifact index (the PDF
figure/document classifier opened the path with a plain `open`), and the
session export (`read_bytes()` of the path). Each request held a daemon
thread for good. They now open without blocking and read only a regular file.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import zipfile
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

pytestmark = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.fixture
def session(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    store = runner.store
    store.create_project(name="r1art11", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "r1art11"][0]
    frame = runner.create_session(pid)
    workspace = runner.active_workspace_for(frame)
    fifos = []
    for name, ctype in (("report.pdf", "application/pdf"), ("notes.txt", "text/plain")):
        target = workspace / name
        target.write_bytes(b"%PDF-1.4\n")
        store.save_artifact(  # no snapshot_path: read at the live path
            path=str(target),
            filename=name,
            content_type=ctype,
            size_bytes=9,
            checksum=hashlib.sha256(b"%PDF-1.4\n").hexdigest(),
            root_frame_id=frame,
            project_id=pid,
        )
        target.unlink()
        os.mkfifo(target)
        fifos.append(target)
    try:
        yield cfg, runner, frame, pid, fifos
    finally:
        _release(fifos)
        runner.close()


def _release(fifos: list[Path]) -> None:
    """Give a blocked reader its writer, so a failing test cannot hang."""

    for fifo in fifos:
        try:
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass


def _get(cfg, runner, path):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-r1art11"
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
    return sent.get("code")


def _within(seconds: float, call, fifos: list[Path]):
    box: dict = {}

    def run():
        box["result"] = call()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    blocked = thread.is_alive()
    while thread.is_alive():
        _release(fifos)
        thread.join(0.2)
    assert not blocked, "the route waited for a writer on the FIFO"
    return box.get("result")


@pytest.mark.parametrize("route", ["list", "index", "export"])
def test_a_fifo_at_a_live_path_does_not_hang_the_route(session, route):
    cfg, runner, frame, pid, fifos = session
    if route == "list":
        status = _within(
            5.0, lambda: _get(cfg, runner, f"/frames/{frame}/artifacts"), fifos
        )
        assert status == 200
    elif route == "index":
        status = _within(
            5.0, lambda: _get(cfg, runner, f"/projects/{pid}/artifact-index"), fifos
        )
        assert status == 200
    else:
        exported = _within(
            5.0, lambda: runner.export_session_package(frame, pid), fifos
        )
        assert exported["data"]
        # The FIFOs' bytes are not packaged: both files are left out.
        assert _excluded(exported["data"]) == ["no_importable_version"] * 2


def _excluded(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if not name.endswith(".json"):
                continue
            document = json.loads(archive.read(name))
            if isinstance(document, dict) and isinstance(
                document.get("excluded"), list
            ):
                return [str(row.get("reason")) for row in document["excluded"]]
    return []
