"""G-70 (directory half): reading a directory answers with what is in it.

A delegated child opened with "Reading . -- ValueError" twice; the identical
error tripped the no-progress circuit. A read that names a directory now
returns a short listing and a hint instead of a bare ValueError, through
``list_dir``'s own rules, so nothing the file tools refuse becomes readable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.tools.read_text_file import (
    DIRECTORY_PREVIEW_ENTRIES,
    read_step_summary,
)
from openai4s.tools.registry import format_tool_result, get_tool


def _dispatcher(tmp_path: Path) -> HostDispatcher:
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    return HostDispatcher(cfg=cfg, frame_id="frame-1")


def test_reading_the_workspace_root_lists_it_with_a_hint(tmp_path):
    dispatcher = _dispatcher(tmp_path)
    workspace = dispatcher._workspace()
    (workspace / "plate1.csv").write_text("a,b\n1,2\n")
    (workspace / "figures").mkdir()

    result = dispatcher("read_file", [{"path": "."}])

    assert result["is_directory"] is True
    assert "error" not in result
    names = {entry["name"]: entry for entry in result["entries"]}
    assert names["plate1.csv"]["size_bytes"] == 8
    assert names["figures"]["is_dir"] is True
    assert result["entry_count"] == 2
    assert "is a directory, not a file" in result["hint"]
    assert read_step_summary(result) == "2 entries"

    tool = get_tool("read_text_file")
    assert tool is not None
    rendered = format_tool_result(tool, result)
    assert "is a directory, not a file" in rendered
    assert "plate1.csv  (8 bytes)" in rendered
    assert "figures/" in rendered


def test_a_large_directory_is_cut_and_says_how_many_more(tmp_path):
    dispatcher = _dispatcher(tmp_path)
    workspace = dispatcher._workspace()
    (workspace / "runs").mkdir()
    for index in range(DIRECTORY_PREVIEW_ENTRIES + 5):
        (workspace / "runs" / f"r{index:03d}.txt").write_text("x")

    result = dispatcher("read_file", [{"path": "runs"}])

    assert len(result["entries"]) == DIRECTORY_PREVIEW_ENTRIES
    assert result["entry_count"] == DIRECTORY_PREVIEW_ENTRIES + 5
    assert result["truncated"] is True
    tool = get_tool("read_text_file")
    assert "5 more (list_dir shows them all)" in format_tool_result(tool, result)


def test_refusals_that_are_not_about_a_directory_stay_refusals(tmp_path):
    dispatcher = _dispatcher(tmp_path)
    workspace = dispatcher._workspace()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope")
    (workspace / "linked").symlink_to(outside, target_is_directory=True)
    (workspace / ".ssh").mkdir()
    (workspace / ".ssh" / "id_rsa").write_text("key")

    for path in ("../outside", "linked"):
        with pytest.raises(ValueError, match="path escapes the workspace"):
            dispatcher("read_file", [{"path": path}])
    refused = dispatcher("read_file", [{"path": ".ssh"}])
    assert set(refused) == {"error"}
    assert "blocked" in refused["error"]


def test_an_ordinary_file_read_is_unchanged(tmp_path):
    dispatcher = _dispatcher(tmp_path)
    (dispatcher._workspace() / "notes.txt").write_text("one\ntwo\n")
    result = dispatcher("read_file", [{"path": "notes.txt"}])
    assert result["content"] == "one\ntwo"
    assert "is_directory" not in result
    assert read_step_summary(result) == "2 lines"
