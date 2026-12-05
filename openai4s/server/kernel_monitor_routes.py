"""The kernel monitor (G-72): what each live kernel on this daemon is using.

``GET /kernels/monitor`` lists every live Python/R worker of the sessions this
caller may read, with its language, session, state, memory, CPU share, idle
time, how many Cells it ran, its last Cell's title and code, whether its
memory is growing, and a short memory/CPU history for the sparklines; plus the
machine's cores, memory and the data directory's disk.

Process figures are sampled from outside the worker
(``openai4s.kernel.sampling``): the supervisor hands over pids and nothing
reads a protocol frame. Sampling is rate-limited, so a fast-polling page
re-reads the last sample instead of scanning the process table again.

``POST /kernels/monitor/stop`` (``{"frame_id": …}``) stops a session's
kernels through ``SessionRunner.stop_kernel`` -- the same execution-coordinator
path as the Notebook's Stop, which cancels a running turn first and keeps the
conversation, Notebook history and workspace. It is not behind the
manual-cells switch, because stopping runs no code; only the session's owner
(or an admin) may do it.
"""

from __future__ import annotations

import time
from typing import Any

from openai4s.kernel.sampling import KernelSampler, host_resources

from . import contract, team_policy
from .errors import GatewayError

_MONITOR = contract.RouteSpec(
    "kernels.monitor", "GET", r"/kernels/monitor", mutates=False
)
_STOP = contract.RouteSpec(
    "kernels.monitor.stop", "POST", r"/kernels/monitor/stop", mutates=True
)

ROUTES = contract.validate_routes((_MONITOR, _STOP))

#: How much of the last Cell's code the monitor carries.
CODE_LIMIT = 4000


def sampler_for(runner: Any) -> KernelSampler:
    """One sampler per runner, so its history outlives a request."""

    sampler = getattr(runner, "kernel_sampler", None)
    if not isinstance(sampler, KernelSampler):
        sampler = KernelSampler()
        setattr(runner, "kernel_sampler", sampler)
    return sampler


def _cell_title(code: str) -> str | None:
    """The Cell's own title (its leading comment), or None."""

    from openai4s.server.cell_run import activity_title

    fallback = activity_title("", 0)
    title = activity_title(code, 0)
    return None if title == fallback else title


def _busy_languages(runner: Any, frame_id: str) -> set[str]:
    try:
        owner = (runner.executions.snapshot(frame_id) or {}).get("owner")
    except Exception:  # noqa: BLE001 - a monitor read never fails on this
        return set()
    if not isinstance(owner, dict):
        return set()
    busy = {str(owner.get("language") or "").lower()} - {""}
    for key in owner.get("resource_keys") or ():
        if isinstance(key, str) and key.startswith("kernel:"):
            busy.add(key.split(":", 1)[1])
    return busy


def _sessions(runner: Any) -> list[Any]:
    snapshot = getattr(runner, "_session_snapshot", None)
    try:
        return list(snapshot()) if callable(snapshot) else []
    except Exception:  # noqa: BLE001
        return []


