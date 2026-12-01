"""G-107: offer to save a reusable piece of work as a Skill.

The workbench has "Save as skill", but nothing pointed at it when a task was
plainly reusable (a plate layout processed end to end, a pipeline over the
user's own files). After a completed turn that looks reusable the final
answer carries ``skill_suggestion``; the workbench shows a chip under the
answer that opens the existing Save as skill editor. Nothing is saved
automatically.

Reusable means the model said so (``reusable: true`` in its completion), or,
without that, the turn ran at least :data:`MIN_CELLS` cells that succeeded
and worked on input files (attachments, or files its cells read).
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

MIN_CELLS = 3


def _output(completion: Any) -> Mapping[str, Any]:
    spec = completion if isinstance(completion, Mapping) else {}
    output = spec.get("output", completion)
    return output if isinstance(output, Mapping) else {}


def _listed(value: Any) -> bool:
    """Whether a stored list column (a list or its JSON text) is non-empty."""

    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except (TypeError, ValueError):
            return False
    return isinstance(value, list) and bool(value)


def decide(
    completion: Any, cells: Iterable[Mapping[str, Any]], *, had_inputs: bool
) -> dict[str, Any] | None:
    """``{"reason": "model" | "repeatable", "cells": n}`` or None."""

    flag = _output(completion).get("reusable")
    if flag is False:
        return None
    ok = [
        cell
        for cell in cells
        if isinstance(cell, Mapping)
        and not cell.get("error")
        and str(cell.get("status") or "ok") in {"ok", "done", "completed", "success"}
    ]
    if flag is True:
        return {"reason": "model", "cells": len(ok)}
    read_files = any(_listed(cell.get("files_read")) for cell in ok)
    if len(ok) >= MIN_CELLS and (had_inputs or read_files):
        return {"reason": "repeatable", "cells": len(ok)}
    return None


def stored(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """The suggestion a stored assistant row carries, re-typed for REST."""

    metadata = message.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata or "{}")
        except (TypeError, ValueError):
            return None
    raw = metadata.get("skill_suggestion") if isinstance(metadata, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    reason = str(raw.get("reason") or "")
    if reason not in {"model", "repeatable"}:
        return None
    cells = raw.get("cells")
    return {
        "reason": reason,
        "cells": cells if isinstance(cells, int) and 0 <= cells < 10_000 else 0,
    }


__all__ = ["MIN_CELLS", "decide", "stored"]
