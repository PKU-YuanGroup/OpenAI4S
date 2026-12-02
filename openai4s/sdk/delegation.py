"""Delegation results that print as a compact table (G-71).

``host.delegate(...)`` returned a plain dict (a list of them for a fan-out),
so ``print(results)`` -- or a cell ending in ``results`` -- put the whole
envelope into the cell's output: 156 lines of ``child_id``, ``stop_reason``,
``environment``, ``artifact_evidence`` … for three children, which the model
then had to read back and the user scrolled past in the Notebook.

The result is still that dict and that list, so ``result["task_status"]``,
``result.get("output")``, iteration, ``len`` and ``json.dumps(result)`` are
unchanged. Only its *printed* form is new: one row per child with its name,
status, stop reason, turns, artifact count and a one-line output.
``result.raw`` is a plain copy for code that wants the full structure
printed anyway.

Stdlib only: this module is imported inside the kernel worker.
"""

from __future__ import annotations

import json
from typing import Any

#: Widest a column is allowed to grow, in characters.
_WIDTHS = {"name": 28, "status": 10, "stop": 12, "turns": 7, "artifacts": 9}
_OUTPUT_WIDTH = 72


def _one_line(value: Any, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _name(child: dict) -> str:
    for key in ("title", "name", "child_id"):
        value = child.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return "?"


def _status(child: dict) -> str:
    return str(child.get("task_status") or child.get("status") or "?")


def _turns(child: dict) -> str:
    turns, limit = child.get("turns"), child.get("max_turns")
    if turns is None:
        return "-"
    return f"{turns}/{limit}" if limit else str(turns)


def _artifacts(child: dict) -> str:
    items = child.get("artifacts")
    return str(len(items)) if isinstance(items, list) else "-"


def _summary(child: dict) -> str:
    """The child's own words, in one line: its error first, then its output."""
    if child.get("error"):
        return "error: " + _one_line(child["error"], _OUTPUT_WIDTH)
    final = child.get("final_message")
    if isinstance(final, str) and final.strip():
        return _one_line(final, _OUTPUT_WIDTH)
    output = child.get("output")
    if isinstance(output, dict):
        for key in ("summary", "text", "message", "result"):
            value = output.get(key)
            if isinstance(value, str) and value.strip():
                return _one_line(value, _OUTPUT_WIDTH)
    if output is None or output == "" or output == {}:
        return "-"
    if isinstance(output, str):
        return _one_line(output, _OUTPUT_WIDTH)
    try:
        return _one_line(
            json.dumps(output, ensure_ascii=False, default=str), _OUTPUT_WIDTH
        )
    except (TypeError, ValueError):
        return _one_line(output, _OUTPUT_WIDTH)


def table(children: list) -> str:
    """The compact table for one or more child results."""
    rows = [
        [
            _one_line(_name(child), _WIDTHS["name"]),
            _one_line(_status(child), _WIDTHS["status"]),
            _one_line(child.get("stop_reason") or "-", _WIDTHS["stop"]),
            _turns(child),
            _artifacts(child),
            _summary(child),
        ]
        for child in children
        if isinstance(child, dict)
    ]
    header = ["name", "status", "stop", "turns", "artifacts", "output"]
    widths = [
        max(len(header[index]), *(len(row[index]) for row in rows)) if rows else 0
        for index in range(len(header) - 1)
    ]

    def line(cells: list[str]) -> str:
        head = "  ".join(cell.ljust(width) for cell, width in zip(cells, widths))
        return (head + "  " + cells[-1]).rstrip()

    count = len(rows)
    title = "1 sub-agent" if count == 1 else f"{count} sub-agents"
    done = sum(
        1
        for child in children
        if isinstance(child, dict) and _status(child) == "completed"
    )
    lines = [f"{title} · {done} completed", line(header)]
    lines.extend(line(row) for row in rows)
    lines.append(
        "(each row is a dict: read ['output'], ['limitations'], ['artifacts'] "
        "by key; .raw is the full structure)"
    )
    return "\n".join(lines)


class DelegationResult(dict):
    """One child's result envelope; prints as a one-row table."""

    def __repr__(self) -> str:
        return table([self])

    __str__ = __repr__

    def _repr_pretty_(self, printer: Any, cycle: bool) -> None:  # IPython
        printer.text("DelegationResult(...)" if cycle else repr(self))

    @property
    def raw(self) -> dict:
        """The full envelope as a plain dict."""
        return dict(self)


class DelegationResults(list):
    """A fan-out's results, in call order; prints as a table."""

    def __repr__(self) -> str:
        return table(list(self))

    __str__ = __repr__

    def _repr_pretty_(self, printer: Any, cycle: bool) -> None:  # IPython
        printer.text("DelegationResults(...)" if cycle else repr(self))

    @property
    def raw(self) -> list:
        """The full envelopes as plain dicts."""
        return [dict(item) if isinstance(item, dict) else item for item in self]


def wrap(result: Any) -> Any:
    """A delegation answer as its printable form; anything else unchanged."""
    if isinstance(result, list):
        return DelegationResults(
            DelegationResult(item) if isinstance(item, dict) else item
            for item in result
        )
    if isinstance(result, dict) and ("child_id" in result or "task_status" in result):
        return DelegationResult(result)
    return result


__all__ = ["DelegationResult", "DelegationResults", "table", "wrap"]
