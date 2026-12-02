"""R1-RUN-17: a child's card and page say which background jobs its end stopped.

R1-RUN-9 stops the background jobs a sub-agent leaves running and lists their
ids on the child's result as ``background_stopped``. That result is shown
through ``host_dispatch._delegate_child_view``, a whitelist that left the
field out. The parent's step card and ``GET /frames/{child}/subagent``
therefore said nothing of a job the child's end had stopped.

The view now carries the ids, bounded like ``files_written``.
"""

from __future__ import annotations

import json
import threading

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import _delegate_step_projection, delegate_child_view
from openai4s.kernel.background import BackgroundExecutor
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

pytestmark = pytest.mark.stubbed_backend


def test_the_child_view_carries_the_stopped_jobs_bounded():
    assert delegate_child_view({"background_stopped": ["bg-1"]})[
        "background_stopped"
    ] == ["bg-1"]
    many = delegate_child_view({"background_stopped": ["x" * 500] * 80})
    assert len(many["background_stopped"]) == 50
    assert {len(item) for item in many["background_stopped"]} == {200}
    # No jobs stopped, or not a list: no key, as for files_written.
    assert "background_stopped" not in delegate_child_view({"background_stopped": []})
    assert "background_stopped" not in delegate_child_view(
        {"background_stopped": "bg-1"}
    )
    output, _summary, _status = _delegate_step_projection(
        {"task_status": "completed", "background_stopped": ["bg-2"]}, True
    )
    assert output["background_stopped"] == ["bg-2"]


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _GatedKernel:
    """A background job that runs until a Stop reaches it."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.interrupted = False

    def execute(self, code, origin="agent", on_chunk=None):
        del code, origin, on_chunk
        self.release.wait(60)
        return {"stdout": "", "error": None, "interrupted": self.interrupted}

    def interrupt(self):
        self.interrupted = True
        self.release.set()

    def kill_worker(self):
        self.release.set()

    def shutdown(self):
        self.release.set()


def test_the_subagent_page_names_the_jobs_the_child_end_stopped(monkeypatch, tmp_path):
    seen: dict = {}

    def run(self, task):
        del task
        executor = BackgroundExecutor(lambda: _GatedKernel(), dispatcher=None)
        self.dispatcher._bg_executor = executor
        seen["exec_id"] = executor.launch("train()")["exec_id"]
        return {
            "stop_reason": "submitted",
            "submitted_output": {"output": {"summary": "started a job"}},
            "final_message": "started a job",
            "turns": 1,
        }

    monkeypatch.setattr(loop_mod.Agent, "run", run)
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    session_runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        store = session_runner.store
        store.create_project(name="p", description="", context="")
        project_id = store.list_projects()[0]["project_id"]
        parent = session_runner.create_session(project_id)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        delegation = DelegationRunner(
            cfg, parent_frame_id=parent, store=store, workspace=workspace
        )
        try:
            result = delegation({"title": "train", "request": "start a job"})
        finally:
            delegation.close(cancel=True)
        assert result["background_stopped"] == [seen["exec_id"]]

        handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), session_runner))
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = "GET"
        handler.path = f"/api/v1/frames/{result['frame_id']}/subagent"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: local_auth.read_token(tmp_path) or "",
        }
        handler._body = lambda: {}
        handler._route("GET")
    finally:
        session_runner.close()

    assert sent["code"] == 200, sent["body"]
    assert sent["body"]["result"]["background_stopped"] == [seen["exec_id"]]