def monitor_view(runner: Any, store: Any, identity: Any = None) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    rows: list[dict[str, Any]] = []
    targets: dict[str, int] = {}
    projects: dict[str, str | None] = {}
    for state in _sessions(runner):
        frame_id = str(getattr(state, "root_frame_id", "") or "")
        if not frame_id or not team_policy.may_use_session(store, identity, frame_id):
            continue
        supervisor = getattr(state, "kernels", None)
        if supervisor is None:
            continue
        try:
            pids = supervisor.worker_pids()
            statuses = supervisor.status()
        except Exception:  # noqa: BLE001
            continue
        if not pids:
            continue
        frame = store.get_frame(frame_id) or {}
        project_id = str(
            getattr(state, "project_id", None) or frame.get("project_id") or "default"
        )
        if project_id not in projects:
            try:
                project = store.get_project(project_id) or {}
            except Exception:  # noqa: BLE001
                project = {}
            projects[project_id] = project.get("name")
        busy = _busy_languages(runner, frame_id)
        turn_running = bool(getattr(runner, "is_running", lambda _f: False)(frame_id))
        can_stop = team_policy.may_control_session(store, identity, frame_id)
        for language, pid in sorted(pids.items()):
            status = statuses.get(language) or {}
            generation_id = status.get("generation_id")
            key = str(generation_id or f"{frame_id}:{language}:{pid}")
            targets[key] = pid
            summary: dict[str, Any] = {"cells_run": 0, "last_cell": None}
            if generation_id:
                try:
                    summary = store.kernel_cell_summary(frame_id, generation_id)
                except Exception:  # noqa: BLE001
                    pass
            last = summary.get("last_cell")
            last_activity = status.get("last_activity_at")
            is_busy = language in busy
            rows.append(
                {
                    "key": key,
                    "frame_id": frame_id,
                    "session_title": frame.get("name")
                    or frame.get("task_summary")
                    or None,
                    "project_id": project_id,
                    "project_name": projects[project_id],
                    "language": language,
                    "generation_id": generation_id,
                    "state": "busy" if is_busy else "idle",
                    "turn_running": turn_running,
                    "started_at": status.get("started_at"),
                    "idle_s": (
                        0
                        if is_busy or not last_activity
                        else max(0, (now_ms - int(last_activity)) // 1000)
                    ),
                    "cells_run": int(summary.get("cells_run") or 0),
                    "last_cell": (
                        {
                            "cell_index": last.get("cell_index"),
                            "title": _cell_title(str(last.get("code") or "")),
                            "code": str(last.get("code") or "")[:CODE_LIMIT],
                            "status": last.get("status"),
                            "at": last.get("created_at"),
                        }
                        if isinstance(last, dict)
                        else None
                    ),
                    "can_stop": can_stop,
                }
            )
    sampler = sampler_for(runner)
    samples = sampler.sample(targets)
    total = 0
    for row in rows:
        usage = samples.get(row["key"]) or {}
        row["rss_bytes"] = usage.get("rss_bytes")
        row["cpu_percent"] = usage.get("cpu_percent")
        row["process_count"] = usage.get("process_count", 0)
        row["growing"] = bool(usage.get("growing"))
        row["history"] = usage.get("history") or []
        total += int(row["rss_bytes"] or 0)
    cfg = getattr(runner, "cfg", None)
    return {
        "sampled_at": now_ms,
        "sampler": sampler.source,
        "host": host_resources(getattr(cfg, "data_dir", None)),
        "kernels": rows,
        "totals": {"kernels": len(rows), "rss_bytes": total},
    }


def stop_session_kernels(
    self: Any, runner: Any, store: Any, body: Any
) -> dict[str, Any]:
    frame_id = body.get("frame_id") if isinstance(body, dict) else None
    if not isinstance(frame_id, str) or not frame_id:
        raise GatewayError(400, "frame_id is required", "invalid_frame_id")
    frame = store.get_frame(frame_id)
    if frame is None or (frame.get("root_frame_id") or frame_id) != frame_id:
        raise GatewayError(404, "session not found")
    identity = getattr(self, "_team_identity", None)
    if not team_policy.may_use_session(store, identity, frame_id):
        raise GatewayError(404, "session not found")
    if not team_policy.may_control_session(store, identity, frame_id):
        raise GatewayError(
            403,
            "only the session owner or an admin may control its kernel",
            "owner_only",
        )
    return runner.stop_kernel(frame_id, frame.get("project_id") or "default")


def handle(self: Any, method: str, sub: str, q: dict, runner: Any, store: Any) -> bool:
    if not sub.startswith("/kernels/monitor"):
        return False
    if _MONITOR.match(method, sub):
        self._json(monitor_view(runner, store, getattr(self, "_team_identity", None)))
        return True
    if _STOP.match(method, sub):
        self._json(stop_session_kernels(self, runner, store, self._body()))
        return True
    return False


__all__ = ["ROUTES", "handle", "monitor_view", "sampler_for", "stop_session_kernels"]
