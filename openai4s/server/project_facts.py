"""H-46: a task's wrap-up keeps the project facts a later session needs.

The prompt said when to call ``host.remember``; in a real run of eight
sessions it was called zero times, and every saved memory came from the
automatic reading of the user's messages. The other harness ends a task by
saving project facts: what the data is, which design decisions were taken,
what this environment's pitfalls are.

Now that is a field of the structured completion, ``project_facts`` (one
short sentence each, ``[]`` for none). And it is a wrap-up step the turn is
held to, once, beside H-22's pipeline script: a Web analysis turn that ran
analysis cells and produced deliverables, while memory is on, is reminded
once when its completion has no ``project_facts`` at all; the next completion
is accepted whatever it says.

Proposed, not imposed. The facts were first stored ``confirmed`` with an
undo. Three real turns then stored four: one useful, one a one-off
requirement of that task, and two restatements of a preference the same turn
had already saved with ``host.remember`` -- reworded enough to pass the
duplicate check -- and each was in every later prompt until someone noticed
and undid it. So a completion's facts are now what automatic capture's are
(H-40): ``pending`` rows in the session's project, source ``agent``, listed
under the answer with Keep and Dismiss (``memory_proposed``,
``GET /memory/pending``) and in no prompt, search or export until a person
keeps them. A run nobody reads leaves proposals, not memories.
"""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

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
    "short sentence each, at most 5, put to the user as proposed memories for "
    "this project; give `project_facts: []` when there is nothing worth keeping"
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


def save(store: Any, root_frame_id: str, completion: Any) -> list[dict]:
    """Propose a completed turn's ``project_facts`` as the project's memories.

    Each passes the capture's own line filter (one short line, nothing
    credential-shaped) and is stored ``pending`` in the session's project,
    source ``agent``, with this session as its evidence: listed for a Keep or
    a Dismiss, in effect only once kept. A fact already known in the project
    or the global tier, in any state, is not proposed again -- nor is the
    second of two facts in one completion that say the same thing. Nothing
    while memory is off. The rows proposed, for ``memory_proposed``.

    R1-MEM-21: a repeat of this project's still-pending fact from another
    session adds that session to its evidence and is returned too.
    """

    facts = declared_facts(completion) or []
    # H-59: nor while this session's own memory switch is off.
    if not facts or not memory_prefs.memory_enabled(store, root_frame_id):
        return []
    import time

    from openai4s.host.memory import session_scope
    from openai4s.server.memory_capture import (
        acceptable,
        closest,
        refusal,
        turned_down,
    )
    from openai4s.storage.memories import GLOBAL_SCOPE, PENDING, MemoryLimitError

    scope = session_scope(store, root_frame_id)
    known = store.memories.candidates(list(dict.fromkeys([scope, GLOBAL_SCOPE])))
    proposed: list[dict] = []
    for fact in facts[:MAX_FACTS]:
        text = acceptable(fact)
        if text is None:
            # R1-MEM-22: counted where the owner sees it, not dropped silently.
            memory_prefs.note_refused(
                store, time.strftime("%Y-%m-%d"), refusal(fact) or "empty"
            )
            continue
        repeated = closest(text, known)
        if repeated is not None:
            # R1-MEM-21: a fact of this project still waiting for a person,
            # stated again by another session, gains that session -- and is
            # put to the person there too. Never a row in another state or
            # another scope: a profile claim is not the agent's to corroborate.
            sessions = list(repeated.get("evidence") or [])
            if (
                repeated.get("status") == PENDING
                and repeated.get("project_id") == scope
                and root_frame_id not in sessions
            ):
                sessions.append(root_frame_id)
                revised = store.memories.revise_proposal(
                    repeated["memory_id"], evidence=sessions
                )
                if revised is not None:
                    proposed.append(revised)
                    repeated.update(revised, evidence=sessions)
            continue
        # R1-MEM-30: nor a fact a person turned down or had forgotten, in
        # other words.
        if turned_down(text, known) is not None:
            continue
        try:
            row = store.add_memory(
                content=text,
                block=BLOCK,
                project_id=scope,
                source="agent",
                status=PENDING,
                evidence=[root_frame_id],
            )
        except MemoryLimitError:
            break
        proposed.append(row)
        known.append({**row, "evidence": [root_frame_id]})
    return proposed


__all__ = [
    "BLOCK",
    "FACTS_KEY",
    "MAX_FACTS",
    "NUDGED_KEY",
    "ProjectFactsWrapup",
    "declared_facts",
    "save",
]
