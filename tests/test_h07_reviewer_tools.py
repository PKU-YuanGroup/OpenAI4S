"""H-7: the Reviewer has read-only tools and a step cap.

It was one model call with no tools: whatever its packet left out it could
only call "no execution evidence". Now it can read a Cell's full source /
stdout / stderr by index, a text Artifact or workspace file (offset + limit),
and list the session's Cells and files -- for at most ``max_steps`` model
steps or ``deadline_s`` seconds, after which one more call (tools declared,
``tool_choice="none"``) must give the verdict. The tools read only: nothing
writes, executes, or leaves the machine, and every call is streamed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s import llm
from openai4s import review as review_mod
from openai4s.config import Config, LLMConfig
from openai4s.llm.usage import measured_usage
from openai4s.server import gateway as gateway_mod
from openai4s.server.review_reader import ReviewReader, review_tool_budget
from openai4s.store import get_store

PASS = '{"verdict":"pass","summary":"ok","issues":[]}'


def _cfg() -> LLMConfig:
    return LLMConfig(provider="deepseek", api_key="test-key", model="reviewer")


def _usage(prompt: int, completion: int):
    return llm.normalize_usage(
        {"prompt_tokens": prompt, "completion_tokens": completion}, "chatgpt"
    )


def _call(name: str, arguments: dict, ordinal: int = 0) -> dict:
    return {
        "id": f"call-{name}-{ordinal}",
        "wire_id": f"call-{name}-{ordinal}",
        "name": name,
        "ordinal": ordinal,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {},
    }


class ScriptedModel:
    """A provider that answers each call from a script, recording requests."""

    def __init__(self, replies: list[dict]) -> None:
        self.replies = list(replies)
        self.requests: list[tuple[list[dict], dict]] = []

    def __call__(self, messages, cfg, **kwargs):
        self.requests.append(([dict(message) for message in messages], dict(kwargs)))
        return self.replies.pop(0)


def _tool_reply(*calls: dict, prompt: int = 100, completion: int = 10) -> dict:
    return {
        "content": "",
        "tool_calls": list(calls),
        "usage": _usage(prompt, completion),
    }


def _answer(content: str = PASS, prompt: int = 100, completion: int = 10) -> dict:
    return {"content": content, "tool_calls": [], "usage": _usage(prompt, completion)}


def _reader(tmp_path: Path, **kwargs) -> ReviewReader:
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    big = "head\n" + ("y" * 30_000) + "\nTOTAL = 4242\n"
    defaults = dict(
        cells=[
            {"cell_index": 1, "turn": "earlier", "status": "ok", "stdout": big},
            {"cell_index": 2, "turn": "this", "status": "ok", "stdout": "fine\n"},
        ],
        workspace=workspace,
        max_steps=4,
        deadline_s=60.0,
    )
    defaults.update(kwargs)
    return ReviewReader(**defaults)


# --- the reader -------------------------------------------------------------


def test_read_cell_pages_through_a_field(tmp_path):
    reader = _reader(tmp_path)
    page = json.loads(
        reader.call("read_cell", {"cell_index": 1, "offset": 30_000, "limit": 100})
    )
    assert page["chars"] == len("head\n") + 30_000 + len("\nTOTAL = 4242\n")
    assert "TOTAL = 4242" in page["text"]
    assert page["next_offset"] is None
    assert "error" in json.loads(reader.call("read_cell", {"cell_index": 99}))
    listed = json.loads(reader.call("list_cells", {}))
    assert [cell["cell"] for cell in listed["cells"]] == [1, 2]
    assert listed["cells"][0]["last"] == "TOTAL = 4242"


def test_read_file_stays_inside_the_workspace_and_reads_only_text(tmp_path):
    reader = _reader(tmp_path)
    workspace = reader.workspace
    (workspace / "results").mkdir()
    (workspace / "results" / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (workspace / ".env").write_text("TOKEN=not-for-the-reviewer\n", encoding="utf-8")
    (workspace / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret outside\n", encoding="utf-8")
    (workspace / "link.txt").symlink_to(outside)

    read = json.loads(reader.call("read_file", {"path": "results/table.csv"}))
    assert read["text"] == "a,b\n1,2\n"
    for path in ("../outside.txt", str(outside), "link.txt", ".env"):
        result = json.loads(reader.call("read_file", {"path": path}))
        assert "error" in result and "secret" not in json.dumps(result), path
    assert (
        "binary" in json.loads(reader.call("read_file", {"path": "plot.png"}))["error"]
    )
    listed = json.loads(reader.call("list_files", {}))
    paths = {entry.get("path") for entry in listed["files"]}
    assert "results/table.csv" in paths and ".env" not in paths
    # No tool writes or runs anything.
    unknown = json.loads(reader.call("write_file", {"path": "x", "content": "y"}))
    assert "unknown tool" in unknown["error"]
    assert not (workspace / "x").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
def test_read_file_refuses_a_fifo_without_blocking(tmp_path):
    reader = _reader(tmp_path)
    os.mkfifo(reader.workspace / "pipe")
    result = json.loads(reader.call("read_file", {"path": "pipe"}))
    assert "not a regular file" in result["error"]


def test_read_file_reads_only_this_sessions_artifacts(tmp_path):
    report = tmp_path / "store" / "report.md"
    report.parent.mkdir()
    report.write_text("# Findings\nmean = 3.2\n", encoding="utf-8")
    reader = _reader(
        tmp_path,
        artifacts=[{"artifact_id": "art-1", "filename": "report.md"}],
        resolve_artifact_path=lambda artifact_id: (
            str(report) if artifact_id == "art-1" else str(tmp_path / "other.md")
        ),
    )
    assert (
        "mean = 3.2"
        in json.loads(reader.call("read_file", {"artifact_id": "art-1"}))["text"]
    )
    # A filename that is not a workspace path falls back to the Artifact.
    assert (
        "mean = 3.2"
        in json.loads(reader.call("read_file", {"path": "report.md"}))["text"]
    )
    other = json.loads(reader.call("read_file", {"artifact_id": "art-2"}))
    assert "no Artifact" in other["error"]


def test_step_budget_comes_from_the_environment_and_is_clamped():
    assert review_tool_budget({}) == (4, 180.0)
    assert review_tool_budget(
        {"OPENAI4S_REVIEW_MAX_STEPS": "0", "OPENAI4S_REVIEW_DEADLINE_S": "30"}
    ) == (0, 30.0)
    assert review_tool_budget(
        {"OPENAI4S_REVIEW_MAX_STEPS": "999", "OPENAI4S_REVIEW_DEADLINE_S": "nan"}
    ) == (16, 180.0)


# --- the loop ---------------------------------------------------------------


def _evidence(reader=None) -> dict:
    evidence = {
        "user_request": "Summarize",
        "final_answer": "TOTAL is 4242 (cell 1).",
        "execution": [dict(cell) for cell in (reader.cells if reader else [])],
    }
    if reader is not None:
        evidence["reader"] = reader
    return evidence


def test_reviewer_reads_what_the_packet_cut_then_answers(tmp_path):
    reader = _reader(tmp_path)
    model = ScriptedModel(
        [
            _tool_reply(
                _call(
                    "read_cell",
                    {"cell_index": 1, "field": "stdout", "offset": 29_990},
                )
            ),
            _answer(),
        ]
    )
    result = review_mod.review_evidence(_evidence(reader), _cfg(), chat_call=model)

    assert result["verdict"] == "pass"
    assert result["tool_steps"] == 1
    assert result["reads"][0]["tool"] == "read_cell"
    assert len(model.requests) == 2
    for _messages, kwargs in model.requests:
        # Every call streamed, tools declared on every call.
        assert callable(kwargs["on_delta"])
        assert [spec["name"] for spec in kwargs["tools"]] == [
            "list_cells",
            "read_cell",
            "list_files",
            "read_file",
        ]
    assert "tool_choice" not in model.requests[0][1]
    second = model.requests[1][0]
    assert "list_cells and read_cell" in second[0]["content"]
    assert "read_cell(cell_index, field, offset, limit)" in second[1]["content"]
    tool_message = second[-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "call-read_cell-0"
    assert "TOTAL = 4242" in tool_message["content"]
    # Two attested calls are charged as one summed, still-attested usage.
    assert measured_usage(result["usage"])["input_tokens"] == 200
    assert result["usage"] == {"input_tokens": 200, "output_tokens": 20}


def test_the_step_cap_forces_an_answer(tmp_path):
    reader = _reader(tmp_path, max_steps=2)
    keep_reading = [
        _tool_reply(_call("list_cells", {}, ordinal)) for ordinal in range(5)
    ]
    model = ScriptedModel([keep_reading[0], keep_reading[1], _answer()])
    result = review_mod.review_evidence(_evidence(reader), _cfg(), chat_call=model)

    assert result["tool_steps"] == 2
    assert len(model.requests) == 3
    assert "tool_choice" not in model.requests[1][1]
    assert model.requests[2][1]["tool_choice"] == "none"
    assert "No tool steps remain" in model.requests[2][0][-1]["content"]


def test_a_model_that_still_calls_tools_at_the_cap_gets_no_more_reads(tmp_path):
    reader = _reader(tmp_path, max_steps=1)
    model = ScriptedModel(
        [
            _tool_reply(_call("list_cells", {})),
            # Ignores tool_choice="none": its calls are not run, its text is read.
            {**_tool_reply(_call("list_cells", {}, 1)), "content": PASS},
        ]
    )
    result = review_mod.review_evidence(_evidence(reader), _cfg(), chat_call=model)
    assert result["verdict"] == "pass"
    assert result["tool_steps"] == 1
    assert len(model.requests) == 2


def test_the_deadline_forces_an_answer(tmp_path):
    reader = _reader(tmp_path, deadline_s=10.0)
    ticks = iter([0.0, 1.0, 11.0, 12.0, 13.0, 14.0])
    model = ScriptedModel([_tool_reply(_call("list_files", {})), _answer()])
    result = review_mod.review_evidence(
        _evidence(reader), _cfg(), chat_call=model, clock=lambda: next(ticks)
    )
    assert result["tool_steps"] == 1
    assert model.requests[1][1]["tool_choice"] == "none"


def test_too_many_reads_in_one_step_are_not_run(tmp_path):
    reader = _reader(tmp_path)
    calls = [_call("list_cells", {}, ordinal) for ordinal in range(8)]
    model = ScriptedModel([_tool_reply(*calls), _answer()])
    review_mod.review_evidence(_evidence(reader), _cfg(), chat_call=model)
    tool_messages = [m for m in model.requests[1][0] if m.get("role") == "tool"]
    assert len(tool_messages) == 8
    assert all("not run" not in m["content"] for m in tool_messages[:6])
    assert all("not run" in m["content"] for m in tool_messages[6:])


# --- through the service ----------------------------------------------------


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return self.events.append

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


def _session(tmp_path: Path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="worker-model"),
        max_turns=3,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    st = gateway_mod.SessionState(fid, "default", runner.workspace_for(fid))
    st.dispatcher = SimpleNamespace(last_output=None)
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=1,
        code="summarize()",
        result={
            "stdout": "start\n" + ("z" * 40_000) + "\nGRAND TOTAL = 777\n",
            "stderr": "",
            "error": None,
        },
    )
    return hub, runner, fid, st


def test_a_session_review_can_read_a_cells_full_output(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI4S_REVIEW_MAX_STEPS", raising=False)
    hub, runner, fid, st = _session(tmp_path)
    model = ScriptedModel(
        [
            _tool_reply(_call("read_cell", {"cell_index": 1, "offset": 40_000})),
            _answer(),
        ]
    )
    monkeypatch.setattr(
        gateway_mod,
        "review_evidence",
        lambda evidence, cfg: review_mod.review_evidence(
            evidence, cfg, chat_call=model
        ),
    )
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Summarize",
        assistant_text="The grand total is 777.",
        artifact_versions_before={},
        cell_count_before=1,
    )
    assert result is not None and result["verdict"] == "pass"
    assert result["tool_steps"] == 1
    packet_text = model.requests[0][0][1]["content"]
    assert "GRAND TOTAL = 777" in packet_text  # the tail survives the cut
    tool_text = model.requests[1][0][-1]["content"]
    assert "GRAND TOTAL = 777" in tool_text and "zzzz" in tool_text


def test_zero_steps_keeps_the_single_tool_less_call(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI4S_REVIEW_MAX_STEPS", "0")
    hub, runner, fid, st = _session(tmp_path)
    model = ScriptedModel([_answer()])
    monkeypatch.setattr(
        gateway_mod,
        "review_evidence",
        lambda evidence, cfg: review_mod.review_evidence(
            evidence, cfg, chat_call=model
        ),
    )
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Summarize",
        assistant_text="The grand total is 777.",
        artifact_versions_before={},
        cell_count_before=1,
    )
    assert len(model.requests) == 1
    assert "tools" not in model.requests[0][1]
    assert model.requests[0][0][0]["content"] == review_mod.REVIEWER_SYSTEM_PROMPT
