"""H-17: what a review finding points at, as references a reader can follow.

A finding's evidence is the reviewer's raw fragment -- ``cell 43 stdout:
"..."``, ``findings[3]: ...``, ``final answer limitations[1]: ...`` -- and the
card showed it as is: the conversation's step cards do not show Cell numbers
by default, and ``findings[3]`` is an index into the submitted structure. Here
each finding gets ``refs``: the step it names, labelled with the title its
card shows, and the answer sentence it names, with that sentence's text so the
card can find it in the rendered answer. The raw fragment stays on the
finding as ``evidence``; the card puts it behind "View evidence".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from openai4s.server.cell_run import activity_title

#: How many references one finding may carry.
MAX_REFS = 6

# "cell 43", "Cell #43", "cells 12, 13 and 15", "cell_index=43", "单元 43".
_CELLS = re.compile(
    r"(?:\bcells?(?:_index)?|单元格?)\s*[#:=]?\s*"
    r"(?P<numbers>\d{1,5}(?:\s*(?:,|/|&|and|和|、|-|–)\s*\d{1,5})*)",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d{1,5}")
# "findings[3]", "final answer limitations[1]", "key_results[0].value".
_PATH = re.compile(r"\b(?P<key>[A-Za-z_][A-Za-z0-9_]{0,63})\[(?P<index>\d{1,3})\]")
_MARKS = re.compile(r"\*+|`+")


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return " — ".join(str(v) for v in value.values() if isinstance(v, str) and v)
    return ""


def _clip(text: str, limit: int) -> str:
    # The rendered answer shows no emphasis marks, so neither does the ref.
    text = " ".join(_MARKS.sub("", text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _structures(submitted: Any) -> list[Mapping[str, Any]]:
    """The submitted output, and its ``output`` when it is a completion."""

    found: list[Mapping[str, Any]] = []
    if isinstance(submitted, Mapping):
        found.append(submitted)
        inner = submitted.get("output")
        if isinstance(inner, Mapping):
            found.append(inner)
    return found


def _answer_ref(key: str, index: int, structures: list[Mapping[str, Any]]):
    for structure in structures:
        items = structure.get(key)
        # The reviewer reads the packet as JSON, so an index is 0-based.
        if isinstance(items, list) and 0 <= index < len(items):
            text = _clip(_text_of(items[index]), 300)
            if text:
                return {
                    "kind": "answer",
                    "path": f"{key}[{index}]",
                    "text": text,
                    "label": _clip(text, 80),
                }
    return None


def finding_refs(
    issue: Mapping[str, Any],
    cells: Mapping[int, str],
    submitted: Any,
) -> list[dict[str, Any]]:
    """The steps and answer sentences one finding names, in order."""

    text = f"{issue.get('evidence') or ''}\n{issue.get('detail') or ''}"
    refs: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for match in _CELLS.finditer(text):
        for raw in _NUMBER.findall(match.group("numbers")):
            index = int(raw)
            if index not in cells or ("cell", index) in seen:
                continue
            seen.add(("cell", index))
            refs.append(
                {
                    "kind": "cell",
                    "cell_index": index,
                    "label": activity_title(cells[index], index),
                }
            )
    structures = _structures(submitted)
    for match in _PATH.finditer(text):
        path = (match.group("key"), int(match.group("index")))
        if ("answer", path) in seen:
            continue
        ref = _answer_ref(path[0], path[1], structures)
        if ref is not None:
            seen.add(("answer", path))
            refs.append(ref)
    return refs[:MAX_REFS]


def attach_refs(
    issues: Any,
    execution: Iterable[Mapping[str, Any]],
    submitted: Any,
) -> None:
    """Give each finding its ``refs`` (only when it names something real)."""

    if not isinstance(issues, list):
        return
    cells: dict[int, str] = {}
    for cell in execution:
        index = cell.get("cell_index")
        if isinstance(index, int) and not isinstance(index, bool):
            cells[index] = str(cell.get("source") or "")
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        refs = finding_refs(issue, cells, submitted)
        if refs:
            issue["refs"] = refs


__all__ = ["MAX_REFS", "attach_refs", "finding_refs"]
