"""Properties of what native tools hand back and leave behind.

A tool result is cut to the tool's output limit by a formatter that truncates
from the tail, and a tool that writes the user's workspace runs against a disk
that can fail mid-write. Both have lost what they promised to keep: semantic
skill suggestions crowded out by recipes, and a file's previous contents.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A search_skills result loses hits or semantic suggestions to the output limit, or says `ok` after dropping every suggestion | `test_a_skill_search_keeps_every_hit_and_the_suggestions_that_fit` | 060ba91b0 |
| A workspace write that fails leaves neither the old nor the new bytes, a staged file, or tightened permissions | `test_a_workspace_write_commits_the_new_bytes_or_keeps_the_old` | 5ebf5ab01 |
"""

from __future__ import annotations

import copy
import itertools
import os
import stat
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host.files import SecureWorkspaceParent, WorkspaceFileService
from openai4s.tools.edit import EditFileTool
from openai4s.tools.registry import format_tool_result
from openai4s.tools.skills import SearchSkillsTool
from openai4s.tools.write_file import WriteFileTool

_TRUNCATED = "\n… [truncated]"

# --- search_skills inside its output limit -----------------------------------

_DOC_CHARS = ["a", "é", '"', "\n", "\\"]
_DOC_LENGTHS = [0, 50, 900, 4_000, 20_000]
_ROW = st.tuples(st.sampled_from(_DOC_CHARS), st.sampled_from(_DOC_LENGTHS))
#: A suggestion is a skill name (at most 64 characters) and fixed fields.
_SUGGESTION = st.tuples(st.integers(0, 5), st.sampled_from([0, 50]))
_SEMANTIC = st.one_of(
    st.sampled_from([None, {"error": "judgment unavailable"}]),
    st.just({"semantic_status": "disabled"}),
    st.tuples(st.sampled_from(["ok", "uncertain"]), st.lists(_SUGGESTION, max_size=3)),
)


class _Runtime:
    def __init__(self, rows: list[dict[str, Any]], semantic: Any) -> None:
        self._rows = rows
        self._semantic = semantic

    def invoke(self, method: str, spec: dict[str, Any]) -> Any:
        assert method == "search_skills"
        return copy.deepcopy(self._rows)

    def call_host(self, method: str, spec: dict[str, Any]) -> Any:
        assert method == "suggest_skills"
        return copy.deepcopy(self._semantic)


