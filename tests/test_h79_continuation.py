"""H-79: "Continue in a new session".

A long session had no way forward but to keep going or start over by hand.
``POST /frames/{id}/continuation`` now opens a new session in the same project
from the composer's draft, carrying a summary of this one -- built from what
the person typed and the agent answered, never from prompts the harness
composed -- and references to its files, linked back to where it came from.
The summary call is streamed, metered as ``continuation``, and nothing is
created when it fails; the new session inherits no plan, pending question,
review follow-up or session switch.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.llm import normalize_usage
from openai4s.prompts import SUMMARY_FORK
from openai4s.server import continuation
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, message_origin

pytestmark = pytest.mark.stubbed_backend

SUMMARY = (
    "## Objective\nQuantify GAPDH on plate 3.\n\n## Done\n- Ct mean 18.2\n\n"
    "## Active Kernel Generation\n7 -- df is loaded"
)
DRAFT = "Now compare plate 3 with plate 4."


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _runner(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="m-1"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    return cfg, runner


def _call(cfg, runner, method, path, body=None):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-h79"
    sent: dict = {}
    handler._send = lambda code, payload, ctype, extra=None, security=None: sent.update(
        code=code, body=json.loads(payload.decode("utf-8"))
    )
    raw = json.dumps(body or {}).encode("utf-8")
    handler.command = method
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": str(len(raw)) if body is not None else "0",
        "Content-Type": "application/json",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
    }
    handler.rfile = io.BytesIO(raw if body is not None else b"")
    handler._route(method)
    return sent["code"], sent["body"]


def _artifact(cfg, store, root, project_id, filename, payload):
    versions = Path(cfg.data_dir) / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    version_id = f"v-{uuid.uuid4().hex[:12]}"
    snapshot = versions / f"{version_id}__{filename}"
    snapshot.write_bytes(payload)
    return store.record_cell_artifact(
        path=str(snapshot),
        filename=filename,
        content_type="text/csv",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        producing_cell_id=None,
        frame_id=root,
        root_frame_id=root,
        project_id=project_id,
        snapshot_path=str(snapshot),
    )


def _origin(cfg, runner):
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    origin = runner.create_session(alpha)
    store.update_frame(origin, name="Plate 3 qPCR")
    store.add_message(
        root_frame_id=origin, role="user", content="Analyse plate 3 for GAPDH"
    )
    store.add_message(
        root_frame_id=origin,
        role="user",
        content="Execute the approved plan. Never link raw files over 1MB.",
        metadata={message_origin.ORIGIN_KEY: message_origin.PLAN_EXECUTION},
    )
    store.add_message(
        root_frame_id=origin, role="assistant", content="GAPDH Ct mean is 18.2."
    )
    counts = _artifact(cfg, store, origin, alpha, "ct_values.csv", b"well,ct\nA1,18\n")
    # What the origin holds that a continuation must not inherit.
    store.create_plan(
        frame_id=origin,
        project_id=alpha,
        title="Plate 4",
        rationale="",
        confidence="high",
        steps=[{"title": "load plate 4"}],
        status="draft",
    )
    store.set_setting(f"memory:session:{origin}", "0")
    store.set_setting(f"review:followup:{origin}", "0")
    store.set_setting(f"delegation:{origin}", "0")
    return store, alpha, origin, counts


def _fake_chat(seen):
    def chat(messages, call_cfg, **kwargs):
        seen.append((messages, kwargs))
        return {
            "content": SUMMARY,
            "usage": normalize_usage(
                {"prompt_tokens": 300, "completion_tokens": 40}, "chatgpt"
            ),
        }

    return chat


def test_it_opens_a_linked_session_from_a_summary_of_the_persons_messages(
    tmp_path, monkeypatch
):
    cfg, runner = _runner(tmp_path)
    try:
        store, alpha, origin, counts = _origin(cfg, runner)
        seen: list = []
        monkeypatch.setattr(gateway_mod, "chat", _fake_chat(seen))
        submitted: list = []
        monkeypatch.setattr(
            runner,
            "submit_message",
            lambda root, pid, text, **kw: submitted.append((root, pid, text))
            or SimpleNamespace(job_id="job-1"),
        )
        now = int(time.time() * 1000)

        code, body = _call(
            cfg, runner, "POST", f"/frames/{origin}/continuation", {"message": DRAFT}
        )
        assert code == 200, body
        new = body["frame_id"]
        assert new != origin and body["from_frame_id"] == origin
        assert body["project_id"] == alpha and body["sent"] is True
        assert store.get_frame(new)["project_id"] == alpha

        # One streamed summary call over the person's words and the answers,
        # with the compaction handoff prompt; the harness's prompt is left out.
        ((messages, kwargs),) = seen
        assert callable(kwargs["on_delta"])
        assert messages[0]["content"] == SUMMARY_FORK
        request = messages[1]["content"]
        assert "Analyse plate 3 for GAPDH" in request
        assert "GAPDH Ct mean is 18.2." in request
        assert "Never link raw files" not in request
        assert "ct_values.csv" in request and counts["version_id"] in request

        # Metered with its own purpose, charged to the session it summarised.
        report = store.governance.personal_usage(
            since_ms=now - 60_000, until_ms=now + 60_000
        )
        purposes = {row["purpose"]: row for row in report["purposes"]}
        assert purposes["continuation"]["fresh_input"] == 300

        # The draft is the new session's first message, sent as it was typed.
        assert submitted == [(new, alpha, DRAFT)]

        # The new session links back, and says what it carried.
        code, page = _call(cfg, runner, "GET", f"/frames/{new}/messages")
        assert code == 200
        (note,) = page["messages"]
        assert note["role"] == "assistant"
        link = note["continuation"]
        assert link["from_frame_id"] == origin
        assert link["from_title"] == "Plate 3 qPCR"
        assert link["artifacts"] == [
            {"filename": "ct_values.csv", "version_id": counts["version_id"]}
        ]
        # The model's guess about the kernel is replaced by the host's fact.
        assert "df is loaded" not in link["summary"]
        assert "new kernel" in link["summary"]

        # Nothing of the origin's state came along.
        assert store.list_plans(new) == []
        assert runner.question_waiting(new) is False
        for key in ("memory:session", "review:followup", "delegation", "review:auto"):
            assert store.get_setting(f"{key}:{new}") is None
    finally:
        runner.close()


def test_the_first_turn_carries_the_summary_in_the_model_copy_only(
    tmp_path, monkeypatch
):
    cfg, runner = _runner(tmp_path)
    try:
        store, alpha, origin, counts = _origin(cfg, runner)
        monkeypatch.setattr(gateway_mod, "chat", _fake_chat([]))
        monkeypatch.setattr(
            runner,
            "submit_message",
            lambda *a, **k: SimpleNamespace(job_id="job-1"),
        )
        code, body = _call(
            cfg, runner, "POST", f"/frames/{origin}/continuation", {"message": DRAFT}
        )
        assert code == 200, body
        new = body["frame_id"]

        monkeypatch.setattr(runner, "_ensure_kernel", lambda st: None)
        monkeypatch.setattr(runner, "_wire_delegation", lambda st: None)
        sent: list[str] = []

        def loop(st, emit, visible):
            sent.append(str(st.messages[-1]["content"]))
            visible.append({"at": 1, "text": "Compared."})
            return "submitted"

        monkeypatch.setattr(runner, "_loop", loop)
        runner.run_message(new, alpha, DRAFT)
        runner.run_message(new, alpha, "And plate 5?")

        first, second = sent
        assert "Quantify GAPDH on plate 3." in first
        assert "host.materialise_artifact" in first and counts["version_id"] in first
        assert first.rstrip().endswith(DRAFT)
        # Once is enough: the first turn's copy is in the history from then on.
        assert "Quantify GAPDH" not in second
        # The stored row is the person's draft, nothing more.
        users = [m["content"] for m in store.list_messages(new) if m["role"] == "user"]
        assert users == [DRAFT, "And plate 5?"]
    finally:
        runner.close()


def test_nothing_is_spent_or_created_when_it_cannot_continue(tmp_path, monkeypatch):
    cfg, runner = _runner(tmp_path)
    try:
        store, alpha, origin, _counts = _origin(cfg, runner)
        seen: list = []
        monkeypatch.setattr(gateway_mod, "chat", _fake_chat(seen))

        def frames():
            return store._conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0]

        before = frames()

        # A blind POST (the contract prober's) has no message: refused first.
        code, body = _call(cfg, runner, "POST", f"/frames/{origin}/continuation", {})
        assert code == 400 and body["code"] == "bad_request"
        code, body = _call(cfg, runner, "POST", "/frames/nope/continuation", {})
        assert code == 404
        assert seen == []

        # The summary call fails: no session is created.
        from openai4s.llm.models import LLMError

        def failing(messages, call_cfg, **kwargs):
            raise LLMError("upstream said: internal detail")

        monkeypatch.setattr(gateway_mod, "chat", failing)
        code, body = _call(
            cfg, runner, "POST", f"/frames/{origin}/continuation", {"message": DRAFT}
        )
        assert code == 502 and body["code"] == "continuation_failed"
        assert "internal detail" not in json.dumps(body)
        assert frames() == before
    finally:
        runner.close()


def test_the_handoff_keeps_the_hosts_kernel_fact():
    text = continuation.normalize_summary(
        "## Objective\nx\n\n## Active Kernel Generation\n3\n\n## Key Artifacts\n- a.csv"
    )
    assert "## Key Artifacts\n- a.csv" in text
    assert text.count("Active Kernel Generation") == 1
    assert text.endswith(continuation._KERNEL_FACT)
    assert continuation.normalize_summary("   ") == ""
