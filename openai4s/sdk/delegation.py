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

R4-LEAD-4: under the rows the table names the keys of each child's output,
as they are typed. The hint said to read ``['output']`` by key and no line
said which keys, so a parent that had asked for ``twentieth_prime`` and got
``metrics`` {``'Twentieth prime'``} learned it from two failed cells.

Stdlib only: this module is imported inside the kernel worker.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

#: Widest a column is allowed to grow, in characters.
_WIDTHS = {"name": 28, "status": 10, "stop": 12, "turns": 7, "artifacts": 9}
_OUTPUT_WIDTH = 72

#: R4-LEAD-4: how much of an output's keys the table spells out. A cut of
#: keys, inner keys, shapes or names says how many were left out; a key cut
#: to _KEY_WIDTH and a line cut to _KEYS_WIDTH are marked by "…" with no
#: count (R5-REV-9).
_KEY_WIDTH = 40
_KEYS_SHOWN = 12
_INNER_KEYS_SHOWN = 6
_KEYS_WIDTH = 320
_SHAPES_SHOWN = 4
_NAMES_SHOWN = 3


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _one_line(value: Any, limit: int) -> str:
    return _cut(" ".join(str(value).split()), limit)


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
        try:
            text = json.dumps(output, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(output)
    except RecursionError:
        # R4-LEAD-5: nested deeper than the interpreter recurses. This is a
        # repr: raising here made `print(result)` raise.
        return "(nested too deep to show on one line)"
    return _one_line(text, _OUTPUT_WIDTH)


def _keys(mapping: dict, shown: int, inner: bool) -> str:
    """A dict's keys as they are typed, in its own order; one level down for
    a key that holds a dict."""
    parts = []
    for key in itertools.islice(mapping, shown):
        text = repr(key)
        if len(text) > _KEY_WIDTH:
            # Its closing quote stays, so a cut key still reads as a key.
            text = text[: _KEY_WIDTH - 2] + "…" + text[-1]
        value = mapping[key]
        if inner and isinstance(value, dict) and value:
            text += " {" + _keys(value, _INNER_KEYS_SHOWN, False) + "}"
        parts.append(text)
    if len(mapping) > shown:
        parts.append(f"… +{len(mapping) - shown}")
    return ", ".join(parts)


def _structure(output: dict) -> tuple:
    """Every key of an output as typed, in order, with the keys one level
    below a key that holds a dict: what two outputs must share to be alike."""
    return tuple(
        (repr(key), tuple(map(repr, value)) if isinstance(value, dict) else ())
        for key, value in output.items()
    )


def _output_keys(children: list) -> list[str]:
    """One line per distinct set of output keys, with whose it is unless every
    row answered alike (R4-LEAD-4).

    R5-REV-9: children are grouped by all of their keys, not by the cut text,
    so outputs that differ past a cut are never one nameless line. A line
    whose cut text repeats one above it says that they differ in what was cut.
    """
    shapes: dict[tuple, tuple[str, list[str]]] = {}
    rows = 0
    for child in children:
        if not isinstance(child, dict):
            continue
        rows += 1
        output = child.get("output")
        if isinstance(output, dict) and output:
            structure = _structure(output)
            if structure not in shapes:
                text = _cut(_keys(output, _KEYS_SHOWN, True), _KEYS_WIDTH)
                shapes[structure] = (text, [])
            shapes[structure][1].append(_one_line(_name(child), _WIDTHS["name"]))
    lines = []
    shown: set[str] = set()
    for text, names in itertools.islice(shapes.values(), _SHAPES_SHOWN):
        whose = ""
        if len(shapes) > 1 or len(names) < rows:
            whose = " · " + ", ".join(names[:_NAMES_SHOWN])
            if len(names) > _NAMES_SHOWN:
                whose += f", +{len(names) - _NAMES_SHOWN}"
        line = f"output keys{whose}: {text}"
        if text in shown:
            line += " (differs from a line above in what was cut)"
        shown.add(text)
        lines.append(line)
    if len(shapes) > _SHAPES_SHOWN:
        lines.append(
            f"output keys: … +{len(shapes) - _SHAPES_SHOWN} more shapes "
            "(read each row's ['output'])"
        )
    return lines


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
    lines.extend(_output_keys(children))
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
