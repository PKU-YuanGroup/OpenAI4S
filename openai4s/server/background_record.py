"""H-86: a background job's end is recorded for the user and the model.

A job started with ``exec_background`` that ended -- finished, failed, or was
stopped (a person's Stop also stops the jobs its turn started) -- used to leave
nothing in the conversation: the task strip above the composer just emptied.
Asked afterwards, the agent asserted the job was unaffected, then had to
correct itself after looking.

When an agent-launched job ends, this module:

* stores one assistant row in the conversation whose metadata carries the
  ``background_exec`` record (state, who stopped it, duration, last output
  line) and streams it as a ``background_exec_finished`` event; the workbench
  renders both as one note in the UI language;
* queues one ``[Background job ended]`` note for the model. The running turn
  takes it at its next model-call boundary; otherwise the next turn takes it
  before its first model call. It goes into the Action Ledger as a ``system``
  group there, so a rebuilt history has it in the same place. A job ending
  after the turn does not start a new turn.

A Notebook-launched job is left to the Notebook, which records it already.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Mapping

#: The record's closed vocabularies; nothing else reaches the client.
STATES = ("completed", "failed", "stopped")
STOPPERS = ("user", "agent")
_LAST_LINE_CHARS = 200


def background_exec_record(
    outcome: Mapping[str, Any], *, exec_id: str, ended_at_ms: int
) -> dict[str, Any]:
    """The public record of one ended job, built from the executor's outcome."""

    from openai4s.observability import redact_text

    status = str(outcome.get("status") or "")
    if outcome.get("interrupted") or status == "interrupted":
        state = "stopped"
    elif status == "done":
        state = "completed"
    else:
        state = "failed"
    record: dict[str, Any] = {"exec_id": str(exec_id), "state": state}
    if state == "stopped":
        record["stopped_by"] = "user" if outcome.get("stop_requested") else "agent"
    started = outcome.get("started_at")
    if isinstance(started, int) and not isinstance(started, bool):
        record["duration_ms"] = max(0, int(ended_at_ms) - started)
    printed = [
        line.strip()
        for line in str(outcome.get("stdout") or "").splitlines()
        if line.strip()
    ]
    if printed:
        record["last_line"] = redact_text(printed[-1])[:_LAST_LINE_CHARS]
    return record


def _duration_text(ms: Any) -> str:
    if not isinstance(ms, int) or isinstance(ms, bool):
        return ""
    seconds = ms // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"


def observation_text(record: Mapping[str, Any]) -> str:
    """What the model reads: plain English, like the host's other notes."""

    state = record.get("state")
    if state == "stopped":
        what = (
            "was stopped by the user"
            if record.get("stopped_by") == "user"
            else "was interrupted"
        )
    elif state == "completed":
        what = "completed"
    else:
        what = "failed"
    duration = _duration_text(record.get("duration_ms"))
    text = f"[Background job ended] {record.get('exec_id')} {what}"
    if duration:
        text += f" after {duration}"
    text += "."
    last = record.get("last_line")
    if last:
        text += f" Last output line: {last}"
    text += (
        " Its state is final; exec_peek returns its output. Do not assume a "
        "stopped or failed job produced its results."
    )
    return text


def project_message_background_exec(message: Mapping[str, Any]) -> dict | None:
    """The ``background_exec`` record of one stored row, allowlisted."""

    raw = message.get("metadata")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, Mapping):
        return None
    record = raw.get("background_exec")
    if not isinstance(record, Mapping) or record.get("state") not in STATES:
        return None
    out: dict[str, Any] = {
        "exec_id": str(record.get("exec_id") or ""),
        "state": record["state"],
    }
    if record.get("stopped_by") in STOPPERS:
        out["stopped_by"] = record["stopped_by"]
    duration = record.get("duration_ms")
    if isinstance(duration, int) and not isinstance(duration, bool):
        out["duration_ms"] = duration
    last = record.get("last_line")
    if isinstance(last, str) and last:
        out["last_line"] = last[:_LAST_LINE_CHARS]
    return out


def record_background_finished(
    store: Any,
    session: Any,
    record: Mapping[str, Any],
    emit: Callable[[dict], None] | None,
) -> None:
    """Store and stream the conversation record; queue the model's note."""

    root = str(session.root_frame_id)
    stored = store.add_message(
        root_frame_id=root,
        branch_id=getattr(session, "branch_id", None),
        role="assistant",
        content=observation_text(record),
        frame_id=root,
        metadata={"background_exec": dict(record)},
    )
    lock = getattr(session, "background_notes_lock", None)
    notes = getattr(session, "background_notes", None)
    if lock is not None and isinstance(notes, list):
        with lock:
            notes.append(observation_text(record))
    if emit is not None:
        emit(
            {
                "type": "background_exec_finished",
                "frame_id": root,
                "message_id": (stored or {}).get("message_id"),
                "background_exec": dict(record),
            }
        )


def claim_background_notes(session: Any, action_ledger: Any) -> list[dict]:
    """Take the queued notes, on the turn's own thread, at a model-call boundary."""

    lock = getattr(session, "background_notes_lock", None)
    if lock is None:
        return []
    with lock:
        notes = list(getattr(session, "background_notes", None) or ())
        session.background_notes = []
    messages = []
    for content in notes:
        if action_ledger is not None:
            action_ledger.append_system(content)
        messages.append({"role": "system", "content": content})
    return messages


class BackgroundOutcomeRecorder:
    """Wraps a background job's lifetime and records its end (H-86).

    ``BackgroundExecutor`` binds the job id, hands over the outcome, and exits
    the lifetime once the job is over. The wrapped lifetime (capture, the
    Notebook cell, the writer lease) runs first and unchanged; the record is
    written after it. A failure to record never changes the job's outcome.
    """

    def __init__(
        self,
        inner: Any,
        on_finished: Callable[[dict[str, Any]], None],
        *,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        import time

        self._inner = inner
        self._on_finished = on_finished
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._exec_id = ""
        self._outcome: Mapping[str, Any] | None = None
        self._recorded = threading.Event()

    def bind_background_exec(self, exec_id: str) -> None:
        self._exec_id = str(exec_id or "")
        bind = getattr(self._inner, "bind_background_exec", None)
        if callable(bind):
            bind(exec_id)

    def record_background_outcome(self, outcome: Mapping[str, Any]) -> None:
        self._outcome = outcome
        note = getattr(self._inner, "record_background_outcome", None)
        if callable(note):
            note(outcome)

    def __enter__(self) -> Any:
        return self._inner.__enter__()

    def __exit__(self, *exc_info: Any) -> Any:
        try:
            return self._inner.__exit__(*exc_info)
        finally:
            outcome = self._outcome
            if (
                outcome is not None
                and self._exec_id
                and outcome.get("origin") != "user"
                and not self._recorded.is_set()
            ):
                self._recorded.set()
                try:
                    self._on_finished(
                        background_exec_record(
                            outcome,
                            exec_id=str(outcome.get("exec_id") or self._exec_id),
                            ended_at_ms=self._clock_ms(),
                        )
                    )
                except Exception as error:  # noqa: BLE001 - the outcome stands
                    from openai4s.server.errors import record_diagnostic

                    record_diagnostic(error, surface="background:record")


__all__ = [
    "BackgroundOutcomeRecorder",
    "background_exec_record",
    "claim_background_notes",
    "observation_text",
    "project_message_background_exec",
    "record_background_finished",
]
