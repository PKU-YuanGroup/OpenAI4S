"""H-87: the home page's Running card says what the session is doing now.

The card had the title, the project, "Running" and a fixed "active now",
although the hub keeps the running turn's live window. `GET /frames` rows of
a running session now carry `current_step` -- the Cell still running, else
the host step without a result yet -- read from that window; and a waiting
question's attention card names what it asks, as an approval's names its tool.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.questions import question_broker
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.attention import AttentionService
from openai4s.server.session_activity import current_step


def _window(*events, active=None):
    return {"running": True, "events": list(events), "active_cells": active or {}}


def test_the_newest_unsettled_step_is_the_current_one():
    begin = {"type": "step", "step_id": "s1", "title": "Installing pydeseq2"}
    assert current_step(_window(begin)) == {
        "kind": "step",
        "title": "Installing pydeseq2",
    }
    done = {"type": "step_update", "step_id": "s1", "status": "done"}
    # A step with its result is no longer what the turn is doing.
    assert current_step(_window(begin, done)) is None
    progress = {"type": "step_update", "step_id": "s1", "status": "running"}
    assert current_step(_window(begin, progress))["title"] == "Installing pydeseq2"
    later = {"type": "step", "step_id": "s2", "title": "Searching the web"}
    assert current_step(_window(begin, done, later))["title"] == "Searching the web"


def test_a_running_cell_is_the_current_step_until_it_finishes():
    start = {
        "type": "notebook_cell_start",
        "producing_cell_id": "c1",
        "title": "QC of the counts",
        "started_at": 5,
    }
    window = _window(start, active={"c1": start})
    assert current_step(window) == {"kind": "cell", "title": "QC of the counts"}
    # A host step the Cell makes (a shell command waiting for approval) is
    # newer and more precise than the Cell around it.
    shell = {"type": "step", "step_id": "s9", "title": "Running shell command"}
    assert current_step(_window(start, shell, active={"c1": start}))["title"] == (
        "Running shell command"
    )
    # Finished: no longer in active_cells.
    assert current_step(_window(start)) is None


def test_no_window_or_an_ended_one_says_nothing():
    assert current_step(None) is None
    begin = {"type": "step", "step_id": "s1", "title": "Searching the web"}
    assert current_step({"running": False, "events": [begin]}) is None


def test_the_hub_reads_its_own_live_window():
    hub = gateway_mod.WSHub()
    fid = "frame-h87"
    assert hub.current_step(fid) is None
    hub.broadcast(
        fid, {"type": "frame_update", "status": "processing", "execution_id": "e1"}
    )
    hub.broadcast(
        fid,
        {
            "type": "step",
            "frame_id": fid,
            "step_id": "s1",
            "kind": "env",
            "title": "Installing pydeseq2",
            "status": "running",
        },
    )
    assert hub.current_step(fid) == {"kind": "step", "title": "Installing pydeseq2"}
    hub.broadcast(
        fid,
        {"type": "step_update", "frame_id": fid, "step_id": "s1", "status": "done"},
    )
    assert hub.current_step(fid) is None


class _Client:
    def __init__(self, tmp_path):
        self.cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        )
        self.hub = gateway_mod.WSHub()
        self.runner = gateway_mod.SessionRunner(
            self.cfg, self.hub, start_idle_sweeper=False
        )
        self.store = self.runner.store
        self.store.create_project(name="h87", description="", context="")
        self.project_id = self.store.list_projects()[0]["project_id"]
        self._handler_class = gateway_mod.make_handler(self.cfg, self.hub, self.runner)
        self._token = local_auth.read_token(tmp_path) or ""

    def get(self, path: str):
        handler = object.__new__(self._handler_class)
        handler._correlation_id = "req-h87"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None, security=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = "GET"
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: self._token,
        }
        handler._route("GET")
        return sent["code"], sent["body"]


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.runner.close()


def test_a_running_row_carries_its_current_step(client, monkeypatch):
    running = client.runner.create_session(client.project_id)
    client.store.update_frame(running, name="Differential expression")
    idle = client.runner.create_session(client.project_id)
    client.store.update_frame(idle, name="Old notes")
    monkeypatch.setattr(client.runner, "running_frames", lambda: {running})
    client.hub.broadcast(
        running,
        {"type": "frame_update", "status": "processing", "execution_id": "e1"},
    )
    client.hub.broadcast(
        running,
        {
            "type": "step",
            "frame_id": running,
            "step_id": "s1",
            "kind": "search",
            "title": "Searching the web",
            "status": "running",
        },
    )

    status, body = client.get("/frames?running=1&limit=50")
    assert status == 200, body
    (row,) = body["frames"]
    assert row["id"] == running
    assert row["current_step"] == {"kind": "step", "title": "Searching the web"}

    status, body = client.get("/frames?limit=50")
    assert status == 200, body
    rows = {row["id"]: row for row in body["frames"]}
    assert rows[running]["current_step"]["title"] == "Searching the web"
    # Not running: nothing is claimed.
    assert rows[idle]["current_step"] is None


def test_a_question_card_names_what_it_asks(tmp_path):
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    runner = gateway_mod.SessionRunner(
        cfg, gateway_mod.WSHub(), start_idle_sweeper=False
    )
    root = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    stop = threading.Event()
    questions = [
        {
            "id": "q1",
            "header": "Reference genome",
            "question": "Which genome? See https://example.org/x",
        }
    ]
    worker = threading.Thread(
        target=lambda: question_broker().ask(
            root, questions, emit=lambda _e: None, cancel_event=stop, timeout=30
        )
    )
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while not question_broker().is_pending(root) and time.monotonic() < deadline:
            time.sleep(0.01)
        service = AttentionService(
            runner.store,
            workbench=None,
            recovery_status=lambda *_a, **_k: {},
            recovery_actions=lambda *_a, **_k: {},
            execution_snapshot=lambda _fid: {},
            workspace_key=lambda _fid: "",
        )
        (card,) = service._question_items({"frame_id": root, "project_id": "default"})
        assert card["step"] == {"tool": "ask_user", "target": "Reference genome"}
    finally:
        stop.set()
        worker.join(10)
        runner.close()
