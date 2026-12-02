"""H-74: a sub-agent's frame opens its own read-only page.

The frame id on a delegation card was a dead label; typing a child frame's
address showed an empty "Start a new analysis" screen with a live composer.
``GET /frames/{child}/subagent`` now answers that page: the brief the parent
gave, the child's result, its Cells, its Artifacts, its own tokens and
duration, and the parent session to go back to. Any other frame is a 404
``not_a_subagent_frame`` and keeps the ordinary session view.

Real SessionRunner, gateway handler, DelegationRunner, kernels and
ArtifactManager; only the LLM is scripted.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.subagent_view import split_persona
from openai4s.specialists import builtin_specialist


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _first_user_text(messages) -> str:
    for message in messages:
        if message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else str(content)
    return ""


class _Scripted:
    def __init__(self):
        self._lock = threading.Lock()
        self._turns: dict[str, int] = {}

    def __call__(self, messages, cfg, **kw):
        brief = _first_user_text(messages)
        with self._lock:
            turn = self._turns.get(brief, 0)
            self._turns[brief] = turn + 1
        if turn == 0:
            content = (
                "```python\n"
                "with open('seed7.csv', 'w') as handle:\n"
                "    handle.write('x\\n7\\n')\n"
                "print('rows written: 1')\n"
                "```"
            )
        else:
            content = (
                "```python\n"
                "host.submit_output({'summary': 'Wrote one row for seed 7.'}, "
                "['Wrote seed7.csv'])\n"
                "```"
            )
        return {
            "content": content,
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }


class _Client:
    def __init__(self, tmp_path):
        self.cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=4,
        )
        self.runner = gateway_mod.SessionRunner(self.cfg, _Hub())
        self.store = self.runner.store
        self.store.create_project(name="p", description="", context="")
        self.project_id = [p["project_id"] for p in self.store.list_projects()][0]
        self.frame_id = self.runner.create_session(self.project_id)
        self._handler_class = gateway_mod.make_handler(self.cfg, _Hub(), self.runner)
        self._token = local_auth.read_token(tmp_path) or ""

    def get(self, path):
        handler = object.__new__(self._handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = "GET"
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: self._token,
        }
        handler._body = lambda: {}
        handler._route("GET")
        return sent["code"], sent["body"]


def test_a_child_frame_answers_its_own_page(monkeypatch, tmp_path):
    monkeypatch.setattr(loop_mod, "chat", _Scripted())
    client = _Client(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner = DelegationRunner(
        client.cfg,
        parent_frame_id=client.frame_id,
        store=client.store,
        workspace=workspace,
    )
    before = client.runner.artifacts.snapshot(workspace)
    try:
        result = runner(
            {"title": "seed 7", "request": "Simulate seed 7 and write seed7.csv."}
        )
        session = SimpleNamespace(
            root_frame_id=client.frame_id,
            project_id=client.project_id,
            workspace=workspace,
        )
        client.runner.artifacts.capture(
            session,
            1,
            "cell-parent",
            before,
            lambda _event: None,
            producer_for_path=runner.producer_for,
        )
    finally:
        runner.close()
    child = result["frame_id"]

    status, page = client.get(f"/frames/{child}/subagent")
    assert status == 200, page
    assert page["frame_id"] == child
    # Named as its card names it.
    assert page["title"] == result["title"]
    # The brief the parent wrote, at the top of the page.
    assert page["brief"].startswith("Simulate seed 7 and write seed7.csv.")
    # The way back to the parent session.
    assert page["parent"]["frame_id"] == client.frame_id
    assert page["parent"]["is_session"] is True
    # Its own steps: the Cells it ran, with their output.
    assert any("seed7.csv" in cell["code"] for cell in page["cells"])
    assert any("rows written: 1" in cell["stdout"] for cell in page["cells"])
    # Its result, as its card shows it.
    assert page["result"]["summary"] == "Wrote one row for seed 7."
    assert page["result"]["files_written"] == ["seed7.csv"]
    assert "environment" not in page["result"]
    # Its Artifacts, by its own frame.
    assert [item["filename"] for item in page["artifacts"]] == ["seed7.csv"]
    assert page["duration_s"] is not None
    assert set(page["usage"]) == {"input_tokens", "output_tokens"}

    # A session is not a sub-agent: its page stays the ordinary one.
    status, body = client.get(f"/frames/{client.frame_id}/subagent")
    assert status == 404
    assert body["code"] == "not_a_subagent_frame"
    status, body = client.get("/frames/f-missing/subagent")
    assert status == 404
    assert body["code"] == "frame_not_found"


def test_a_builtin_persona_is_taken_off_the_brief_exactly():
    profile = builtin_specialist("GENERAL")
    assert profile is not None
    persona = (
        "You are acting as the specialist **GENERAL**.\n" f"{profile.system_prompt}\n\n"
    )
    assert split_persona(persona + "Count the rows.") == ("Count the rows.", "GENERAL")
    # An unknown persona is left as given, never cut at a guess.
    unknown = "You are acting as the specialist **LAB**.\nBe careful.\n\nCount."
    assert split_persona(unknown) == (unknown, None)
    assert split_persona("Count the rows.") == ("Count the rows.", None)
