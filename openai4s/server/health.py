"""What `/health` answers, and what `openai4s status` shows from it (G-5).

`/health` said ``{"status": "ok", "model": ...}`` and nothing else, so
`openai4s status --json` could not say how long the daemon had been up,
whether kernels were confined, how much memory it held or whether a turn was
running. The route is unauthenticated (a client must be able to ask whether
it needs a token), so it carries only the safe operational facts: no path,
no host, no session id, no credential. The data directory and port stay in
the CLI, which knows them locally.

Cheap by construction: no Store open, no child process, no network. The
sandbox fields are the passive resolution the Diagnostics page shows
(`openai4s.diagnostics._resolved_sandbox`), not a self-test.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any

#: When this daemon process started serving; `mark_started` resets it, and
#: until then it is this module's import time (the daemon imports it at boot).
_STARTED_AT = time.time()


def mark_started(at: float | None = None) -> None:
    global _STARTED_AT
    _STARTED_AT = time.time() if at is None else float(at)


def uptime_s(now: float | None = None) -> int:
    return max(0, int((time.time() if now is None else now) - _STARTED_AT))


def rss_mb() -> float | None:
    """This process's resident memory in MiB: current on Linux, else the peak.

    Linux reads ``VmRSS`` from ``/proc/self/status``. Elsewhere (macOS) there
    is no cheap current figure without a child process, so it is
    ``getrusage``'s peak, which is an upper bound on the current one.
    """
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:  # noqa: BLE001 - no figure is an answer
        return None
    # bytes on macOS, KiB on Linux and the BSDs
    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    return round(peak / divisor, 1)


def sandbox_state() -> dict[str, Any]:
    """``{"mode": auto|enforce|off|invalid, "active": bool, "backend": ...}``.

    ``active`` means kernels are started inside an OS boundary: the mode is
    not ``off``, a backend binary was found, and this daemon has not seen its
    self-test fail. ``auto`` without a backend runs unconfined.
    """
    try:
        from openai4s.diagnostics import _resolved_sandbox

        resolved = _resolved_sandbox()
    except Exception:  # noqa: BLE001
        mode = (os.environ.get("OPENAI4S_KERNEL_SANDBOX") or "auto").strip().lower()
        return {"mode": mode or "auto", "active": False, "backend": "unknown"}
    active = (
        resolved.get("mode") in ("auto", "enforce")
        and resolved.get("backend") not in (None, "", "none")
        and resolved.get("self_test") != "failed"
    )
    return {
        "mode": resolved.get("mode"),
        "active": bool(active),
        "backend": resolved.get("backend"),
    }


def health_payload(cfg: Any, runner: Any = None) -> dict[str, Any]:
    """The `/health` body: liveness plus the safe operational facts."""
    from openai4s import __version__

    active_sessions: int | None = None
    try:
        if runner is not None:
            active_sessions = len(runner.running_frames())
    except Exception:  # noqa: BLE001 - a count is not worth failing health
        active_sessions = None
    return {
        "status": "ok",
        "model": cfg.llm.model,
        "version": __version__,
        "uptime_s": uptime_s(),
        "rss_mb": rss_mb(),
        "active_sessions": active_sessions,
        "sandbox": sandbox_state(),
    }


def format_uptime(seconds: Any) -> str:
    """``3d 4h``, ``2h 14m``, ``5m 3s``; ``-`` for nothing usable."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "-"
    total = int(seconds)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


__all__ = [
    "format_uptime",
    "health_payload",
    "mark_started",
    "rss_mb",
    "sandbox_state",
    "uptime_s",
]
