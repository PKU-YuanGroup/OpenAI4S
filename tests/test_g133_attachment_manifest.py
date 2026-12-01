"""G-133: a message's attached files are described to the model up front.

The model was told only that attachments are "in the working directory". It
listed the directory, read one CSV in three pages and globbed twice before its
first Cell -- eight tool calls and 136k tokens to learn a path, a size and a
header. The user turn now carries a manifest in the model's copy only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.turn_context import (
    MANIFEST_HEADING,
    MANIFEST_LOAD_NOTE,
    MAX_MANIFEST_FILES,
    MAX_PREVIEW_LINES,
    attachment_manifest,
)
from openai4s.store import get_store


def _record(store, workspace: Path, root: str, relative: str, payload: bytes) -> dict:
    target = workspace / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return store.record_cell_artifact(
        path=str(target),
        filename=relative,
        content_type="text/csv",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        producing_cell_id=None,
        frame_id=root,
        root_frame_id=root,
        project_id="default",
    )


def _csv(rows: int) -> bytes:
    body = ["well,compound,dose,response"]
    body += [
        f"A{i},CPD-{i:03d},{i * 0.1:.1f},{0.9 - i * 0.01:.2f}" for i in range(rows)
    ]
    return ("\n".join(body) + "\n").encode()


def test_a_csv_is_described_by_path_size_rows_and_a_short_preview(tmp_path):
    store = get_store(tmp_path / "db.sqlite")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    csv = _record(store, workspace, root, "data/plate1.csv", _csv(40))
    png = _record(store, workspace, root, "figure.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    try:
        note = attachment_manifest(
            store,
            workspace,
            [
                {"artifact_id": csv["artifact_id"], "name": "plate1.csv"},
                {"artifact_id": png["artifact_id"], "name": "figure.png"},
            ],
        )
    finally:
        store.close()

    lines = note.splitlines()
    assert lines[0] == MANIFEST_HEADING
    assert lines[1].startswith("- data/plate1.csv · ")
    assert "· table · 40 rows + header" in lines[1]
    preview = [line for line in lines if line.startswith("    ")]
    assert preview[0] == "    well,compound,dose,response"
    assert len(preview) == MAX_PREVIEW_LINES
    assert any(line.startswith("- figure.png · ") and "image" in line for line in lines)
    assert lines[-1] == MANIFEST_LOAD_NOTE
    assert "read_text_file" in MANIFEST_LOAD_NOTE
    assert "pd.read_csv" in MANIFEST_LOAD_NOTE


def test_the_manifest_is_bounded_and_never_follows_a_link_out(tmp_path):
    store = get_store(tmp_path / "db.sqlite")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("TOKEN=do-not-read\n")
    linked = _record(store, workspace, root, "notes.txt", b"placeholder\n")
    (workspace / "notes.txt").unlink()
    (workspace / "notes.txt").symlink_to(secret)
    many = [
        _record(store, workspace, root, f"f{i}.txt", b"x\n")
        for i in range(MAX_MANIFEST_FILES + 3)
    ]
    try:
        note = attachment_manifest(
            store,
            workspace,
            [{"artifact_id": linked["artifact_id"], "name": "notes.txt"}]
            + [{"artifact_id": a["artifact_id"], "name": "f"} for a in many],
        )
    finally:
        store.close()

    assert "do-not-read" not in note
    assert "notes.txt · text · not readable in the working directory" in note
    described = [line for line in note.splitlines() if line.startswith("- f")]
    assert len(described) == MAX_MANIFEST_FILES - 1
    assert "and 4 more attached files" in note


def test_no_attachments_means_no_note(tmp_path):
    assert attachment_manifest(SimpleNamespace(), tmp_path, []) == ""


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return self.events.append

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


@pytest.mark.stubbed_backend
def test_the_web_turn_gives_the_model_the_manifest_and_stores_only_the_words(
    monkeypatch, tmp_path
):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        ),
        _Hub(),
    )
    seen: list[list[dict]] = []

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": "Read it.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = runner.workspace_for(frame_id)
    upload = _record(store, workspace, frame_id, "plate1.csv", _csv(3))

    runner.run_message(
        frame_id,
        "default",
        "fit the curves",
        attachments=[{"artifact_id": upload["artifact_id"], "name": "plate1.csv"}],
    )

    assert seen, "the model was never called"
    user_turn = [m for m in seen[0] if m.get("role") == "user"][-1]
    content = str(user_turn["content"])
    assert content.startswith("fit the curves")
    assert MANIFEST_HEADING in content
    assert "- plate1.csv · " in content and "3 rows + header" in content
    stored = [
        m
        for m in store.list_messages(frame_id, newest_first=False, limit=10)
        if m.get("role") == "user"
    ]
    assert stored[-1]["content"] == "fit the curves"
