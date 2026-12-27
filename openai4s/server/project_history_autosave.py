"""Coalesced, non-blocking saves of durable Web sessions to project archives."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, NamedTuple


class _Lane:
    """The saves of one project into one folder, which follow each other."""

    __slots__ = (
        "project_id",
        "folder",
        "roots",
        "complete",
        "handed",
        "settled",
        "parts",
    )

    def __init__(self, project_id: str, folder: str) -> None:
        self.project_id = project_id
        self.folder = folder
        self.roots: set[str] = set()  # The sessions to save next.
        self.complete = False
        # The newest change it was handed, and the newest one it has saved.
        self.handed = 0
        self.settled = 0
        # What became of each session last, and of the settings (""), with the
        # newest change that this covers.
        self.parts: dict[str, tuple[int, dict[str, Any]]] = {}

    def covers(self, part: str) -> int:
        return self.parts[part][0] if part in self.parts else 0


class _Request(NamedTuple):
    """Somebody waits until a change is saved, and all before it."""

    sequence: int
    project_id: str  # "" for every project.
    part: str | None  # A session, "" for the settings, None for everything.
    # The workspace and the branch of every session that it stops.
    places: dict[str, tuple[Path, str]]


class ProjectHistoryAutosave:
    """Lazy writers; producers enqueue identities without touching the DB.

    Saves follow durable boundaries, not every mutation: the end of an
    execution (an agent turn, a REPL cell, a lifecycle operation), an HTTP
    Artifact mutation, a rename, a branch switch. Cells and Artifact captures
    inside a running turn are archived once, by the turn's terminal
    ``execution_state``; snapshotting on each of them made a single turn
    publish many revisions. Repeated boundaries collapse into one batch, and
    one arriving while a batch runs remains queued for the next pass. Flush
    waits for an exact queue generation rather than guessing that an empty
    queue means saved.

    A folder may be on a drive that stopped answering; a call into it returns
    much later, or never. So one thread sorts the queue, reading the DB and no
    folder, and each project is saved by a thread of its own, its lane. Lanes
    take turns, or a sweep over many projects would slow every request down.
    A save that does not come back loses its turn. A project that a request
    waits for needs none, and saves what is waited for before the rest; while
    the daemon closes no project needs one. What became of a save is kept only
    while the project is still linked to the folder it was saved to.
    """

    EVENTS = frozenset(
        {
            "frame_update",
            "branch_activated",
            "branch_reverted",
            "auto_run_terminal",
        }
    )
    _TERMINAL = frozenset({"completed", "failed", "cancelled"})
    _SAVED = frozenset({"saved", "unchanged"})
    _STATUS_PREFIX = "project_history:autosave:"
    # Seconds one save may keep the others waiting for their turn.
    _patience = 1.0

    def __init__(
        self,
        service: Any,
        store: Any,
        *,
        workspace_for: Callable[[str], Path],
        placement_for: Callable[[str], tuple[Path, str]] | None = None,
        debounce_seconds: float = 0.25,
    ) -> None:
        self.service = service
        self.store = store
        self._workspace_for = workspace_for
        self._placement_for = placement_for
        self._debounce = max(0.0, debounce_seconds)
        # Never held while a folder or a workspace is touched. The DB may be
        # read and written under it, so nothing may wait for it from inside a
        # Store transaction.
        self._condition = threading.Condition()
        self._pending: dict[tuple[str, str], int] = {}
        self._issued = 0
        self._sorted = 0
        self._due = 0.0
        self._immediate = False
        self._closing = False
        self._stopping = False
        self._thread: threading.Thread | None = None
        # A lane is listed for as long as its thread runs, so a folder that
        # does not answer costs one thread, however often it is linked again.
        self._lanes: dict[tuple[str, str], _Lane] = {}
        self._turn: _Lane | None = None
        self._turn_ends = 0.0
        self._awaited: list[_Request] = []
        # Each outcome with the newest change it covers.
        self._results: dict[str, tuple[int, dict[str, Any]]] = {}
        self._project_results: dict[str, tuple[int, dict[str, Any]]] = {}
        # The settings sync alone: a sibling session's failure in the same
        # batch must not read as a failed settings archive.
        self._settings_results: dict[str, tuple[int, dict[str, Any]]] = {}
        self._errors: dict[str, dict[str, Any]] = {}
        # Initial discovery is one cheap query during composition; no worker
        # or filesystem save exists on installs with no bound project folders.
        try:
            self._enabled = {
                str(project["project_id"])
                for project in store.list_projects()
                if project.get("folder_path")
            }
        except Exception:
            self._enabled = set()

    def _enqueue(self, kind: str, identity: str, *, immediate: bool = False) -> int:
        with self._condition:
            if self._stopping or not self._enabled:
                return 0
            self._issued += 1
            if not self._pending:
                self._due = time.monotonic() + self._debounce
            self._pending[(kind, identity)] = self._issued
            self._immediate = self._immediate or immediate
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run,
                    name="openai4s-project-history",
                    daemon=True,
                )
                try:
                    self._thread.start()
                except Exception as error:
                    self._thread = None
                    self._fail(self._enabled, self._pending, self._issued, error)
                    self._pending.clear()
                    self._sorted = self._issued
            self._condition.notify_all()
            return self._issued

    def project_changed(
        self, project_id: str, folder_path: str | None, *, schedule: bool = True
    ) -> None:
        """Track the binding; ``schedule=False`` when the caller already
        queues exactly what it needs (one session, or the settings) rather
        than a re-snapshot of every session in the project."""
        with self._condition:
            # Two edits of a project can report here in the other order.
            if folder_path or self._folder(project_id):
                self._enabled.add(project_id)
            else:
                self._enabled.discard(project_id)
            # Nobody waits for the folder it was linked to any more.
            self._condition.notify_all()
        if folder_path and schedule:
            self._enqueue("project", project_id)

    def schedule_session(self, root_frame_id: str) -> None:
        if root_frame_id:
            self._enqueue("session", root_frame_id)

    def observe(self, root_frame_id: str, event: dict) -> None:
        kind = event.get("type")
        if kind == "execution_state":
            if event.get("status") in self._TERMINAL:
                self.schedule_session(root_frame_id)
        elif kind in self.EVENTS and not (
            # A turn starting changes nothing its end will not save.
            kind == "frame_update"
            and event.get("status") == "processing"
        ):
            self.schedule_session(root_frame_id)

    def schedule_all(self) -> None:
        self._enqueue("all", "")

    def _safe_error(self, error: BaseException) -> dict[str, Any]:
        # Do not copy arbitrary OS exception strings or file contents into
        # settings/status. The service itself supplies safe detailed errors.
        return {
            "state": "error",
            "error": f"Project history autosave failed ({type(error).__name__})",
        }

    def _folder(self, project_id: str, root: str = "") -> str:
        """Where a project, or one session of it, is saved to; "" if nowhere."""
        if root and self.store.get_frame(root) is None:
            return ""
        project = self.store.get_project(project_id) or {}
        return str(project.get("folder_path") or "")

    @staticmethod
    def _component(root: str) -> str:
        return "session:" + root if root else "settings"

    def _linked(self, lane: _Lane, root: str = "") -> bool:
        """Whether a lane, or one session of it, is still saved to its folder."""
        try:
            return self._folder(lane.project_id, root) == lane.folder
        except Exception:
            # The DB is unavailable; the save itself will say so.
            return True

    def _remember(
        self,
        project_id: str,
        result: dict[str, Any],
        *,
        component: str,
        parts: Mapping[str, bool] | None = None,
    ) -> None:
        """Only a successful retry of the failed component clears its error.

        ``parts`` come with a save of everything, and tell which of them are
        saved. They stand for the project then: what it failed with is over
        when the last of them is.
        """
        if result.get("code") == "project_history_session_changed":
            # Transient: the session moved on mid-snapshot (e.g. a running
            # turn's next checkpoint) and that event already queued a resave.
            return
        with self._condition:
            try:
                if not self._folder(project_id):
                    # Unlinked, or deleted together with its status row.
                    return
            except Exception:
                pass
            previous = self._errors.get(project_id)
            if previous is None:
                try:
                    raw = self.store.get_setting(self._STATUS_PREFIX + project_id)
                    parsed = json.loads(raw) if raw else {}
                    previous = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    previous = {}
            failures = dict(previous.get("failures") or {})
            if previous.get("state") == "error" and not failures:
                failures["project"] = {
                    key: value for key, value in previous.items() if key != "failures"
                }
            if result.get("state") == "error":
                failures[component] = {
                    "state": "error",
                    "error": str(
                        result.get("error") or "Project history autosave failed"
                    ),
                    "failed_at": int(time.time() * 1000),
                }
            elif result.get("state") in self._SAVED:
                whole = failures.pop(component, None)
                if parts is not None:
                    failures = {
                        part: failures.get(part) or whole
                        for part, saved in parts.items()
                        if part in failures or (whole and not saved)
                    }
            if failures:
                first = next(iter(failures.values()))
                state = {**first, "failures": failures}
            else:
                state = {"state": str(result.get("state") or "saved")}
            self._errors[project_id] = state
            try:
                self.store.set_setting(
                    self._STATUS_PREFIX + project_id, json.dumps(state)
                )
            except Exception:
                # Keep the in-memory result when the DB itself is unavailable.
                pass

    def forget_session(self, root_frame_id: str) -> None:
        """Drop a deleted session's remembered outcome."""
        with self._condition:
            self._results.pop(root_frame_id, None)
            for lane in self._lanes.values():
                lane.parts.pop(root_frame_id, None)

    def forget_project(self, project_id: str, roots: tuple[str, ...] = ()) -> None:
        """Drop a deleted project's outcomes and its persisted status row."""
        with self._condition:
            self._enabled.discard(project_id)
            for table in (self._project_results, self._settings_results, self._errors):
                table.pop(project_id, None)
            for root in roots:
                self._results.pop(root, None)
            self._condition.notify_all()
        try:
            self.store.delete_setting(self._STATUS_PREFIX + project_id)
        except Exception:
            # Best effort: a leftover row names a project that no longer exists.
            pass
        forget = getattr(self.service, "forget_project", None)
        if callable(forget):
            forget(project_id)

    def clear_error(self, project_id: str) -> None:
        """Clear after an explicit, successful full-project save only."""
        self._remember(project_id, {"state": "saved"}, component="project", parts={})

    def status(
        self, project_id: str, *, sessions: list[dict] | None = None
    ) -> dict[str, Any]:
        base = dict(self.service.status(project_id, sessions=sessions))
        if not base.get("enabled"):
            return base
        with self._condition:
            failure = self._errors.get(project_id)
        if failure is None:
            try:
                raw = self.store.get_setting(self._STATUS_PREFIX + project_id)
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict) and parsed.get("state") == "error":
                    failure = parsed
            except Exception:
                pass
        if failure and failure.get("state") == "error":
            base.update(
                {key: value for key, value in failure.items() if key != "failures"}
            )
        return base

    def _fail(
        self,
        projects: Iterable[str],
        pending: Iterable[tuple[str, str]],
        number: int,
        error: BaseException,
    ) -> None:
        """Nothing up to here was saved: tell the status, and whoever waits."""
        failure = self._safe_error(error)
        with self._condition:
            for kind, identity in pending:
                if kind == "session":
                    self._results[identity] = number, failure
            for pid in projects:
                self._project_results[pid] = number, failure
                self._settings_results[pid] = number, failure
                self._remember(pid, failure, component="project")

    def _lane(self, project_id: str, folder: str) -> _Lane:
        """The running lane of a project; the caller holds the condition."""
        lane = self._lanes.get((project_id, folder))
        if lane is None:
            lane = _Lane(project_id, folder)
            threading.Thread(
                target=self._run_lane,
                args=(lane,),
                name="openai4s-project-history-lane",
                daemon=True,
            ).start()
            self._lanes[project_id, folder] = lane
        return lane

    def _hand_over(self, pending: dict[tuple[str, str], int], number: int) -> None:
        """Sort what is pending into the lanes of its projects."""
        projects: dict[str, set[str]] = {}
        complete_projects: set[str] = set()
        for kind, identity in pending:
            if kind == "all":
                complete_projects.update(
                    str(project["project_id"])
                    for project in self.store.list_projects()
                    if project.get("folder_path")
                )
            elif kind == "project":
                complete_projects.add(identity)
            elif kind == "settings":
                projects.setdefault(identity, set())
            else:
                frame = self.store.get_frame(identity)
                if frame is not None:
                    pid = str(frame.get("project_id") or "")
                    projects.setdefault(pid, set()).add(identity)
        for pid in complete_projects:
            projects.setdefault(pid, set()).update(self.store.project_session_ids(pid))
        for pid, roots in projects.items():
            folder = self._folder(pid)
            if not folder:
                continue
            with self._condition:
                try:
                    lane = self._lane(pid, folder)
                except Exception as error:
                    sessions = [("session", root) for root in roots]
                    self._fail((pid,), sessions, number, error)
                    continue
                lane.roots |= roots
                lane.complete = lane.complete or pid in complete_projects
                lane.handed = number

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._pending and not self._stopping:
                    self._condition.wait()
                if not self._pending and self._stopping:
                    return
                delay = self._due - time.monotonic()
                if delay > 0 and not self._immediate and not self._stopping:
                    self._condition.wait(delay)
                    continue
                pending = self._pending
                self._pending = {}
                self._immediate = False
            number = max(pending.values())
            try:
                self._hand_over(pending, number)
            except Exception as error:
                # The DB could not be read to tell whose changes these are.
                self._fail(tuple(self._enabled), pending, number, error)
            finally:
                with self._condition:
                    self._sorted = number
                    self._condition.notify_all()

    def _run_lane(self, lane: _Lane) -> None:
        while True:
            with self._condition:
                if lane.settled >= lane.handed:
                    del self._lanes[lane.project_id, lane.folder]
                    return
                number, roots, complete = lane.handed, lane.roots, lane.complete
                lane.roots, lane.complete = set(), False
            try:
                self._save(lane, number, roots, complete)
            except Exception as error:
                sessions = [("session", root) for root in roots]
                self._fail((lane.project_id,), sessions, number, error)
            finally:
                with self._condition:
                    lane.settled = number
                    self._condition.notify_all()

    def _save(self, lane: _Lane, number: int, roots: set[str], complete: bool) -> None:
        settings = self._step(lane)
        if settings is None:
            return
        left = sorted(roots)
        while left:
            # One of its own each time, so that it ends whatever is asked for.
            for root in dict.fromkeys((*self._wanted(lane), left[0])):
                self._step(lane, root)
                if root in left:
                    left.remove(root)
        with self._condition:
            if not self._linked(lane):
                return
            outcomes = {part: outcome for part, (_, outcome) in lane.parts.items()}
            failed = next(
                (o for o in outcomes.values() if o.get("state") == "error"), None
            )
            # Each root keeps its own outcome: a sibling's failure must not
            # veto deleting a session whose own snapshot was published.
            self._project_results[lane.project_id] = number, failed or settings
            if complete:
                parts = {
                    self._component(part): outcome.get("state") in self._SAVED
                    for part, outcome in outcomes.items()
                }
                self._remember(
                    lane.project_id,
                    {"state": "saved"},
                    component="project",
                    parts=parts,
                )

    def _wanted(self, lane: _Lane) -> list[str]:
        """What a request waits for that was not saved since it asked."""
        with self._condition:
            return [
                request.part
                for request in self._awaited
                if request.project_id == lane.project_id
                and request.part is not None
                and lane.covers(request.part) < request.sequence <= self._sorted
            ]

    def _step(self, lane: _Lane, root: str = "") -> dict[str, Any] | None:
        """Save the settings, or one session; None if that is not wanted now.

        It can be unlinked, moved or deleted before its turn comes, and while
        the folder answers, which may take any time.
        """
        self._take_turn(lane)
        with self._condition:
            # What was handed over is in the DB, so this save has it, and the
            # next batch need not save it again.
            number = lane.handed
            lane.roots.discard(root)
        try:
            if not self._linked(lane, root):
                return None
            if root:
                result = dict(self._sync_session(root))
            else:
                result = dict(self.service.sync_project(lane.project_id))
        except Exception as error:
            result = self._safe_error(error)
        finally:
            with self._condition:
                if self._turn is lane:
                    self._turn = None
                    self._condition.notify_all()
        with self._condition:
            if not self._linked(lane, root):
                return None
            lane.parts[root] = number, result
            if root:
                self._results[root] = number, result
            else:
                self._settings_results[lane.project_id] = number, result
            self._remember(lane.project_id, result, component=self._component(root))
            # A request that waited for this one only can go on.
            self._condition.notify_all()
        return result

    def _take_turn(self, lane: _Lane) -> None:
        with self._condition:
            while not self._closing and all(
                lane.project_id != request.project_id for request in self._awaited
            ):
                remaining = self._turn_ends - time.monotonic()
                if self._turn is None or remaining <= 0:
                    self._turn = lane
                    self._turn_ends = time.monotonic() + self._patience
                    return
                self._condition.wait(remaining)

    def _sync_session(self, root: str) -> dict[str, Any]:
        branch_id = self.store.active_session_branch(root)
        with self._condition:
            given = [
                request.places[root][0]
                for request in self._awaited
                if root in request.places and request.places[root][1] == branch_id
            ]
        if given:
            # The DB does not tell where a session on a cluster has its files.
            workspace = given[0]
        elif self._placement_for is not None:
            workspace, branch_id = self._placement_for(root)
        else:
            workspace = self._workspace_for(root)
        return self.service.sync_session(root, workspace=workspace, branch_id=branch_id)

    def _unsaved(
        self, sequence: int, project_id: str = "", part: str | None = None
    ) -> Iterator[_Lane]:
        """Lanes that have not saved every change up to ``sequence`` yet."""
        for lane in self._lanes.values():
            due = min(sequence, lane.handed)
            if (
                lane.settled < due
                and (part is None or lane.covers(part) < due)
                and project_id in ("", lane.project_id)
                and self._linked(lane)
            ):
                yield lane

    def _wait(
        self,
        sequence: int,
        timeout: float,
        project_id: str = "",
        part: str | None = None,
        workspaces: dict[str, tuple[Path, str]] | None = None,
    ) -> bool:
        """Wait until a change is saved, and all before it: of one project or one
        part of it, which is saved next, or of all.

        While it waits, the sessions in ``workspaces`` are saved from there,
        each for as long as it stays on the branch that is named with it.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        request = _Request(sequence, project_id, part, workspaces or {})
        with self._condition:
            self._awaited.append(request)
            try:
                while self._sorted < sequence or any(
                    self._unsaved(sequence, project_id, part)
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._condition.wait(remaining)
            finally:
                self._awaited.remove(request)
        return True

    def _flush(
        self,
        kind: str,
        identity: str,
        project_id: str,
        timeout: float,
        workspaces: dict[str, tuple[Path, str]] | None = None,
    ) -> dict[str, Any]:
        """Save now, and return what became of it.

        Without a folder there is nothing to save, and nothing to wait for.
        """
        if not self._folder(project_id):
            return {"state": "skipped"}
        results, part, component = {
            "session": (self._results, identity, self._component(identity)),
            "settings": (self._settings_results, "", self._component("")),
            "project": (self._project_results, None, "project"),
        }[kind]
        with self._condition:
            if self._stopping:
                # Not skipped: what is asked for may be the last copy there is.
                return {
                    "state": "error",
                    "error": "OpenAI4S is stopping; try again when it has started",
                }
            sequence = self._enqueue(kind, identity, immediate=True)
            finished = self._wait(sequence, timeout, project_id, part, workspaces)
            covers, outcome = results.get(identity, (0, {}))
            if not finished and covers < sequence:
                failure = {
                    "state": "error",
                    "error": "Project history autosave timed out; changes are still pending",
                }
                # Before it can be saved after all, which takes this back.
                self._remember(project_id, failure, component=component)
                return failure
        if not sequence:
            return {"state": "skipped"}
        if covers >= sequence:
            return dict(outcome)
        if not self._folder(project_id, identity if kind == "session" else ""):
            return {"state": "skipped"}
        return {
            "state": "error",
            "error": "project folder changed; save again",
            "code": "project_history_session_changed",
        }

    def flush_session(
        self,
        root_frame_id: str,
        *,
        workspace: Path | None = None,
        branch_id: str | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        frame = self.store.get_frame(root_frame_id) or {}
        workspaces = None
        if workspace is not None:
            branch_id = branch_id or self.store.active_session_branch(root_frame_id)
            workspaces = {root_frame_id: (workspace, branch_id)}
        project_id = str(frame.get("project_id") or "")
        return self._flush("session", root_frame_id, project_id, timeout, workspaces)

    def close(
        self,
        *,
        timeout: float = 10.0,
        workspaces: dict[str, tuple[Path, str]] | None = None,
    ) -> None:
        with self._condition:
            self._closing = True
            sequence = self._enqueue("all", "", immediate=True)
            self._wait(sequence, timeout, workspaces=workspaces)
            self._stopping = True
            unsaved = {lane.project_id for lane in self._unsaved(sequence)}
            if self._sorted < sequence:
                unsaved |= self._enabled
            for pid in unsaved:
                self._remember(
                    pid,
                    {
                        "state": "error",
                        "error": "Project history autosave did not finish before daemon shutdown",
                    },
                    component="project",
                )
            self._condition.notify_all()

    def flush_project_settings(
        self, project_id: str, *, timeout: float = 10.0
    ) -> dict[str, Any]:
        return self._flush("settings", project_id, project_id, timeout)

    def flush_project(
        self, project_id: str, *, timeout: float = 30.0
    ) -> dict[str, Any]:
        """Save settings and every live session through their actual workspaces."""
        return self._flush("project", project_id, project_id, timeout)