def _suggestions(drawn: list[tuple[int, int]]) -> list[dict[str, Any]]:
    """Suggestions shaped as the skill-suggest judgment template builds them."""

    return [
        {
            "name": f"skill-{index}" + "-x" * (padding // 2),
            "p_fit": 0.91,
            "choice_prob": 0.66,
            "confidence": 0.8,
            "stage": "choice",
            "reason_fields": ["name", "description", "doc"],
            "template_version": "skills.v1",
        }
        for index, padding in drawn
    ]


@given(
    rows=st.lists(_ROW, min_size=1, max_size=6),
    semantic=_SEMANTIC,
    output_limit=st.sampled_from([8_000, SearchSkillsTool.output_limit]),
)
@example(
    rows=[("a", 20_000), ("é", 20_000), ("a", 20_000)],
    semantic=("ok", [(0, 0), (1, 50)]),
    output_limit=SearchSkillsTool.output_limit,
).via("060ba91b0")
def test_a_skill_search_keeps_every_hit_and_the_suggestions_that_fit(
    rows, semantic, output_limit
):
    """The search_skills result the model reads is never cut by the
    formatter, names every lexical hit, keeps every semantic suggestion when
    they fit in an eighth of the limit, and marks any it had to drop as
    truncated, without saying ``ok`` once none is left.

    Generalises: 060ba91b0
    """

    hits = [
        {
            "name": f"skill-{index}",
            "description": f"Recipe {index}.",
            "doc": char * length,
        }
        for index, (char, length) in enumerate(rows)
    ]
    if isinstance(semantic, tuple):
        status, drawn = semantic
        given_suggestions = _suggestions(drawn)
        semantic = {
            "semantic_status": status,
            "semantic_suggestions": given_suggestions,
        }
    else:
        given_suggestions = []
    tool = SearchSkillsTool(output_limit=output_limit)

    result = tool.execute(_Runtime(hits, semantic), {"query": "plot", "limit": 6})
    text = format_tool_result(tool, result)

    assert not text.endswith(_TRUNCATED)
    for hit in hits:
        assert hit["name"] in text
    if not isinstance(result, dict) or "semantic_status" not in result:
        return
    kept = result["semantic_suggestions"]
    envelope = {
        "results": [],
        "semantic_status": semantic["semantic_status"],
        "semantic_suggestions": given_suggestions,
        "semantic_truncated": False,
    }
    if tool._tool_rendered_size(envelope) <= output_limit // 8:
        assert [item["name"] for item in kept] == [
            item["name"] for item in given_suggestions
        ]
    if len(kept) < len(given_suggestions):
        assert result.get("semantic_truncated") is True
        if not kept:
            assert result["semantic_status"] != "ok"


# --- a workspace write that fails -------------------------------------------

_OLD = [None, "", "alpha beta\n", "alpha " + "beta\n" * 400]
_NEW = ["", "gamma\n", "δ" * 600, "half \ud800 written"]
_FAULTS = [None, "publish"]
_MODES = [0o644, 0o600, 0o640]


@pytest.fixture(scope="module")
def scratch(tmp_path_factory):
    return tmp_path_factory.mktemp("prop-tools"), itertools.count()


@given(
    tool=st.sampled_from(["write_file", "edit_file"]),
    old=st.sampled_from(_OLD),
    new=st.sampled_from(_NEW),
    fault=st.sampled_from(_FAULTS),
    mode=st.sampled_from(_MODES),
)
@example(
    tool="write_file",
    old="alpha beta\n",
    new="half \ud800 written",
    fault=None,
    mode=0o644,
).via("5ebf5ab01")
@example(
    tool="write_file", old="alpha beta\n", new="gamma\n", fault="publish", mode=0o640
).via("5ebf5ab01")
def test_a_workspace_write_commits_the_new_bytes_or_keeps_the_old(
    scratch, tool, old, new, fault, mode
):
    """A workspace write either commits exactly the new bytes, keeping an
    overwritten file's permissions, or fails and leaves the previous file
    (or its absence) untouched; either way no staged file outlives it.

    Generalises: 5ebf5ab01
    """

    base, counter = scratch
    case = base / f"case-{next(counter)}"
    root = case / "ws"
    root.mkdir(parents=True)
    workspace = WorkspaceFileService(
        data_dir=case / "data",
        frame_id=lambda: "prop-tools",
        workspace=lambda: root,
    )
    target = root / "notes.md"
    if old is not None:
        target.write_text(old, encoding="utf-8")
        os.chmod(target, mode)
    before = target.read_bytes() if old is not None else None

    if tool == "write_file":
        runner, arguments = WriteFileTool(), {"path": "notes.md", "content": new}
        expected = new
    else:
        runner = EditFileTool()
        arguments = {"path": "notes.md", "old_string": "alpha", "new_string": new}
        expected = (old or "").replace("alpha", new, 1)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    failed = False
    try:
        if fault == "publish":
            # The rename that commits the staged bytes fails: a disk that
            # stopped, not a tool that was mocked out.
            with patch.object(SecureWorkspaceParent, "publish", refuse):
                result = runner.execute(workspace, arguments)
        else:
            result = runner.execute(workspace, arguments)
        failed = isinstance(result, dict) and "error" in result
    except (OSError, UnicodeError, ValueError):
        failed = True

    assert sorted(os.listdir(root)) == (
        [] if before is None and failed else ["notes.md"]
    )
    if failed:
        assert (target.read_bytes() if target.exists() else None) == before
        return
    assert target.read_bytes() == expected.encode("utf-8")
    if before is not None:
        assert stat.S_IMODE(target.stat().st_mode) == mode
