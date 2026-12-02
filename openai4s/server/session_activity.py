"""What a running session is doing now, for the home page's Running card (H-87).

The card said "active now" whatever the turn was doing, although the hub
already keeps the turn's live window: the Cells that started and have not
finished (``active_cells``), and the semantic steps the host emitted
(``step`` / ``step_update``). This reads that window and nothing else -- no
database, no kernel, no provider -- so a session list can ask it per running
row.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: A card line, not a paragraph.
TITLE_CHARS = 160


def _title(value: Any) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    return text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1] + "…"


def _started(event: Mapping[str, Any]) -> int:
    try:
        return int(event.get("started_at") or 0)
    except (TypeError, ValueError):
        return 0


def _cell_id(event: Mapping[str, Any]) -> str:
    return str(event.get("producing_cell_id") or event.get("cell_id") or "")


def current_step(buf: Mapping[str, Any] | None) -> dict[str, str] | None:
    """The live turn's current step as ``{"kind", "title"}``, or None.

    The newest thing that started and has not ended: a host step without a
    settling ``step_update``, or a Cell still in ``active_cells`` (a host
    step a Cell makes, such as a shell command waiting for approval, is
    newer than the Cell and more precise). None while the model is choosing
    its next action, and for a window that is not running.
    """
    if not isinstance(buf, Mapping) or not buf.get("running"):
        return None
    active = buf.get("active_cells")
    active = active if isinstance(active, Mapping) else {}
    settled: set[str] = set()
    for event in reversed(list(buf.get("events") or ())):
        if not isinstance(event, Mapping):
            continue
        kind = event.get("type")
        if kind == "notebook_cell_start" and _cell_id(event) in active:
            title = _title(event.get("title"))
            if title:
                return {"kind": "cell", "title": title}
            continue
        step_id = str(event.get("step_id") or "")
        if not step_id:
            continue
        if kind == "step_update" and str(event.get("status") or "running") != (
            "running"
        ):
            settled.add(step_id)
        elif kind == "step" and step_id not in settled:
            title = _title(event.get("title"))
            if title:
                return {"kind": "step", "title": title}
    # The window keeps every active Cell's start, but read the Cells
    # themselves too rather than trust that: the newest one started.
    cells = [event for event in active.values() if isinstance(event, Mapping)]
    # A tie on the start time goes to the later start (insertion order).
    ordered = sorted(enumerate(cells), key=lambda pair: (_started(pair[1]), pair[0]))
    for _index, event in reversed(ordered):
        title = _title(event.get("title"))
        if title:
            return {"kind": "cell", "title": title}
    return None


def current_step_for(hub: Any, root_frame_id: str) -> dict[str, str] | None:
    """Ask ``hub`` for a session's current step; None if it cannot say.

    A status read never fails a request: a hub without a live window (a
    test double, an older composition) answers None.
    """
    read = getattr(hub, "current_step", None)
    if not callable(read):
        return None
    try:
        value = read(root_frame_id)
    except Exception:  # noqa: BLE001 - a display read never fails the list
        return None
    return value if isinstance(value, dict) else None


__all__ = ["TITLE_CHARS", "current_step", "current_step_for"]
