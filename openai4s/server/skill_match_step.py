"""A Web turn's skill suggestion as a step, and whether it was loaded (H-67).

The G-123 suggestion went only into the model's copy of the user message: it
was not stored and the page did not show it, so afterwards nobody could tell
which skills a turn had been pointed at or whether the model used them. The
suggestion is now a ``skill`` step ("Suggested skills: A, B") opened when the
turn starts, and closed when the turn ends with the skills loaded during the
turn (the session's ``skill_loaded`` capability events that are new since the
start) and those that were not. A strong match (H-66) left unloaded closes as
a warning.

Nothing here may cost a turn: every store or sink failure is swallowed.
"""

from __future__ import annotations

import uuid
from typing import Any, Callable

from openai4s.prompts import SkillSuggestion, skill_suggestion

#: How many of the session's newest load events are read at each end.
_EVENTS_READ = 500


def _load_events(source: Any, session_id: str) -> list[dict]:
    loader = getattr(source, "loader", None) or source
    repository = getattr(getattr(loader, "capabilities", None), "repository", None)
    if repository is None or not session_id:
        return []
    try:
        return list(
            repository.list_events(
                kind="skill",
                event="skill_loaded",
                session_id=session_id,
                limit=_EVENTS_READ,
            )
        )
    except Exception:  # noqa: BLE001 - a suggestion never breaks a turn
        return []


class SkillMatchStep:
    """One turn's suggestion: the model-only line and the step that records it."""

    def __init__(
        self,
        suggestion: SkillSuggestion,
        *,
        source: Any = None,
        session_id: str = "",
        sink: Callable[[dict], Any] | None = None,
        seen: set[str] | None = None,
    ) -> None:
        self.suggestion = suggestion
        self._source = source
        self._session_id = session_id
        self._sink = sink
        self._seen = seen or set()
        self._step_id: str | None = None

    @property
    def note(self) -> str:
        return self.suggestion.note

    @classmethod
    def begin(
        cls,
        source: Any,
        request: str,
        *,
        session_id: str,
        sink: Callable[[dict], Any] | None,
    ) -> "SkillMatchStep":
        """Suggest skills for ``request`` and open the step that shows them.

        A skill this session already loaded is not suggested again.
        """

        events = _load_events(source, session_id)
        loaded = {str(event.get("name") or "") for event in events}
        step = cls(
            skill_suggestion(source, request, loaded=loaded),
            source=source,
            session_id=session_id,
            sink=sink if callable(sink) else None,
            seen={str(event.get("event_id") or "") for event in events},
        )
        names = list(step.suggestion.names)
        if names and step._sink is not None:
            step_id = "s-" + uuid.uuid4().hex[:12]
            try:
                step._sink(
                    {
                        "phase": "begin",
                        "step_id": step_id,
                        "kind": "skill",
                        "title": "Suggested skills: " + ", ".join(names),
                        "input": {
                            "skills": names,
                            "required": list(step.suggestion.required),
                        },
                    }
                )
                step._step_id = step_id
            except Exception:  # noqa: BLE001 - telemetry never breaks a turn
                pass
        return step

    def finish(self) -> dict | None:
        """Close the step with what was loaded during the turn (once)."""

        step_id, self._step_id = self._step_id, None
        if step_id is None or self._sink is None:
            return None
        loaded_now = {
            str(event.get("name") or "").lower()
            for event in _load_events(self._source, self._session_id)
            if str(event.get("event_id") or "") not in self._seen
        }
        names = list(self.suggestion.names)
        loaded = [name for name in names if name.lower() in loaded_now]
        not_loaded = [name for name in names if name.lower() not in loaded_now]
        parts = []
        if loaded:
            parts.append("loaded " + ", ".join(loaded))
        if not_loaded:
            parts.append("not loaded " + ", ".join(not_loaded))
        missed = [name for name in self.suggestion.required if name in not_loaded]
        event = {
            "phase": "end",
            "step_id": step_id,
            "status": "warning" if missed else "done",
            "output": {
                "skills": names,
                "required": list(self.suggestion.required),
                "loaded": loaded,
                "not_loaded": not_loaded,
            },
            "summary": " · ".join(parts),
        }
        try:
            self._sink(event)
        except Exception:  # noqa: BLE001 - telemetry never breaks a turn
            pass
        return event


__all__ = ["SkillMatchStep"]
