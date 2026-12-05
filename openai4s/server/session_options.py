"""H-59: what the session options menu switches for this one session.

The menu's Memory and Specialists rows used to open the Settings page, so
turning either off changed every session. They now read and write the
session's own values, carried on ``/frames/{id}/review-settings`` beside the
other per-session switches:

- ``memory_enabled`` -- the session's memory switch (``memory_prefs``). Off
  means no saved memory is put in its prompt or searched, and nothing is
  captured from it or written by its agent. ``memory_global`` says whether
  Settings -> Memory has memory on at all, since the session switch cannot
  turn on what Settings turned off.
- ``specialists`` -- each built-in and custom specialist with whether this
  session may delegate to it. A change is a session-scope capability state,
  which wins over the project and global ones for this session only.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from openai4s import memory_prefs
from openai4s.server.errors import GatewayError
from openai4s.specialists import canonical_specialist_name, specialist_state_names


def _specialists(
    store: Any, root_frame_id: str, project_id: str | None, builtin: Iterable[dict]
) -> list[dict]:
    profiles = store.specialist_profiles(
        project_id=project_id, session_id=root_frame_id
    )
    rows = list(profiles.filter_profiles(builtin, include_disabled=True))
    rows += list(
        store.list_agents(
            project_id=project_id, session_id=root_frame_id, include_disabled=True
        )
    )
    seen: set[str] = set()
    out = []
    for row in rows:
        name = str(row.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(
            {
                "name": name,
                "description": str(row.get("description") or ""),
                # "bundled" for a built-in, so the menu can name it in zh.
                "source": str(row.get("source") or "custom"),
                "enabled": bool(row.get("enabled")),
            }
        )
    return out


def read(
    store: Any, root_frame_id: str, project_id: str | None, builtin: Iterable[dict]
) -> dict:
    """The session's own memory switch and specialist list."""

    return {
        "memory_enabled": memory_prefs.session_memory_enabled(store, root_frame_id),
        "memory_global": memory_prefs.memory_enabled(store),
        "specialists": _specialists(store, root_frame_id, project_id, builtin),
    }


def apply(
    store: Any,
    root_frame_id: str,
    project_id: str | None,
    body: Mapping[str, Any],
    builtin: Iterable[dict],
) -> None:
    """Write the session switches ``body`` names; an unknown specialist is 404."""

    wanted = body.get("specialists")
    if wanted is not None and not isinstance(wanted, Mapping):
        raise GatewayError(
            400, "specialists must map each name to true or false", "bad_request"
        )
    changes = []
    if wanted:
        known = {
            row["name"]
            for row in _specialists(store, root_frame_id, project_id, list(builtin))
        }
        for raw, enabled in wanted.items():
            name = str(raw or "")
            if name not in known:
                name = canonical_specialist_name(name)  # EXPLORE -> SCOUT
            if name not in known:
                raise GatewayError(
                    404, f"unknown specialist: {raw}", "unknown_specialist"
                )
            changes.append((name, bool(enabled)))
    # Checked whole before anything is written: never half-applied.
    if "memory_enabled" in body:
        memory_prefs.set_session_memory(
            store, root_frame_id, bool(body.get("memory_enabled"))
        )
    for name, enabled in changes:
        for state_name in specialist_state_names(name):
            store.set_capability_enabled(
                "specialist",
                state_name,
                enabled,
                scope="session",
                scope_id=root_frame_id,
                metadata={"source": "session_menu"},
            )


__all__ = ["apply", "read"]
