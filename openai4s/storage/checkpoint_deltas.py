"""How the state of a checkpoint is stored: as the difference from an earlier one.

A checkpoint has the whole state of its session. Its recovery recipe holds the code
of every Cell before it, and there is a checkpoint for every Cell, so while each one
was stored whole a session took space with the square of the number of its Cells.
Since schema 55 a row names in ``state_base_id`` the checkpoint that it builds
on, and its :data:`STATE_COLUMNS` hold what to change in the state of that one. Where
that column is NULL the row holds the state itself, as every row of an earlier
release does.

The state in a row is never written again, and the rows of a session are only
deleted together, so what a row builds on stays. When it cannot be read all the same,
neither can the row: :class:`CheckpointUnreadable` is raised. An empty state in its
place would, for one, take the permission rules of the session away when the
checkpoint is opened.
"""

from __future__ import annotations

import json
import sqlite3
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: What a checkpoint has of the state of its session, and what can be large.
STATE_COLUMNS = (
    "artifact_versions",
    "generation_refs",
    "capability_state",
    "permission_state",
    "recovery_recipe",
)

_encode = json.JSONEncoder(
    ensure_ascii=False, sort_keys=True, separators=(",", ":")
).encode


class CheckpointUnreadable(ValueError):
    """A checkpoint, or one that it builds on, is damaged or missing."""


def difference(base: Any, value: Any) -> dict[str, Any] | None:
    """What to change in ``base`` to get ``value``; None when they are the same.

    Both are what JSON text decodes to, and so is the answer. It is one of:

    * ``{"set": value}``: another value;
    * ``{"drop": [key], "keys": {key: change}}``: an object of which some keys are
      gone and others are changed or new;
    * ``{"items": [piece]}``: a list, put together from pieces. ``[start, count]`` is
      a part of the old list, ``{"new": [item]}`` are items that it does not have.
    """

    if type(base) is dict and type(value) is dict:
        drop = [key for key in base if key not in value]
        keys = {}
        for key, item in value.items():
            change = difference(base[key], item) if key in base else {"set": item}
            if change is not None:
                keys[key] = change
        return {"drop": drop, "keys": keys} if drop or keys else None
    if type(base) is list and type(value) is list:
        return _list_difference(base, value)
    return None if _mark(base) == _mark(value) else {"set": value}


def _list_difference(base: list[Any], value: list[Any]) -> dict[str, Any] | None:
    old = [_mark(item) for item in base]
    new = [_mark(item) for item in value]
    if old == new:
        return None
    first: dict[str, int] = {}
    for place, mark in enumerate(old):
        first.setdefault(mark, place)
    pieces: list[Any] = []
    after = len(old)  # the place in the old list that follows the part being copied
    for item, mark in zip(value, new):
        if after < len(old) and old[after] == mark:
            pieces[-1][1] += 1
        elif mark in first:
            after = first[mark]
            pieces.append([after, 1])
        else:
            after = len(old)
            if pieces and type(pieces[-1]) is dict:
                pieces[-1]["new"].append(item)
            else:
                pieces.append({"new": [item]})
            continue
        after += 1
    return {"items": pieces}


def _mark(value: Any) -> str:
    """Text that two values share only when they are the same JSON.

    ``==`` does not tell ``1`` from ``1.0`` and ``true``.
    """

    return '"' + value if type(value) is str else _encode(value)


def applied(base: Any, change: Mapping[str, Any] | None) -> Any:
    """``base`` with a :func:`difference` made in it.

    ``base`` stays as it is, and the answer shares with it what is the same in both.
    """

    if change is None:
        return base
    if "set" in change:
        return change["set"]
    if "keys" in change:
        result = dict.copy(base)
        for key in change["drop"]:
            del result[key]
        for key, inner in change["keys"].items():
            result[key] = applied(result.get(key), inner)
        return result
    items: list[Any] = []
    for piece in change["items"]:
        if type(piece) is dict:
            items.extend(piece["new"])
            continue
        start, count = piece
        part = base[start : start + count]
        if start < 0 or len(part) != count:
            raise ValueError("a part of the list is missing")
        items.extend(part)
    return items


