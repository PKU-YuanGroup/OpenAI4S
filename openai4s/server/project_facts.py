"""H-46: a task's wrap-up keeps the project facts a later session needs.

The prompt said when to call ``host.remember``; in a real run of eight
sessions it was called zero times, and every saved memory came from the
automatic reading of the user's messages. The other harness ends a task by
saving project facts: what the data is, which design decisions were taken,
what this environment's pitfalls are.

Now that is a field of the structured completion, ``project_facts`` (one
short sentence each, ``[]`` for none), which the harness stores as the
project's memories when the turn completes -- confirmed, source ``agent``,
each shown in the conversation with an undo (``host/memory.py``). And it is
a wrap-up step the turn is held to, once, beside H-22's pipeline script: a
Web analysis turn that ran analysis cells and produced deliverables, while
memory is on, is reminded once when its completion has no ``project_facts``
at all; the next completion is accepted whatever it says.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, MutableMapping

from openai4s import memory_prefs
from openai4s.server.pipeline_wrapup import _NOT_DONE, _output_of

#: The completion field (``finalize_response`` argument, ``output`` key).
FACTS_KEY = "project_facts"
#: The most facts one completion saves.
MAX_FACTS = 5
#: ``RunState.metadata`` flag: this run's one reminder was given.
NUDGED_KEY = "project_facts_nudged"
#: The block the facts are saved under.
BLOCK = "project"

_ASK = (
    "list in `project_facts` what a later session in this project should "
    "know so it does not find it out again: what the data is (files, layout, "
    "units), design decisions taken and why, and this environment's pitfalls "
    "(a missing package, a blocked site, the export route that works) -- one "
    "short sentence each, at most 5, saved as this project's memories; give "
    "`project_facts: []` when there is nothing worth keeping"
)
_NOTE = (
    "[Completion not accepted yet: wrap-up step, asked once] Before "
    "finishing, " + _ASK + ". Then finish again; this reminder is not repeated."
)


def declared_facts(completion: Any) -> list[str] | None:
    """The facts a completion names; ``None`` when it has no such field."""

    if not isinstance(completion, Mapping):
        return None
    output = _output_of(completion)
    if FACTS_KEY not in output:
        return None
    value = output.get(FACTS_KEY)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


class ProjectFactsWrapup:
    """One turn's project-facts step, held where the pipeline wrap-up holds."""

    def __init__(
        self, *, store: Any, pipeline: Any, root_frame_id: str | None = None
    ) -> None:
        self.store = store
        self.pipeline = pipeline
        self.root_frame_id = root_frame_id

    def _holds(self, payload: Any, metadata: MutableMapping[str, Any]) -> bool:
        if metadata.get(NUDGED_KEY) or not isinstance(payload, Mapping):
            return False
        output = _output_of(payload)
        if payload.get("task_status") in _NOT_DONE:
            return False
        if output.get("task_status") in _NOT_DONE:
            return False
        if declared_facts(payload) is not None:
            return False
        if not memory_prefs.memory_enabled(self.store, self.root_frame_id):
            return False
        return bool(self.pipeline.analysis_delivered())

    def check(self, payload: Any, metadata: MutableMapping[str, Any]) -> str | None:
        """The pipeline's reminder (asking for the facts too), else this one."""

        note = self.pipeline.check(payload, metadata)
        if note is not None:
            if self._holds(payload, metadata):
                metadata[NUDGED_KEY] = True
                return note + " Also " + _ASK + "."
            return note
        if not self._holds(payload, metadata):
            return None
        metadata[NUDGED_KEY] = True
        return _NOTE


def save(
    store: Any,
    root_frame_id: str,
    completion: Any,
    *,
    on_step: Callable[[dict], None] | None = None,
) -> list[dict]:
    """Store a completed turn's ``project_facts`` as the project's memories.

    Each passes the capture's own line filter (one short line, nothing
    credential-shaped); a fact already known in the project or the global
    tier, in any state, is not saved again. Nothing while memory is off.
    """

    facts = declared_facts(completion) or []
    # H-59: nor while this session's own memory switch is off.
    if not facts or not memory_prefs.memory_enabled(store, root_frame_id):
        return []
    from openai4s.host import memory as memory_service
    from openai4s.server.memory_capture import acceptable

    saved: list[dict] = []
    for fact in facts[:MAX_FACTS]:
        text = acceptable(fact)
        if text is None:
            continue
        result = memory_service.remember(
            store,
            root_frame_id,
            text,
            BLOCK,
            by=memory_service.BY_COMPLETION,
            root_frame_id=root_frame_id,
            on_step=on_step,
        )
        if result.get("change"):
            saved.append(result["change"])
    return saved


__all__ = [
    "BLOCK",
    "FACTS_KEY",
    "MAX_FACTS",
    "NUDGED_KEY",
    "ProjectFactsWrapup",
    "declared_facts",
    "save",
]
