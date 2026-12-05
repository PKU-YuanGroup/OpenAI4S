"""Memory switches (G-125).

Memory is on unless someone turned it off: ``memory_enabled`` absent means on,
``"0"`` means off. It used to be off until switched on, so a fresh install
remembered nothing and the agent's ``host.remember`` wrote rows no turn ever
read.

Automatic capture has its own switch, ``memory_auto_capture``, also on unless
turned off, and only ever runs while memory itself is on. In team mode the
switch and the daily allowance are a person's own (the key carries their user
id), and what a capture writes lands in the session's project rather than in
the global tier every member inherits.

The daily allowance counts model calls, not memories: at most
``DAILY_CALL_CAP`` capture calls per day (per person in team mode).
"""

from __future__ import annotations

import json
import threading
from typing import Any

ENABLED_KEY = "memory_enabled"
AUTO_KEY = "memory_auto_capture"
CALLS_KEY = "memory_auto_calls"
#: R1-MEM-22: today's proposed memory lines refused by the line filter, by
#: reason -- what the owner sees instead of silence.
REFUSED_KEY = "memory_auto_refused"

#: Capture calls allowed per day (per person in team mode).
DAILY_CALL_CAP = 20

_LOCK = threading.Lock()


def _key(base: str, user_id: str | None) -> str:
    return f"{base}:{user_id}" if user_id else base


#: H-59: memory switched off for one session (``<key>:<session root>`` = "0").
SESSION_KEY = "memory:session"
#: What the agent is told when its session has memory off.
SESSION_OFF_NOTE = "memory is turned off for this session"


def _session_root(store: Any, frame_id: str) -> str:
    try:
        scope = store.resolve_frame_scope(frame_id)
        return str(scope.get("root_frame_id") or frame_id)
    except Exception:  # noqa: BLE001 - an unresolved frame is its own root
        return frame_id


def session_memory_enabled(store: Any, frame_id: str | None) -> bool:
    """H-59: False when this session's own memory switch is off.

    Off means the session neither reads saved memories (no injection, no
    ``memory_search``) nor writes any (no capture after its turns, no
    ``host.remember`` / ``memory_update`` / ``memory_forget``). A delegated
    child follows its session.
    """

    if not frame_id:
        return True
    try:
        root = _session_root(store, str(frame_id))
        return str(store.get_setting(f"{SESSION_KEY}:{root}", "1") or "1") != "0"
    except Exception:  # noqa: BLE001 - an unreadable switch leaves it on
        return True


def set_session_memory(store: Any, root_frame_id: str, enabled: bool) -> None:
    store.set_setting(f"{SESSION_KEY}:{root_frame_id}", "1" if enabled else "0")


def memory_enabled(store: Any, frame_id: str | None = None) -> bool:
    """True unless memory was switched off (H-59: or off for this session)."""

    try:
        if str(store.get_setting(ENABLED_KEY, "1") or "1") == "0":
            return False
    except Exception:  # noqa: BLE001 - an unreadable Store injects nothing
        return False
    return session_memory_enabled(store, frame_id)


def off_note(store: Any, frame_id: str | None, verb: str = "") -> str:
    """Why memory is off for this call, in the words the agent is shown."""

    prefix = f"{verb}: " if verb else ""
    if memory_enabled(store):
        return prefix + SESSION_OFF_NOTE
    return prefix + "memory is turned off in Settings -> Memory"


#: The operator's kill switch: a false value turns automatic capture off for
#: the whole server, whatever the per-person switches say. The offline test
#: suite sets it, so a scripted model's replies are not consumed by a capture.
AUTO_ENV = "OPENAI4S_MEMORY_AUTO_CAPTURE"


def server_allows_auto() -> bool:
    import os

    value = os.environ.get(AUTO_ENV, "").strip().lower()
    return value not in {"0", "false", "no", "off"}


def auto_capture_enabled(store: Any, user_id: str | None = None) -> bool:
    """True while memory is on and this person has not switched capture off."""

    if not server_allows_auto() or not memory_enabled(store):
        return False
    try:
        return str(store.get_setting(_key(AUTO_KEY, user_id), "1") or "1") != "0"
    except Exception:  # noqa: BLE001
        return False


def set_auto_capture(store: Any, enabled: bool, user_id: str | None = None) -> None:
    store.set_setting(_key(AUTO_KEY, user_id), "1" if enabled else "0")


def calls_today(store: Any, day: str, user_id: str | None = None) -> int:
    try:
        raw = store.get_setting(_key(CALLS_KEY, user_id), "") or ""
        record = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 - a corrupt counter counts as zero
        return 0
    if not isinstance(record, dict) or record.get("day") != day:
        return 0
    try:
        return max(0, int(record.get("count") or 0))
    except (TypeError, ValueError):
        return 0


def take_call(store: Any, day: str, user_id: str | None = None) -> bool:
    """Reserve one capture call for ``day``; False once the cap is reached."""

    with _LOCK:
        used = calls_today(store, day, user_id)
        if used >= DAILY_CALL_CAP:
            return False
        store.set_setting(
            _key(CALLS_KEY, user_id), json.dumps({"day": day, "count": used + 1})
        )
        return True


def refused_today(store: Any, day: str, user_id: str | None = None) -> dict[str, int]:
    """R1-MEM-22: ``{reason: count}`` of memory lines refused on ``day``."""

    try:
        raw = store.get_setting(_key(REFUSED_KEY, user_id), "") or ""
        record = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 - a corrupt counter counts as nothing
        return {}
    if not isinstance(record, dict) or record.get("day") != day:
        return {}
    counts = record.get("counts")
    if not isinstance(counts, dict):
        return {}
    return {
        str(reason): int(count)
        for reason, count in counts.items()
        if isinstance(count, int) and count > 0
    }


def note_refused(store: Any, day: str, reason: str, user_id: str | None = None) -> None:
    """Count one refused memory line under ``reason`` for ``day``."""

    with _LOCK:
        counts = refused_today(store, day, user_id)
        counts[reason] = counts.get(reason, 0) + 1
        store.set_setting(
            _key(REFUSED_KEY, user_id), json.dumps({"day": day, "counts": counts})
        )


def state(store: Any, day: str, user_id: str | None = None) -> dict[str, Any]:
    """What the Memory page shows about automatic capture."""

    return {
        "enabled": auto_capture_enabled(store, user_id),
        "switch": _switch_on(store, user_id),
        "server_off": not server_allows_auto(),
        "calls_today": calls_today(store, day, user_id),
        "daily_cap": DAILY_CALL_CAP,
        # R1-MEM-22: what the line filter refused today, by reason.
        "refused_today": refused_today(store, day, user_id),
    }


def _switch_on(store: Any, user_id: str | None) -> bool:
    try:
        return str(store.get_setting(_key(AUTO_KEY, user_id), "1") or "1") != "0"
    except Exception:  # noqa: BLE001
        return False


__all__ = [
    "AUTO_ENV",
    "AUTO_KEY",
    "CALLS_KEY",
    "DAILY_CALL_CAP",
    "ENABLED_KEY",
    "REFUSED_KEY",
    "auto_capture_enabled",
    "calls_today",
    "memory_enabled",
    "note_refused",
    "refused_today",
    "server_allows_auto",
    "set_auto_capture",
    "state",
    "take_call",
]
