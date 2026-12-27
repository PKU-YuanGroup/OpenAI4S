"""The branches of the background Cells that an earlier release recorded.

Up to 1.0.4 nothing said on which branch a background Cell ran, and every one was
listed on the first branch of its session. Since schema 53 its row in the execution
log says it. For the rows from before, this module finds the branch in other records
and corrects the checkpoints that were made while the Cells were listed elsewhere.
Migration 53 does it to a database, and the import does it to a session package that
an earlier release exported.
"""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from openai4s.execution.dependencies import BACKGROUND_KERNEL_ID, ran_in_own_kernel


def background_cell_branches(
    cells: Iterable[Mapping[str, Any]],
    messages: Iterable[Mapping[str, Any]],
    attempts: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """On which branch the background Cells ran, by Cell id.

    Two records say it:

    * The message about the end of a job that the agent started (1.0.3 and later)
      is on the branch of the job.
    * A job that a person started ran on the branch of the Cell with the next lower
      number. That is the Cell that started it or a later one, and a session cannot
      change its branch while a job runs.

    A job that neither is about has no entry in the answer. A job that came with a
    session package has none either: the import gave it a new id. The checkpoints
    that came with it do not say when they were made, so :func:`moved_checkpoints`
    could not correct them.

    ``messages`` have a ``branch_id`` and ``metadata``. ``attempts`` have the
    ``producing_cell_id`` and ``state_revision`` of their Cell and the ``branch_id``
    of their action group.
    """

    ended: dict[str, str] = {}
    for message in messages:
        job = _mapping(message.get("metadata")).get("background_exec")
        exec_id = job.get("exec_id") if isinstance(job, Mapping) else None
        if isinstance(exec_id, str) and message.get("branch_id"):
            ended[exec_id] = str(message["branch_id"])
    numbered = sorted(
        (attempt["state_revision"], str(attempt["branch_id"]))
        for attempt in attempts
        if type(attempt.get("state_revision")) is int and attempt.get("branch_id")
    )
    attempted = {str(attempt.get("producing_cell_id")) for attempt in attempts}
    branches: dict[str, str] = {}
    for cell in cells:
        cell_id = str(cell.get("producing_cell_id"))
        if (
            not ran_in_own_kernel(cell)
            or cell_id in attempted
            or not cell_id.startswith("exec-")
        ):
            continue
        number = cell.get("state_revision")
        if cell_id in ended:
            branches[cell_id] = ended[cell_id]
        elif cell.get("origin") == "user" and type(number) is int:
            before = bisect_left(numbered, (number,))
            if before:
                branches[cell_id] = numbered[before - 1][1]
    return branches


def moved_checkpoints(
    checkpoints: Sequence[Mapping[str, Any]],
    cells: Iterable[Mapping[str, Any]],
    attempts: Iterable[Mapping[str, Any]],
    branches: Mapping[str, str],
    *,
    first_branch: str,
) -> list[dict[str, Any]]:
    """The checkpoints that end at another Cell now that the Cells have moved.

    A checkpoint names the last Cell that its branch had. A revert also names the
    last one that it took back. While the first branch had the background Cells of
    every branch and no other branch had any, such a number could be

    * too low on another branch. Then a branch that starts at the checkpoint, and
      this branch after a revert to it, would be without the jobs that had ended by
      then, and a job that a revert took back would be listed again.
    * the number of a Cell on the first branch that is now on another one.

    ``branches`` is the answer of :func:`background_cell_branches`, and ``cells`` and
    ``attempts`` are those it was made from. The answer of this function has copies
    of the checkpoints to be changed, with the right numbers.
    """

    if all(branch_id == first_branch for branch_id in branches.values()):
        return []
    ran_on: dict[str, set[str]] = {}
    for attempt in attempts:
        if attempt.get("branch_id"):
            ids = ran_on.setdefault(str(attempt.get("producing_cell_id")), set())
            ids.add(str(attempt["branch_id"]))
    numbers: dict[str, list[int]] = {}
    ended: dict[str, list[tuple[int, int]]] = {}
    for cell in cells:
        cell_id, number = str(cell.get("producing_cell_id")), cell.get("state_revision")
        if type(number) is not int:
            continue
        moved_to = branches.get(cell_id, first_branch)
        for branch_id in ran_on.get(cell_id, {moved_to}):
            numbers.setdefault(branch_id, []).append(number)
        if moved_to != first_branch and type(cell.get("created_at")) is int:
            ended.setdefault(moved_to, []).append((cell["created_at"], number))
    for own in numbers.values():
        own.sort()
    for jobs in ended.values():
        jobs.sort()
        highest = 0
        for index, (at, number) in enumerate(jobs):
            highest = max(highest, number)
            jobs[index] = (at, highest)

    def last_cell(checkpoint: Mapping[str, Any], number: Any) -> int:
        """The Cell to name for ``number``: the last one that the branch had then."""

        branch_id, made = str(checkpoint.get("branch_id")), checkpoint.get("created_at")
        own, jobs = numbers.get(branch_id, []), ended.get(branch_id, [])
        upto = bisect_right(own, number) if type(number) is int else 0
        before = bisect_right(jobs, (made, math.inf)) if type(made) is int else 0
        return max(own[upto - 1] if upto else 0, jobs[before - 1][1] if before else 0)

    known = {str(item.get("checkpoint_id")): item for item in checkpoints}
    details = {key: _mapping(item.get("metadata")) for key, item in known.items()}
    covers: dict[str, int] = {}

    def covered(key: str) -> int:
        """The last Cell of a checkpoint. A revert has that of the one it went to."""

        way, seen = [key], {key}
        while way[-1] not in covers:
            back_to = str(details[way[-1]].get("reverted_to"))
            if back_to in known and back_to not in seen:
                way.append(back_to)
                seen.add(back_to)
            else:
                target = known[way[-1]]
                covers[way[-1]] = last_cell(target, target.get("cell_cursor"))
        covers.update(dict.fromkeys(way, covers[way[-1]]))
        return covers[key]

    changed = []
    for key, checkpoint in known.items():
        new: dict[str, Any] = {}
        if covered(key) != (checkpoint.get("cell_cursor") or 0):
            new["cell_cursor"] = covered(key)
        projection = _mapping(details[key].get("history_projection"))
        resume = _mapping(projection.get("resume_cursors"))
        taken_back = resume.get("cell_cursor")
        if type(taken_back) is int and last_cell(checkpoint, taken_back) != taken_back:
            resume["cell_cursor"] = last_cell(checkpoint, taken_back)
            projection["resume_cursors"] = resume
            new["metadata"] = {**details[key], "history_projection": projection}
        if new:
            changed.append({**checkpoint, **new})
    return changed


def record_background_cell_branches(conn: sqlite3.Connection) -> None:
    """Migration 53: write what the two functions above say into the database.

    A session without a second branch is left as it is.
    """

    def rows(query: str, value: str) -> list[dict[str, Any]]:
        cursor = conn.execute(query, (value,))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    # A new database gets its table of branches after its migrations.
    tables = "SELECT name FROM sqlite_master WHERE type='table' AND name=?"
    if not rows(tables, "session_branches"):
        return
    for session in rows(
        "SELECT DISTINCT e.root_frame_id FROM execution_log AS e "
        "JOIN session_branches AS b ON b.root_frame_id=e.root_frame_id "
        "WHERE e.kernel_id=? AND b.branch_id<>b.root_frame_id",
        BACKGROUND_KERNEL_ID,
    ):
        root = session["root_frame_id"]
        cells = rows(
            "SELECT producing_cell_id,kernel_id,origin,generation_id,created_at,"
            "COALESCE(state_revision,cell_index) AS state_revision "
            "FROM execution_log WHERE root_frame_id=?",
            root,
        )
        messages = rows(
            "SELECT branch_id,metadata FROM messages WHERE root_frame_id=? "
            "AND metadata LIKE '%\"background_exec\"%'",
            root,
        )
        attempts = rows(
            "SELECT a.producing_cell_id,a.state_revision,g.branch_id "
            "FROM execution_attempts AS a "
            "JOIN action_groups AS g ON g.group_id=a.group_id "
            "WHERE g.root_frame_id=?",
            root,
        )
        branches = background_cell_branches(cells, messages, attempts)
        conn.executemany(
            "UPDATE execution_log SET branch_id=? WHERE producing_cell_id=?",
            [(branch_id, cell_id) for cell_id, branch_id in branches.items()],
        )
        checkpoints = rows(
            "SELECT checkpoint_id,branch_id,cell_cursor,metadata,created_at "
            "FROM session_checkpoints WHERE root_frame_id=?",
            root,
        )
        conn.executemany(
            "UPDATE session_checkpoints SET cell_cursor=?,metadata=? "
            "WHERE checkpoint_id=?",
            [
                (
                    checkpoint["cell_cursor"],
                    _text(checkpoint["metadata"]),
                    checkpoint["checkpoint_id"],
                )
                for checkpoint in moved_checkpoints(
                    checkpoints, cells, attempts, branches, first_branch=root
                )
            ],
        )


def _mapping(value: Any) -> dict[str, Any]:
    """A copy of a JSON object, read from its text if need be. Else an empty one."""

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _text(metadata: Any) -> str:
    """The metadata of a checkpoint as the snapshots keep it."""

    if isinstance(metadata, str):
        return metadata
    return json.dumps(
        metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