class CheckpointStates:
    """Reads and encodes the state of the checkpoints of one database.

    It keeps the last few states that it came across, since the next one asked for
    mostly builds on one of them. So one object is for one thread at a time. It takes
    the ``lock`` of the connection only to read a row. ``columns`` are those that the
    caller wants.
    """

    _KEPT = 4
    #: To read one more row takes about as long as this many characters more of it.
    _ROW_COST = 1000

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        columns: Sequence[str] = STATE_COLUMNS,
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._columns = tuple(columns)
        self._select = (
            "SELECT "
            + ",".join(
                ("checkpoint_id", "root_frame_id", "state_base_id", *self._columns)
            )
            + " FROM session_checkpoints WHERE checkpoint_id=?"
        )
        #: The state of a checkpoint, and what it takes to read all the changes that
        #: lead to it from the last one that is stored whole.
        self._kept: OrderedDict[str, tuple[dict[str, Any], int]] = OrderedDict()

    def read(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """The state of a checkpoint row that builds on another one, by column.

        The answer is the caller's own, in the order that the whole text has.
        """

        if not self._columns:
            return {}
        state, _cost = self._state(row)
        return {column: _own(state[column]) for column in self._columns}

    def encode(
        self,
        checkpoint_id: str,
        whole: Mapping[str, str],
        *,
        root_frame_id: str,
        candidates: Iterable[Any],
    ) -> tuple[str | None, dict[str, str]]:
        """What to store for a new checkpoint: what it builds on, and its columns.

        ``whole`` is the canonical JSON of each column. The first of the
        ``candidates`` that is a checkpoint of the session is what it builds on. The
        state is stored whole when there is none, and when the changes would not
        make it smaller or would take longer to read than twice the state itself:
        the session still takes space in proportion to its Cells, and to read a
        checkpoint never depends on how many there are, only on how large it is.
        """

        # One that was deleted, or never committed, may have had the same id.
        self._kept.pop(checkpoint_id, None)
        stored = None, dict(whole)
        for candidate in candidates:
            base = self._row(candidate) if isinstance(candidate, str) else None
            if base is not None and base["root_frame_id"] == root_frame_id:
                break
        else:
            return stored
        try:
            before, cost = self._state(base)
        except CheckpointUnreadable:
            return stored  # what comes after it can be read again
        changes = {
            column: difference(before[column], json.loads(whole[column]))
            for column in self._columns
        }
        columns = {column: _encode(change) for column, change in changes.items()}
        size = sum(map(len, whole.values()))
        taken = sum(map(len, columns.values()))
        if taken >= size or cost + max(taken, self._ROW_COST) >= 2 * size:
            return stored
        if any(
            _encode(applied(before[column], change)) != whole[column]
            for column, change in changes.items()
        ):
            return stored
        return str(base["checkpoint_id"]), columns

    def _row(self, checkpoint_id: Any) -> Mapping[str, Any] | None:
        with self._lock:
            return self._connection.execute(self._select, (checkpoint_id,)).fetchone()

    def _state(self, row: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        wanted = str(row["checkpoint_id"])
        changed: list[Mapping[str, Any]] = []
        passed = {wanted}
        while (
            row["checkpoint_id"] not in self._kept and row["state_base_id"] is not None
        ):
            changed.append(row)
            base = self._row(row["state_base_id"])
            if base is None or base["checkpoint_id"] in passed:
                raise CheckpointUnreadable(
                    f"checkpoint {wanted} cannot be read: "
                    f"{row['state_base_id']}, which it builds on, is missing"
                )
            passed.add(base["checkpoint_id"])
            row = base
        try:
            if row["checkpoint_id"] in self._kept:
                state, cost = self._kept[row["checkpoint_id"]]
            else:
                state, cost = self._decoded(row), 0
            for row in reversed(changed):
                change = self._decoded(row)
                state = {
                    column: applied(state[column], change[column])
                    for column in self._columns
                }
                taken = sum(len(row[column]) for column in self._columns)
                cost += max(taken, self._ROW_COST)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
            raise CheckpointUnreadable(
                f"checkpoint {wanted} cannot be read: {row['checkpoint_id']} is damaged"
            ) from error
        self._kept[wanted] = state, cost
        self._kept.move_to_end(wanted)
        while len(self._kept) > self._KEPT:
            self._kept.popitem(last=False)
        return state, cost

    def _decoded(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return {column: json.loads(row[column]) for column in self._columns}


def add_state_base(connection: sqlite3.Connection) -> None:
    """Add the column that says what a checkpoint builds on (migration 55).

    The checkpoints that are there hold the whole state. They keep NULL in it and
    are not touched. A new database has no table yet: its repository creates it with
    the column.
    """

    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(session_checkpoints)")
    }
    if columns and "state_base_id" not in columns:
        connection.execute(
            "ALTER TABLE session_checkpoints ADD COLUMN state_base_id TEXT"
        )


def with_state(
    connection: sqlite3.Connection, lock: Any, row: Mapping[str, Any]
) -> Mapping[str, Any]:
    """A checkpoint row whose state columns can be read without its base.

    One that is stored whole is returned as it is, with the JSON text of each. In
    any other they are decoded.
    """

    if row["state_base_id"] is None:
        return row
    return {**dict(row), **CheckpointStates(connection, lock).read(row)}


def _own(value: Any) -> Any:
    if type(value) is dict:
        return {key: _own(value[key]) for key in sorted(value)}
    if type(value) is list:
        return [_own(item) for item in value]
    return value


__all__ = [
    "STATE_COLUMNS",
    "CheckpointStates",
    "CheckpointUnreadable",
    "add_state_base",
    "applied",
    "difference",
    "with_state",
]
