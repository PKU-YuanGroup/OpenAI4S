"""Evidence-review orchestration for web sessions.

The service owns Reviewer-specific state and sequencing.  The gateway remains
the adapter for HTTP, WebSocket buffering, normal turn execution, and its
concrete ``MessageJob`` / ``GatewayError`` types.
"""

from __future__ import annotations

import dataclasses
import json
import os
import stat
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, MutableMapping, Protocol

from openai4s.endpoint_identity import normalize_endpoint
from openai4s.llm.reasoning import with_least_thinking
from openai4s.server.review_reader import (
    ReviewReader,
    open_for_review,
    review_tool_budget,
)
from openai4s.server.review_refs import attach_refs
from openai4s.storage.branch_projection import project_branch_records

#: How long one Reviewer request may wait for the provider, never more than the
#: session's own limit. It was 45 s while a review was something a person asked
#: for. G-102 made the review automatic, and a real turn on a reasoning model
#: showed what 45 s means there: the request is not streamed, so the response
#: headers arrive only after the model has finished thinking about the whole
#: packet, the wait hit 45.4 s, and the card read "Review unavailable" on a
#: turn whose own model calls had taken up to 54 s without complaint.
REVIEW_TIMEOUT_S = 120.0
#: H-15: the light re-review after a follow-up reads with at most this many
#: tool steps (the full review's cap is `OPENAI4S_REVIEW_MAX_STEPS`).
RECHECK_MAX_STEPS = 3
#: How long a review finished after its turn waits for the session's previous
#: one (its tool reading is bounded at 180 s by default, each request at
#: ``REVIEW_TIMEOUT_S``) before its card says the reviewer was busy.
BACKGROUND_WAIT_S = 600.0
#: The cards background reviews hold open, ``{step_id: root_frame_id}``.
BACKGROUND_REVIEWS_SETTING = "review:background"


class ReviewStore(Protocol):
    def get_setting(self, key: str, default: str | None = None) -> str | None: ...

    def set_setting(self, key: str, value: str) -> None: ...

    def list_model_profiles(self) -> list[dict]: ...

    def add_step(self, **fields: Any) -> None: ...

    def update_step(self, step_id: str, **fields: Any) -> None: ...

    def list_artifacts(self, filters: dict) -> list[dict]: ...

    def resolve_artifact_path(self, artifact_id: str) -> str | None: ...

    def list_cells(self, root_frame_id: str) -> list[dict]: ...

    def step_count(self, root_frame_id: str) -> int: ...

    def list_steps(
        self,
        frame_id: str,
        *,
        start: int = 0,
        limit: int = 200,
    ) -> list[dict]: ...

    def add_frame_tokens(
        self,
        frame_id: str,
        *,
        input_tokens: int,
        output_tokens: int,
    ) -> None: ...

    def get_frame(self, frame_id: str) -> dict | None: ...

    def update_frame(self, frame_id: str, **fields: Any) -> None: ...

    def message_count(self, root_frame_id: str) -> int: ...

    def list_messages(
        self,
        root_frame_id: str,
        *,
        start: int = 0,
        limit: int = 1000,
    ) -> list[dict]: ...


class ReviewState(Protocol):
    root_frame_id: str
    cancel: threading.Event
    dispatcher: Any

    def execution_barrier(self): ...


class ReviewJob(Protocol):
    job_id: str
    done: threading.Event
    finished_at: float | None
    thread: Any

    def finish(
        self,
        result: dict | None = None,
        error: str | None = None,
    ) -> None: ...


EventSink = Callable[[dict], None]
ReviewStoreProvider = Callable[[], ReviewStore]


_LEGACY_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

#: G-102: what auto-review does when neither the session nor the instance
#: setting says: on, unless this variable says off. Stored settings always
#: win; the offline test suite pins it off so a completed turn there makes no
#: reviewer call.
AUTO_REVIEW_DEFAULT_ENV = "OPENAI4S_AUTO_REVIEW_DEFAULT"
#: G-102: set once the first automatic review has carried its notice.
AUTO_REVIEW_NOTICE_SETTING = "auto_review_notice_shown"


def auto_review_default() -> bool:
    """Auto-review's built-in default: on (G-102), unless the env says off."""

    raw = os.environ.get(AUTO_REVIEW_DEFAULT_ENV, "")
    return str(raw).strip().lower() not in _FALSE


def auto_review_setting(store: Any, root_frame_id: str) -> bool:
    """The effective switch: the session's, else the instance's, else on."""

    value = store.get_setting(f"review:auto:{root_frame_id}")
    if value is None:
        value = store.get_setting("auto_review_enabled")
    if value is None:
        return auto_review_default()
    return str(value or "").strip().lower() in _LEGACY_TRUE


def _local_workspace(state: Any) -> Path | None:
    """The session workspace on this machine, for the reviewer's file reads."""

    for name in ("workspace", "local_workspace"):
        value = getattr(state, name, None)
        if value and Path(value).is_dir():
            return Path(value)
    return None


def _turn_cells(
    store: Any, root_frame_id: str, branch_id: Any, cell_count_before: Any
) -> tuple[list[dict], Callable[[Mapping[str, Any]], bool]]:
    """R1-REV-3: the Cells of ``branch_id`` (its inherited prefix included),
    and which of them ran in this turn.

    ``list_cells(root)`` is every Cell logged under the session: a sibling
    branch's and the ones a revert abandoned too, which the Reviewer then
    took for this conversation's earlier turns. The turn's own Cells are
    still the ones logged after ``cell_count_before`` (a count over every
    branch), matched by id.
    """

    everything = list(store.list_cells(root_frame_id))
    boundary = max(0, min(int(cell_count_before or 0), len(everything)))
    if not branch_id:
        return everything, lambda cell: _position(everything, cell) >= boundary
    try:
        cells = project_branch_records(
            store,
            root_frame_id,
            str(branch_id),
            list_local=lambda selected: store.list_cells(
                root_frame_id, branch_id=selected
            ),
            record_position=lambda cell: int(
                cell.get("state_revision") or cell.get("cell_index") or 0
            ),
            cursor_key="cell_cursor",
        )
    except Exception:  # noqa: BLE001 - an unreadable history keeps the old view
        return everything, lambda cell: _position(everything, cell) >= boundary
    recent = {
        str(cell.get("producing_cell_id"))
        for cell in everything[boundary:]
        if cell.get("producing_cell_id")
    }
    return list(cells), lambda cell: str(cell.get("producing_cell_id")) in recent


def _position(cells: list[dict], cell: Mapping[str, Any]) -> int:
    return next((i for i, item in enumerate(cells) if item is cell), len(cells))


#: R1-RUN-5: how the Reviewer is told an execution record is a background job.
#: Its row looks like a Cell's (same table, source, output, ``wall_s``), and a
#: real-model Reviewer read a 25 s job as a Cell that slept for 25 s.
BACKGROUND_RAN_IN = "a background worker of its own; no Cell waited on it"
_BACKGROUND_STATES = {"ok": "completed", "error": "failed", "interrupted": "stopped"}
#: The calls that name a job: how the agent waited for or looked at it.
_BACKGROUND_CALLS = ("exec_wait", "exec_peek", "exec_interrupt")
#: At most this many background jobs go into ``tool_evidence``, newest kept.
MAX_REVIEW_JOBS = 8
#: R1-REV-17: at most this many of the turn's steps are read for a review
#: (newest); ``review._bounded_packet`` shows ten and counts the rest.
MAX_REVIEW_STEP_ROWS = 400


def background_job_of(cell: Mapping[str, Any]) -> dict[str, str] | None:
    """The background job an execution record is, or None for a Cell (R1-RUN-5).

    ``record_background_cell`` files a finished job under the job's id and the
    background Notebook segment; a Cell has a ``c-`` id and its kernel's.
    """
    from openai4s.server.artifacts import BACKGROUND_KERNEL_ID

    job_id = str(cell.get("producing_cell_id") or "")
    if not job_id.startswith("exec-") or cell.get("kernel_id") != BACKGROUND_KERNEL_ID:
        return None
    status = "interrupted" if cell.get("interrupted") else str(cell.get("status") or "")
    return {
        "job_id": job_id,
        "state": _BACKGROUND_STATES.get(status, status or "unknown"),
        "ran_in": BACKGROUND_RAN_IN,
    }


def _last_line(*texts: Any) -> str:
    for text in texts:
        lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
        if lines:
            return lines[-1][:200]
    return ""


def _job_calls(store: Any, root_frame_id: str) -> list[dict]:
    """The session's audited ``exec_wait``/``exec_peek``/``exec_interrupt`` calls.

    Neither the native tools nor ``host.exec_*`` from a Cell record a step,
    so ``tool_evidence`` (built from steps) never showed them; the Host call
    audit log has both.
    """
    lister = getattr(store, "list_session_host_calls", None)
    if not callable(lister):
        return []
    try:
        rows = lister(root_frame_id, limit=2_000)
    except Exception:  # noqa: BLE001 - missing evidence is not a failed review
        return []
    return [row for row in rows if row.get("method") in _BACKGROUND_CALLS]


def _running_jobs(state: Any) -> list[dict]:
    """Jobs still running when the review starts (they have no record yet)."""
    executor = getattr(getattr(state, "dispatcher", None), "_bg_executor", None)
    summaries = getattr(executor, "summaries", None)
    if not callable(summaries):
        return []
    try:
        return [job for job in summaries() if job.get("status") == "running"]
    except Exception:  # noqa: BLE001
        return []


def background_job_evidence(
    store: Any,
    root_frame_id: str,
    cells: list[dict],
    this_turn: Callable[[Mapping[str, Any]], bool],
    running: list[dict],
) -> list[dict[str, Any]]:
    """One ``tool_evidence`` entry per background job of this turn (R1-RUN-5).

    Each says the job ran in its own worker, how it was started, the calls
    that waited for or read it, how it ended, how long it ran and its last
    output line. Jobs still running are listed as such. Newest
    ``MAX_REVIEW_JOBS`` only.
    """
    calls = _job_calls(store, root_frame_id)

    def waits(job_id: str) -> dict[str, int]:
        counted: dict[str, int] = {}
        for row in calls:
            if job_id in str(row.get("args_preview") or ""):
                method = str(row.get("method"))
                counted[method] = counted.get(method, 0) + 1
        return counted

    def waited_words(counted: dict[str, int]) -> str:
        if not counted:
            return "never waited for or read"
        return "waited for or read with " + ", ".join(
            f"{method} x{count}" for method, count in sorted(counted.items())
        )

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cell in cells:
        job = background_job_of(cell)
        if job is None or not this_turn(cell):
            continue
        job_id = job["job_id"]
        seen.add(job_id)
        wall = cell.get("wall_s")
        duration = (
            round(float(wall), 2)
            if isinstance(wall, (int, float)) and not isinstance(wall, bool)
            else None
        )
        started_by = "the user" if cell.get("origin") == "user" else "exec_background"
        counted = waits(job_id)
        last = _last_line(cell.get("error"), cell.get("stdout"))
        entries.append(
            {
                "kind": "background_job",
                "title": f"Background job {job_id}",
                "status": job["state"],
                "summary": (
                    f"started with {started_by}; ran"
                    + (f" {duration} s" if duration is not None else "")
                    + f" in {BACKGROUND_RAN_IN}; {waited_words(counted)}; "
                    + f"ended {job['state']}"
                    + (f"; last output line: {last}" if last else "")
                ),
                "input": {"job_id": job_id, "started_by": started_by, "calls": counted},
                "output": {
                    "state": job["state"],
                    "duration_s": duration,
                    "last_line": last,
                    "record": cell.get("cell_index"),
                },
            }
        )
    for job in running:
        job_id = str(job.get("exec_id") or "")
        if not job_id or job_id in seen:
            continue
        counted = waits(job_id)
        last = str(job.get("output_tail") or "")[:200]
        entries.append(
            {
                "kind": "background_job",
                "title": f"Background job {job_id}",
                "status": "running",
                "summary": (
                    f"still running in {BACKGROUND_RAN_IN} when this review "
                    f"began; {waited_words(counted)}"
                    + (f"; last output line so far: {last}" if last else "")
                ),
                "input": {"job_id": job_id, "calls": counted},
                "output": {"state": "running", "last_line": last},
            }
        )
    return entries[-MAX_REVIEW_JOBS:]


#: R1-REV-18: Host calls that record no step but that an answer can rest on,
#: with what each one did. The rest of the unrecorded methods are
#: introspection (lists, status reads), session or delegation plumbing, or
#: secret-bearing; none of them is evidence for a claim about the science.
REVIEW_HOST_CALLS: dict[str, str] = {
    "memory_search": "recalled from memory",
    "remember": "saved a memory",
    "memory_update": "changed a memory",
    "memory_forget": "deleted a memory",
    "query": "read the session database",
    "collect": "collected delegated children's results",
    "stop_child": "stopped a delegated child",
    "compute_submit": "submitted a remote compute job",
    "compute_status": "checked a remote compute job",
    "compute_result": "fetched a remote compute job's result",
    "compute_cancel": "asked to cancel a remote compute job",
    "compute_ssh": "ran a command on a remote compute host",
    "compute_scp": "copied files to or from a remote compute host",
    "llm": "asked a language model from inside a Cell",
    "judge": "scored with a judge template",
    "view_image": "looked at an image",
}
#: The newest calls of each method shown with their arguments.
_CALLS_SHOWN = 5


def _turn_started_ms(store: Any, root_frame_id: str) -> int | None:
    """When this turn began: its user message's ``created_at``, or None.

    A message steered into the running turn is a user row too, written
    mid-turn; it does not start one.
    """
    lister = getattr(store, "list_messages", None)
    if not callable(lister):
        return None
    try:
        messages = lister(root_frame_id, limit=50, newest_first=True)
    except Exception:  # noqa: BLE001 - missing evidence is not a failed review
        return None
    for message in messages:
        metadata = message.get("metadata")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except ValueError:
                metadata = None
        steered = isinstance(metadata, dict) and metadata.get("steering")
        if message.get("role") != "user" or steered:
            continue
        if message.get("created_at") is not None:
            return int(message["created_at"])
    return None


def host_call_evidence(
    store: Any, root_frame_id: str, since_ms: int | None
) -> list[dict[str, Any]]:
    """One ``tool_evidence`` entry per kind of unrecorded Host call this turn.

    R1-REV-18: a turn that recalled a memory, ran a remote job or called
    ``host.llm`` from a Cell left no step for any of it, so a claim resting
    on that work read to the Reviewer as having no evidence. The Host call
    audit log has each call: its bounded arguments, whether it succeeded
    and the shape of its result (never the result itself).
    """
    if since_ms is None:
        return []
    lister = getattr(store, "list_session_host_calls", None)
    if not callable(lister):
        return []
    try:
        rows = lister(root_frame_id, limit=2_000)
    except Exception:  # noqa: BLE001 - missing evidence is not a failed review
        return []
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        method = str(row.get("method") or "")
        if method in REVIEW_HOST_CALLS and int(row.get("created_at") or 0) >= since_ms:
            grouped.setdefault(method, []).append(row)
    entries: list[dict[str, Any]] = []
    for method, calls in grouped.items():
        failed = sum(1 for row in calls if not row.get("ok"))
        n = len(calls)
        plural = "call" if n == 1 else "calls"
        entries.append(
            {
                "kind": "host_calls",
                "title": f"{method}: {n} {plural}",
                "status": "error" if failed else "done",
                "summary": (
                    f"{n} {method} {plural} this turn ({REVIEW_HOST_CALLS[method]}), "
                    f"{failed} failed; from the Host call audit log, since these "
                    "calls record no step"
                ),
                "input": {"method": method, "calls": n, "failed": failed},
                "output": {
                    "note": (
                        f"the newest {min(n, _CALLS_SHOWN)} of {n}, oldest first; "
                        "args are the audit log's first 500 characters and result "
                        "is its shape only"
                    ),
                    "calls": [
                        {
                            "ok": bool(row.get("ok")),
                            "args": str(row.get("args_preview") or "")[:300],
                            "result": row.get("result_preview"),
                        }
                        for row in calls[-_CALLS_SHOWN:]
                    ],
                },
            }
        )
    return entries


def _destination(config: Any) -> tuple[str, str]:
    """`(provider, endpoint)`: where a request under `config` is sent.

    Read after `dataclasses.replace`, so `LLMConfig.__post_init__` has already
    filled an empty `base_url` the way dispatch would.
    """
    return (
        str(getattr(config, "provider", "") or "").strip().lower(),
        normalize_endpoint(str(getattr(config, "base_url", "") or "")),
    )


def legacy_auto_mode_selection(
    store: ReviewStore,
    root_frame_id: str,
) -> dict[str, Any] | None:
    """Map the old per-session Reviewer bool without widening its authority.

    This is deliberately separate from :meth:`ReviewService.auto_enabled`.
    The legacy manual/after-the-fact Reviewer still inherits the old global
    setting byte-for-byte.  Auto Mode migration recognizes only the scoped
    ``review:auto:<root>`` value, maps true to result ``review_only``, and
    always leaves permission review with the user.
    """

    raw = store.get_setting(f"review:auto:{root_frame_id}")
    if raw is None:
        return None
    enabled = str(raw or "").strip().lower() in _LEGACY_TRUE
    return {
        "preset": "off",
        "result_review_mode": "review_only" if enabled else "off",
        "approvals_reviewer": "user",
    }


@dataclass(frozen=True)
class ReviewPorts:
    """Late-bound gateway providers used by :class:`ReviewService`."""

    state_for: Callable[[str, str], ReviewState]
    emitter_for: Callable[[str], EventSink]
    llm_config_for: Callable[[ReviewState], Any]
    # (evidence, llm_config, root_frame_id). The session id is not used by
    # the reviewer itself: it is what lets the composition root apply the
    # same team-mode LLM quota gate the turn loop applies, since this port
    # reaches the provider without passing through ChatModel.
    review_evidence: Callable[[dict, Any, str], dict]
    providers: Callable[[], Mapping[str, dict]]
    clean_api_key: Callable[[Any], str]
    # A profile's api_key field holds a broker reference once migrated.
    # Reading it raw would send that reference to the provider as if it
    # were a key, failing auth in a way that looks like a bad key.
    resolve_profile_key: Callable[[Mapping[str, Any]], str]
    job_factory: Callable[[str, str], ReviewJob]
    busy_error: Callable[[int, str], Exception]
    run_reviewer: Callable[..., dict | None] | None = None
    review_config_for: Callable[[ReviewState], Any] | None = None
    # Called as ``artifact_excerpt(artifact, workspace=<session workspace>)``.
    artifact_excerpt: Callable[..., str | None] | None = None
    thread_factory: Callable[..., Any] | None = None
    event_factory: Callable[[], threading.Event] | None = None
    now: Callable[[], float] | None = None
    # `ModelProfileService.credential`: the one rule for what a profile is
    # dispatched under (`.usable`, `.api_key`). Without it a profile the
    # Reviewer moves to is dispatched under its own key or none.
    profile_credential: Callable[[Mapping[str, Any]], Any] | None = None
    # (status, message, error_code) -> the gateway's typed refusal, so a
    # client can tell why a review was refused without matching on prose.
    refusal_error: Callable[[int, str, str], Exception] | None = None


#: Why an on-demand review cannot produce a result, decided before any model
#: call (M-75). It used to run anyway and, ~40 s later, end as an empty
#: "Review unavailable" card. The client words these in its own language by
#: the error code ``review_<reason>``; the message is the English fallback.
UNAVAILABLE_MESSAGES = {
    "nothing_to_review": (
        "there is nothing to review yet: this session has no message, Cell or "
        "file; ask the agent something first"
    ),
}


def failure_reason(error: BaseException) -> str:
    """Why a review that did start ended without a verdict.

    ``no_model`` / ``model_unreachable`` / ``model_error`` are the provider;
    ``unusable_answer`` is a reply the reviewer contract cannot read;
    ``internal`` is anything else. A client explains each in its language.
    """

    from openai4s.llm.models import LLMError, MissingCredentialError, TransportError
    from openai4s.review import ReviewError

    if isinstance(error, MissingCredentialError):
        return "no_model"
    if isinstance(error, ReviewError) or isinstance(error, ValueError):
        return "unusable_answer"
    if isinstance(error, (TransportError, TimeoutError, OSError)):
        return "model_unreachable"
    if isinstance(error, LLMError):
        return "model_error"
    return "internal"


#: R1-REV-6: what a review card says when the daemon died while it ran.
RESTART_TEXT = {
    "en": "The check did not finish because the app restarted; nothing was verified.",
    "zh": "应用重启了，这次审阅没有完成；没有核实任何内容。",
}


def settle_after_restart(store: Any, step: Mapping[str, Any], language: str) -> bool:
    """R1-REV-6: settle a review step a dead daemon left open; True if it did.

    A running review ends ``unavailable`` (reason ``daemon_restart``), never
    a pass. Findings handed back to a follow-up that died with the daemon
    read ``unresolved``: nothing checked them.
    """

    from openai4s.server.review_followup import resolution

    output = step.get("output") if isinstance(step.get("output"), dict) else {}
    if step.get("status") == "running":
        store.update_step(
            str(step["step_id"]),
            status="error",
            output={
                "error": RESTART_TEXT["zh" if language == "zh" else "en"],
                "verdict": "unavailable",
                "reason": "daemon_restart",
            },
            summary="Review unavailable",
        )
        return True
    handed_back = output.get("resolution")
    if isinstance(handed_back, dict) and handed_back.get("status") == "in_progress":
        findings = [
            {"id": item.get("finding")}
            for item in handed_back.get("items") or []
            if isinstance(item, dict)
        ]
        settled = resolution({"findings": findings}, None, "daemon_restart")
        store.update_step(
            str(step["step_id"]), output={**output, "resolution": settled}
        )
        return True
    return False


def _pending_background(raw: Any) -> dict[str, str]:
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(step): str(root) for step, root in value.items() if step and root}


def settle_background_reviews(store: Any, language_of: Callable[[str], str]) -> int:
    """Settle the review cards a dead daemon was finishing after their turns.

    The restart sweep reads sessions still marked working. A review finished
    in the background belongs to a turn that already ended, in a session
    marked done, so only the record :meth:`ReviewService.start_background`
    keeps names it. Every review card of such a session is settled as
    :func:`settle_after_restart` settles one; returns how many changed.
    """

    try:
        pending = _pending_background(store.get_setting(BACKGROUND_REVIEWS_SETTING))
    except Exception:  # noqa: BLE001 - an unreadable record settles nothing
        return 0
    settled = 0
    for root_frame_id in sorted(set(pending.values())):
        try:
            language = language_of(root_frame_id)
            start = 0
            while True:
                steps = store.list_steps(root_frame_id, start=start)
                for step in steps:
                    if step.get("kind") == "review":
                        settled += settle_after_restart(store, step, language)
                if len(steps) < 800:
                    break
                start += len(steps)
        except Exception:  # noqa: BLE001 - one bad session must not stop the rest
            continue
    try:
        store.set_setting(BACKGROUND_REVIEWS_SETTING, "{}")
    except Exception:  # noqa: BLE001 - the next start reads it again
        pass
    return settled


@dataclass
class PreparedReview:
    """A Reviewer card opened in its turn, with everything it will read."""

    root_frame_id: str
    step_id: str
    emit: EventSink
    mode: str
    config: Any
    step_input: dict[str, Any]
    evidence: dict[str, Any]
    execution: list[dict[str, Any]]
    artifacts: list[dict]
    changed: list[dict[str, Any]]
    workspace: Path | None


@dataclass(eq=False)
class _BackgroundReview:
    step_id: str
    cancel: threading.Event
    done: threading.Event


class ReviewService:
    """Build evidence, run constrained reviews, and coordinate manual jobs."""

    _RESTORABLE_FRAME_STATUSES = frozenset(
        {"ready", "done", "failed", "cancelled", "completed", "success"}
    )

    def __init__(
        self,
        *,
        store: ReviewStore | ReviewStoreProvider,
        lock: Any,
        jobs: MutableMapping[str, ReviewJob],
        ports: ReviewPorts,
    ) -> None:
        self._store_source = store
        self.lock = lock
        self.jobs = jobs
        self.ports = ports
        self.operations: dict[str, threading.Event] = {}
        self.provider_calls: dict[str, threading.Event] = {}
        # Reviews finishing after their turn, oldest first, per session.
        self.background: dict[str, list[_BackgroundReview]] = {}
        self._background_record_lock = threading.Lock()

    @property
    def store(self) -> ReviewStore:
        source = self._store_source
        return source() if callable(source) else source

    def _event(self) -> threading.Event:
        factory = self.ports.event_factory or threading.Event
        return factory()

    def _thread(self, **kwargs: Any):
        factory = self.ports.thread_factory or threading.Thread
        return factory(**kwargs)

    def _now(self) -> float:
        return (self.ports.now or time.time)()

    def auto_enabled(self, root_frame_id: str) -> bool:
        # G-102: on unless the session or the instance setting says off.
        return auto_review_setting(self.store, root_frame_id)

    def _on_by_default(self, root_frame_id: str) -> bool:
        """Whether auto-review runs only because of the default: nobody set
        it for this session or the instance. Someone who switched it on
        knows what it does; the notice is for everyone else."""

        try:
            return (
                self.store.get_setting(f"review:auto:{root_frame_id}") is None
                and self.store.get_setting("auto_review_enabled") is None
                and auto_review_default()
            )
        except Exception:  # noqa: BLE001
            return False

    def _claim_first_run_notice(self) -> bool:
        """G-102: True exactly once per data directory, for the first
        automatic review, so its card says what it is and where to stop it."""

        try:
            if self.store.get_setting(AUTO_REVIEW_NOTICE_SETTING):
                return False
            self.store.set_setting(AUTO_REVIEW_NOTICE_SETTING, "1")
        except Exception:  # noqa: BLE001 - a notice never blocks a review
            return False
        return True

    def _profile_usable(self, profile: Mapping[str, Any]) -> bool:
        try:
            if self.ports.profile_credential is not None:
                return bool(self.ports.profile_credential(profile).usable)
            return bool(str(self.ports.resolve_profile_key(profile) or "").strip())
        except Exception:  # noqa: BLE001 - an unreadable profile is not usable
            return False

    def _second_model(self, agent_config: Any) -> Mapping[str, Any] | None:
        """H-13: the first usable saved model that is not the agent's own."""

        agent_model = str(getattr(agent_config, "model", "") or "").strip()
        if not agent_model:
            return None
        try:
            profiles = self.store.list_model_profiles()
            known = self.ports.providers()
        except Exception:  # noqa: BLE001 - no second model, not a failed review
            return None
        for profile in profiles:
            if not isinstance(profile, Mapping) or profile.get("deleted_at"):
                continue
            model = str(profile.get("model") or "").strip()
            provider = str(profile.get("provider") or "").strip().lower()
            if not model or model == agent_model:
                continue
            if known and provider not in known:
                continue
            if self._profile_usable(profile):
                return profile
        return None

    def model_choice(
        self, root_frame_id: str, agent_config: Any
    ) -> tuple[str, str, Mapping[str, Any] | None]:
        """Which model reviews this session, and why (H-13).

        ``(choice, model, profile)``: ``session`` or ``instance`` when someone
        chose a Review model (an explicit choice always wins, including the
        session's "agent model" sentinel); else ``second_model``, the first
        usable profile in Settings -> Models whose model is not the agent's;
        else ``agent``. An empty model means the agent's own.
        """

        local_model = self.store.get_setting(f"review:model:{root_frame_id}")
        if local_model is not None:
            model = "" if local_model == "__agent__" else str(local_model).strip()
            return ("session", model, None)
        instance = str(self.store.get_setting("reviewer_model") or "").strip()
        if instance:
            return ("instance", instance, None)
        second = self._second_model(agent_config)
        if second is not None:
            return ("second_model", str(second.get("model") or "").strip(), second)
        return ("agent", "", None)

    def reviewer_identity(self, state: ReviewState, config: Any) -> dict[str, Any]:
        """What the review record says about who reviewed (H-13)."""

        agent = self.ports.llm_config_for(state)
        choice, _model, _profile = self.model_choice(state.root_frame_id, agent)
        model = str(getattr(config, "model", "") or "").strip()
        agent_model = str(getattr(agent, "model", "") or "").strip()
        return {
            "model": model or None,
            "provider": str(getattr(config, "provider", "") or "") or None,
            "choice": choice,
            "same_model_as_agent": bool(model) and model == agent_model,
        }

    def llm_config(self, state: ReviewState):
        """Resolve the Reviewer model while retaining the agent-model sentinel."""
        config = self.ports.llm_config_for(state)
        _choice, model, profile = self.model_choice(state.root_frame_id, config)
        overrides: dict = {"timeout_s": min(float(config.timeout_s), REVIEW_TIMEOUT_S)}
        if model:
            if profile is None:
                profile = next(
                    (
                        item
                        for item in self.store.list_model_profiles()
                        if str(item.get("model") or "").strip() == model
                    ),
                    None,
                )
            provider = str((profile or {}).get("provider") or "").strip()
            if not provider:
                provider = next(
                    (
                        name
                        for name, spec in self.ports.providers().items()
                        if str(spec.get("model") or "").strip() == model
                    ),
                    "",
                )
            overrides["model"] = model
            if provider:
                overrides["provider"] = provider
            if profile is not None or (provider and provider != config.provider):
                # Empty means this profile's provider/environment default,
                # never the agent's possibly unrelated proxy or LAN endpoint.
                overrides["base_url"] = str(
                    (profile or {}).get("base_url") or ""
                ).strip()
        try:
            reviewer = dataclasses.replace(config, **overrides)
        except Exception:  # noqa: BLE001 - preserve the agent config fallback
            return config
        # Always assign after replace: __post_init__ refills an intentionally
        # empty key from the environment even when the destination stayed put.
        if _destination(reviewer) != _destination(config) or (
            profile and profile.get("api_key")
        ):
            reviewer.api_key = self._profile_api_key(
                profile
                if profile is not None
                else {
                    "provider": reviewer.provider,
                    "base_url": reviewer.base_url,
                    "model": reviewer.model,
                }
            )
        else:
            reviewer.api_key = config.api_key
        return reviewer

    def _profile_api_key(self, profile: Mapping[str, Any]) -> str:
        if self.ports.profile_credential is None:
            return self.ports.resolve_profile_key(profile)
        credential = self.ports.profile_credential(profile)
        return str(credential.api_key or "") if credential.usable else ""

    @staticmethod
    def artifact_excerpt(
        artifact: dict, *, workspace: Path | str | None = None
    ) -> str | None:
        path = artifact.get("path")
        if not path:
            return None
        filename = str(artifact.get("filename") or path).lower()
        content_type = str(artifact.get("content_type") or "").lower()
        readable = (
            content_type.startswith("text/")
            or content_type
            in {
                "application/json",
                "application/xml",
                "application/javascript",
            }
            or filename.endswith((".md", ".txt", ".csv", ".tsv", ".json", ".py", ".r"))
        )
        if not readable:
            return None
        try:
            # R1-ART-14: open first and decide on what was opened (no link out
            # of ``workspace``, a regular file), then read from that descriptor.
            descriptor = open_for_review(path, workspace)
        except OSError:
            return None
        if descriptor is None:
            return None
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            # Read-bounded, for the reason `artifact_refs._read_snapshot` gives:
            # slicing after `read_bytes()` caps the excerpt, not the allocation.
            data = os.read(descriptor, 8_000)
        except OSError:
            return None
        finally:
            os.close(descriptor)
        return data.decode("utf-8", errors="replace")

    def run(
        self,
        state: ReviewState,
        emit: EventSink,
        *,
        user_text: str,
        assistant_text: str,
        artifact_versions_before: dict[str, str | None],
        cell_count_before: int,
        step_count_before: int = 0,
        mode: str = "auto",
        recheck: list[dict[str, Any]] | None = None,
        cancel: threading.Event | None = None,
    ) -> dict | None:
        """Persist and stream one constrained Reviewer step, and wait for it.

        H-15: ``recheck`` (the findings a follow-up was given, each with the
        agent's reported outcome) makes it the light re-review: only those
        findings are checked, with at most ``RECHECK_MAX_STEPS`` tool steps.
        The session's Stop (``state.cancel``) cancels it, or ``cancel`` if the
        review has a signal of its own.
        """
        prepared = self.prepare(
            state,
            emit,
            user_text=user_text,
            assistant_text=assistant_text,
            artifact_versions_before=artifact_versions_before,
            cell_count_before=cell_count_before,
            step_count_before=step_count_before,
            mode=mode,
            recheck=recheck,
        )
        if prepared is None:
            return None
        return self.complete(prepared, cancel=cancel or state.cancel)

    def prepare(
        self,
        state: ReviewState,
        emit: EventSink,
        *,
        user_text: str,
        assistant_text: str,
        artifact_versions_before: dict[str, str | None],
        cell_count_before: int,
        step_count_before: int = 0,
        mode: str = "auto",
        recheck: list[dict[str, Any]] | None = None,
    ) -> PreparedReview | None:
        """Open the Reviewer card and gather what it will read, now.

        A review finished after its turn ended reads only what is gathered
        here: by then the next turn may have added Cells, steps or a new
        submitted output. None when there is nothing left to finish -- the
        session was stopped first, or the evidence could not be read -- and
        the card already says which.
        """
        root_frame_id = state.root_frame_id
        if recheck:
            mode = "recheck"
        step_id = f"review-{uuid.uuid4().hex[:12]}"
        config_provider = self.ports.review_config_for or self.llm_config
        # A verdict is a bounded JSON answer. With the model's default thinking
        # a reasoning model spent its whole 1 800-token budget reasoning (1 471
        # of 1 515 tokens on doubao-seed-evolving) and every review ended "no
        # valid JSON object", 59-87 s after the answer.
        config = with_least_thinking(config_provider(state))
        step_input: dict[str, Any] = {
            "mode": mode,
            "model": config.model or None,
            # H-13: who reviewed, and whether it is the model that answered.
            "reviewer": self.reviewer_identity(state, config),
        }
        if (
            mode == "auto"
            and self._on_by_default(root_frame_id)
            and self._claim_first_run_notice()
        ):
            step_input["first_run_notice"] = True
        self.store.add_step(
            step_id=step_id,
            frame_id=root_frame_id,
            kind="review",
            title="Reviewer",
            input=step_input,
            status="running",
        )
        emit(
            {
                "type": "step",
                "frame_id": root_frame_id,
                "step_id": step_id,
                "kind": "review",
                "title": "Reviewer",
                "input": dict(step_input),
                "status": "running",
            }
        )
        try:
            workspace = _local_workspace(state)
            artifacts = self.store.list_artifacts({"root_frame_id": root_frame_id})
            changed = []
            changed_total = 0
            for artifact in artifacts:
                artifact_id = artifact.get("artifact_id") or artifact.get("id")
                if not artifact_id:
                    continue
                latest = artifact.get("latest_version_id")
                if (
                    artifact_id in artifact_versions_before
                    and artifact_versions_before[artifact_id] == latest
                ):
                    continue
                changed_total += 1
                if len(changed) >= 64:
                    continue
                resolved_path = artifact.get(
                    "path"
                ) or self.store.resolve_artifact_path(artifact_id)
                artifact_with_path = {**artifact, "path": resolved_path}
                # H-23: whether the file is still in the working directory,
                # not whether its snapshot is (that outlives a deletion).
                live_path = (
                    artifact.get("path")
                    or (
                        (self.store.version_meta(str(latest)) or {}).get("path")
                        if latest
                        else None
                    )
                    or resolved_path
                )
                item = {
                    "artifact_id": artifact_id,
                    "filename": artifact.get("filename"),
                    "content_type": artifact.get("content_type"),
                    "size_bytes": artifact.get("size_bytes"),
                    "latest_version_id": latest,
                    "exists": bool(live_path and Path(str(live_path)).is_file()),
                }
                excerpt = (
                    # R1-REV-5: a version without a snapshot is read at its
                    # workspace path, where a Cell may have planted a link;
                    # R1-ART-14: the reader decides on the file it opened.
                    (self.ports.artifact_excerpt or self.artifact_excerpt)(
                        artifact_with_path, workspace=workspace
                    )
                    if len(changed) < 12
                    else None
                )
                if excerpt:
                    item["excerpt"] = excerpt
                changed.append(item)

            # H-5: the whole session's record, each Cell marked with the turn it
            # ran in. Slicing at `cell_count_before` left a second turn's
            # reviewer blind to the 17 Cells the answer summarized, and it
            # reported their results as having no execution evidence.
            # The packet builder bounds what reaches the model.
            # R1-REV-3: of the branch this turn ran on, not every branch.
            cells, this_turn = _turn_cells(
                self.store,
                root_frame_id,
                getattr(state, "branch_id", None),
                cell_count_before,
            )
            execution = []
            for cell in cells:
                entry = {
                    "cell_index": cell.get("cell_index"),
                    "turn": "this" if this_turn(cell) else "earlier",
                    # H-8: the measured duration, seconds (None if unknown).
                    "wall_s": cell.get("wall_s"),
                    "source": str(cell.get("code") or ""),
                    "stdout": str(cell.get("stdout") or ""),
                    "stderr": str(cell.get("stderr") or ""),
                    "error": str(cell.get("error") or ""),
                    "status": cell.get("status"),
                    "files_written": cell.get("files_written") or [],
                    "files_read": cell.get("files_read") or [],
                }
                # R1-RUN-5: a background job's record, marked as one.
                job = background_job_of(cell)
                if job is not None:
                    entry["background_job"] = job
                execution.append(entry)

            tool_evidence = []
            # R1-REV-17: every step of the turn, up to MAX_REVIEW_STEP_ROWS;
            # the packet chooses which to show by outcome and counts the
            # rest. A [-32:] cut here dropped an early failure unseen.
            tool_start = max(
                step_count_before,
                self.store.step_count(root_frame_id) - MAX_REVIEW_STEP_ROWS,
            )
            for step in self.store.list_steps(
                root_frame_id,
                start=tool_start,
                limit=MAX_REVIEW_STEP_ROWS,
            ):
                if step.get("kind") == "review":
                    continue
                tool_evidence.append(
                    {
                        "kind": step.get("kind"),
                        "title": step.get("title"),
                        "status": step.get("status"),
                        "summary": step.get("summary"),
                        "input": step.get("input"),
                        "output": step.get("output"),
                    }
                )
            # R1-RUN-5: background jobs record no step; list this turn's here.
            tool_evidence.extend(
                background_job_evidence(
                    self.store, root_frame_id, cells, this_turn, _running_jobs(state)
                )
            )
            # R1-REV-18: the Host calls an answer can rest on that record no step.
            tool_evidence.extend(
                host_call_evidence(
                    self.store,
                    root_frame_id,
                    _turn_started_ms(self.store, root_frame_id),
                )
            )

            evidence = {
                "user_request": user_text[:16_000],
                "final_answer": assistant_text[:24_000],
                "submitted_output": getattr(
                    getattr(state, "dispatcher", None),
                    "last_output",
                    None,
                ),
                "execution": execution,
                "tool_evidence": tool_evidence,
                "tool_steps_not_read": max(0, tool_start - step_count_before),
                "changed_artifacts": changed,
                "changed_artifact_count": changed_total,
                "omitted_artifact_count": max(0, changed_total - len(changed)),
            }
            if recheck:
                evidence["recheck"] = [dict(item) for item in recheck]
        except Exception as error:  # noqa: BLE001 - review never fails main work
            self._settle_unavailable(root_frame_id, step_id, emit, error)
            return None
        prepared = PreparedReview(
            root_frame_id=root_frame_id,
            step_id=step_id,
            emit=emit,
            mode=mode,
            config=config,
            step_input=step_input,
            evidence=evidence,
            execution=execution,
            artifacts=artifacts,
            changed=changed,
            workspace=workspace,
        )
        if state.cancel.is_set():
            self.abandon(prepared)
            return None
        return prepared

    def complete(
        self,
        prepared: PreparedReview,
        *,
        cancel: threading.Event,
        wait_s: float = 0.0,
    ) -> dict | None:
        """Ask the Reviewer about ``prepared`` and settle its card.

        ``cancel`` ends the wait; the provider request itself finishes on its
        own thread and is still accounted for. With ``wait_s`` a review that
        finds another of the session's reviews in flight, or one a person
        asked for, waits up to that long for it instead of failing at once.
        """
        root_frame_id = prepared.root_frame_id
        step_id = prepared.step_id
        emit = prepared.emit
        mode = prepared.mode
        changed = prepared.changed
        execution = prepared.execution
        evidence = dict(prepared.evidence)
        try:
            if cancel.is_set():
                self.abandon(prepared)
                return None
            review_done = self._event()
            review_cancelled = self._event()
            review_box: dict = {}

            def invoke_review() -> None:
                try:
                    review_box["result"] = self.ports.review_evidence(
                        evidence,
                        prepared.config,
                        root_frame_id,
                    )
                except Exception as review_error:  # noqa: BLE001
                    review_box["error"] = review_error
                finally:
                    # Account on the captured call before publishing completion.
                    # Stop may have released its owner; the next review cannot
                    # inherit this result or bypass its late usage.
                    from openai4s.storage.governance import record_review_llm_usage

                    result = review_box.get("result") or {}
                    usage = result.get(
                        "usage", getattr(review_box.get("error"), "usage", None)
                    )
                    charge = "result" in review_box or not getattr(
                        review_box.get("error"), "llm_not_started", False
                    )
                    # Two writers, two trys. The legacy per-frame counter is a
                    # display projection; the governance row is the ledger the
                    # quota check reads. Sharing one `except: pass` meant a
                    # failed counter write -- a closed Store generation on this
                    # detached thread is the live case -- silently skipped the
                    # ledger too, so the spend simply disappeared.
                    if charge:
                        try:
                            from openai4s.llm.usage import measured_usage

                            counters = measured_usage(usage)
                            self.store.add_frame_tokens(
                                root_frame_id,
                                input_tokens=counters.get("input_tokens", 0),
                                output_tokens=counters.get("output_tokens", 0),
                            )
                        except Exception:  # accounting must not replace the result
                            pass
                        try:
                            # H-57: a follow-up's re-check is its own purpose.
                            record_review_llm_usage(
                                self.store,
                                root_frame_id,
                                usage,
                                purpose=(
                                    "review_recheck" if mode == "recheck" else "review"
                                ),
                                # The Usage page's model table names the
                                # Reviewer's model, not a blank row.
                                model=str(result.get("model") or "") or None,
                            )
                        except Exception:  # noqa: BLE001 - same contract
                            pass
                    review_done.set()
                    self._release_provider_call(root_frame_id, review_done)
                    if review_cancelled.is_set():
                        try:
                            self._settle_cancelled(prepared, "finished")
                        except Exception:  # noqa: BLE001 - best-effort cleanup
                            pass

            if not self._claim_provider_call(
                root_frame_id, review_done, cancel, wait_s
            ):
                self.abandon(prepared)
                return None
            try:
                # H-7: read-only tools over this session's record, handed to
                # the reviewer through the evidence it already receives. Built
                # once the call may start: its deadline counts from here.
                max_steps, deadline_s = review_tool_budget()
                if mode == "recheck":
                    max_steps = min(max_steps, RECHECK_MAX_STEPS)
                if max_steps:
                    evidence["reader"] = ReviewReader(
                        cells=execution,
                        artifacts=prepared.artifacts,
                        resolve_artifact_path=self.store.resolve_artifact_path,
                        workspace=prepared.workspace,
                        max_steps=max_steps,
                        deadline_s=deadline_s,
                        should_stop=review_cancelled.is_set,
                    )
                self._thread(
                    target=invoke_review,
                    name=f"openai4s-review-call-{root_frame_id}",
                    daemon=True,
                ).start()
            except BaseException:
                # Nothing will finish the claimed call: free it, or every
                # later review of the session reads "still finishing".
                review_done.set()
                self._release_provider_call(root_frame_id, review_done)
                raise
            while not review_done.wait(0.2):
                if cancel.is_set():
                    review_cancelled.set()
                    self._settle_cancelled(
                        prepared,
                        "finishing",
                        summary="Review cancelled · provider request finishing",
                    )
                    return None

            if review_box.get("error") is not None:
                raise review_box["error"]
            result = review_box["result"]
            result["reviewer"] = dict(prepared.step_input["reviewer"])
            result["reviewed_artifacts"] = [
                artifact["artifact_id"] for artifact in changed
            ]
            # G-109: the exact version of each file the review looked at, so
            # Provenance -> Review can show these findings on that version.
            result["reviewed_versions"] = {
                artifact["artifact_id"]: artifact["latest_version_id"]
                for artifact in changed
                if artifact.get("latest_version_id")
            }
            # H-17: the step and answer sentence each finding names.
            attach_refs(
                result.get("issues"), execution, evidence.get("submitted_output")
            )
            summary = result.get("summary") or "No issues found"
            self.store.update_step(
                step_id,
                status="done",
                output=result,
                summary=summary,
            )
            emit(
                {
                    "type": "step_update",
                    "frame_id": root_frame_id,
                    "step_id": step_id,
                    "status": "done",
                    "output": result,
                    "summary": summary,
                }
            )
            # G-103: the caller can settle this card after a follow-up turn.
            return {**result, "step_id": step_id}
        except Exception as error:  # noqa: BLE001 - review never fails main work
            self._settle_unavailable(root_frame_id, step_id, emit, error)
            return None

    def abandon(self, prepared: PreparedReview) -> None:
        """Close a prepared card that will not be asked: the session stopped."""

        self._settle_cancelled(prepared, "not_started")

    def _settle_cancelled(
        self,
        prepared: PreparedReview,
        provider_call: str,
        *,
        summary: str = "Review cancelled",
    ) -> None:
        output = {"verdict": "cancelled", "provider_call": provider_call}
        self.store.update_step(
            prepared.step_id,
            status="cancelled",
            output=output,
            summary=summary,
        )
        prepared.emit(
            {
                "type": "step_update",
                "frame_id": prepared.root_frame_id,
                "step_id": prepared.step_id,
                "status": "cancelled",
                "output": output,
                "summary": summary,
            }
        )

    def _settle_unavailable(
        self,
        root_frame_id: str,
        step_id: str,
        emit: EventSink,
        error: BaseException,
    ) -> None:
        output = {
            "error": str(error)[:500],
            "verdict": "unavailable",
            # M-75: why, as a code the card explains in the UI language.
            "reason": failure_reason(error),
        }
        self.store.update_step(
            step_id,
            status="error",
            output=output,
            summary="Review unavailable",
        )
        emit(
            {
                "type": "step_update",
                "frame_id": root_frame_id,
                "step_id": step_id,
                "status": "error",
                "output": output,
                "summary": "Review unavailable",
            }
        )

    def _claim_provider_call(
        self,
        root_frame_id: str,
        done: threading.Event,
        cancel: threading.Event,
        wait_s: float,
    ) -> bool:
        """Make ``done`` the session's one provider call; False if cancelled.

        Without ``wait_s`` a call still in flight -- one a Stop released while
        its request finishes -- is refused at once. Waiting, a review also
        lets one a person asked for (a pending manual job) go first.
        """

        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            with self.lock:
                previous = self.provider_calls.get(root_frame_id)
                busy = previous is not None and not previous.is_set()
                if not busy and (wait_s <= 0 or root_frame_id not in self.operations):
                    self.provider_calls[root_frame_id] = done
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("a previous review call is still finishing")
            if cancel.wait(min(remaining, 0.2)):
                return False

    def _release_provider_call(self, root_frame_id: str, done: threading.Event) -> None:
        with self.lock:
            if self.provider_calls.get(root_frame_id) is done:
                self.provider_calls.pop(root_frame_id, None)

    def start_background(
        self,
        prepared: PreparedReview,
        *,
        on_done: Callable[[dict | None], None] | None = None,
    ) -> None:
        """Finish ``prepared`` after its turn, on a thread of its own.

        The turn ends with its answer; the card goes on to its verdict. The
        next turn's Stop is about the next turn and does not reach it -- only
        :meth:`cancel_background_locked` (the session is closed) does. Two of a
        session's reviews run one after the other, never failing on each
        other. ``on_done`` gets the review (None when it produced none) unless
        it was cancelled. Until it returns, :meth:`call_inflight` is True.
        """

        root_frame_id = prepared.root_frame_id
        entry = _BackgroundReview(
            step_id=prepared.step_id, cancel=self._event(), done=self._event()
        )
        with self.lock:
            queue = self.background.setdefault(root_frame_id, [])
            previous = queue[-1] if queue else None
            queue.append(entry)
        self._note_background(prepared.step_id, root_frame_id)

        def finish() -> None:
            try:
                if previous is not None:
                    previous.done.wait(BACKGROUND_WAIT_S)
                review = self.complete(
                    prepared, cancel=entry.cancel, wait_s=BACKGROUND_WAIT_S
                )
                if on_done is not None and not entry.cancel.is_set():
                    on_done(review)
            finally:
                self._end_background(entry, root_frame_id)

        try:
            self._thread(
                target=finish,
                name=f"openai4s-review-after-turn-{root_frame_id}",
                daemon=True,
            ).start()
        except Exception as error:  # noqa: BLE001 - review never fails main work
            self._end_background(entry, root_frame_id)
            self._settle_unavailable(
                root_frame_id, prepared.step_id, prepared.emit, error
            )

    def _end_background(self, entry: _BackgroundReview, root_frame_id: str) -> None:
        self._note_background(entry.step_id, None)
        with self.lock:
            queue = self.background.get(root_frame_id) or []
            if entry in queue:
                queue.remove(entry)
            if not queue:
                self.background.pop(root_frame_id, None)
        entry.done.set()

    def _note_background(self, step_id: str, root_frame_id: str | None) -> None:
        """Record (or, with None, forget) a card a background review holds open.

        A daemon that dies first leaves the card ``running`` in a session
        marked done, which the restart sweep of working sessions never reads;
        :func:`settle_background_reviews` reads this record instead.
        """

        try:
            with self._background_record_lock:
                pending = _pending_background(
                    self.store.get_setting(BACKGROUND_REVIEWS_SETTING)
                )
                if root_frame_id is None:
                    if pending.pop(step_id, None) is None:
                        return
                else:
                    pending[step_id] = root_frame_id
                self.store.set_setting(
                    BACKGROUND_REVIEWS_SETTING, json.dumps(pending, sort_keys=True)
                )
        except Exception:  # noqa: BLE001 - only restart recovery reads it
            pass

    def cancel_background_locked(self, root_frame_id: str) -> bool:
        """Cancel the session's background reviews; True if there were any."""

        queue = self.background.get(root_frame_id) or []
        for entry in queue:
            entry.cancel.set()
        return bool(queue)

    def join_background(self, root_frame_id: str, timeout: float = 30.0) -> bool:
        """Wait for the session's background reviews; True once none is left."""

        deadline = time.monotonic() + timeout
        while True:
            with self.lock:
                queue = list(self.background.get(root_frame_id) or [])
            if not queue:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            queue[-1].done.wait(remaining)

    def cancel(self, root_frame_id: str) -> None:
        """Reserve cancellation even before the session state is available."""
        with self.lock:
            self.cancel_locked(root_frame_id)

    def cancel_locked(self, root_frame_id: str) -> None:
        """Set a pending operation's signal while the shared lock is held."""
        pending = self.operations.get(root_frame_id)
        if pending is not None:
            pending.set()

    def call_inflight(self, root_frame_id: str) -> bool:
        """Return whether an operation or uncancellable provider call remains."""
        with self.lock:
            if root_frame_id in self.operations or self.background.get(root_frame_id):
                return True
            provider_call = self.provider_calls.get(root_frame_id)
            return bool(provider_call is not None and not provider_call.is_set())

    def unavailable_reason(self, root_frame_id: str) -> str | None:
        """Why a review of this session cannot produce a result, or None.

        Cheap and store-only: no provider call and no session state, which is
        deliberately acquired on the job thread (Stop must be able to cancel a
        review that is still waiting for it). A missing reviewer key is not
        decided here: the provider layer refuses it before any request, so the
        card reports it at once as ``no_model``.
        """

        store = self.store
        if int(store.message_count(root_frame_id) or 0) > 0:
            return None
        if store.list_cells(root_frame_id):
            return None
        if store.list_artifacts({"root_frame_id": root_frame_id}):
            return None
        return "nothing_to_review"

    def _refuse(self, reason: str) -> Exception:
        message = UNAVAILABLE_MESSAGES[reason]
        if self.ports.refusal_error is not None:
            return self.ports.refusal_error(409, message, f"review_{reason}")
        return self.ports.busy_error(409, message)

    def submit(self, root_frame_id: str, project_id: str) -> ReviewJob:
        """Run an on-demand Reviewer without adding conversation messages."""
        # M-75: refuse up front what cannot produce a result, instead of a
        # card that says "Review unavailable" after the provider timeout.
        reason = self.unavailable_reason(root_frame_id)
        if reason is not None:
            raise self._refuse(reason)
        job = self.ports.job_factory(
            f"review-job-{uuid.uuid4().hex[:12]}",
            root_frame_id,
        )
        operation_cancel = self._event()
        with self.lock:
            provider_call = self.provider_calls.get(root_frame_id)
            if (
                root_frame_id in self.operations
                or self.background.get(root_frame_id)
                or (provider_call is not None and not provider_call.is_set())
            ):
                raise self.ports.busy_error(
                    409,
                    "a previous review call is still finishing",
                )
            done = [
                job_id
                for job_id, existing in self.jobs.items()
                if existing.done.is_set()
                and (self._now() - (existing.finished_at or 0)) > 300
            ]
            for job_id in done:
                self.jobs.pop(job_id, None)
            self.operations[root_frame_id] = operation_cancel
            self.jobs[job.job_id] = job

        def target() -> None:
            emit = self.ports.emitter_for(root_frame_id)
            frame_status = "ready"
            job_result: dict | None = None
            job_error: str | None = None
            try:
                state = self.ports.state_for(root_frame_id, project_id)
                with state.execution_barrier():
                    current_frame = self.store.get_frame(root_frame_id) or {}
                    frame_status = str(current_frame.get("status") or "ready")
                    if frame_status not in self._RESTORABLE_FRAME_STATUSES:
                        frame_status = "ready"
                        self.store.update_frame(
                            root_frame_id,
                            status=frame_status,
                        )
                    if operation_cancel.is_set():
                        state.cancel.set()
                    emit(
                        {
                            "type": "frame_update",
                            "frame_id": root_frame_id,
                            "status": "processing",
                        }
                    )
                    branch_reader = getattr(self.store, "list_branch_messages", None)
                    active_branch = getattr(self.store, "active_session_branch", None)
                    if callable(branch_reader) and callable(active_branch):
                        messages = branch_reader(
                            root_frame_id,
                            branch_id=active_branch(root_frame_id),
                            limit=None,
                        )[-1000:]
                    else:
                        message_count = self.store.message_count(root_frame_id)
                        messages = self.store.list_messages(
                            root_frame_id,
                            start=max(0, message_count - 1000),
                            limit=1000,
                        )
                    last_user = max(
                        (
                            index
                            for index, message in enumerate(messages)
                            if message.get("role") == "user"
                        ),
                        default=-1,
                    )
                    user_text = (
                        str(messages[last_user].get("content") or "")
                        if last_user >= 0
                        else ""
                    )
                    assistant_text = "\n\n".join(
                        str(message.get("content") or "")
                        for message in messages[last_user + 1 :]
                        if message.get("role") == "assistant"
                    ).strip()
                    reviewer = self.ports.run_reviewer or self.run
                    result = reviewer(
                        state,
                        emit,
                        user_text=user_text,
                        assistant_text=assistant_text,
                        artifact_versions_before={},
                        cell_count_before=0,
                        step_count_before=0,
                        mode="manual",
                        # Not ``state.cancel``: this review holds the session's
                        # turn without a place in its queue, and whatever is
                        # admitted meanwhile clears that one. A Stop or a
                        # deletion would then wait for the model's answer.
                        cancel=operation_cancel,
                    )
                    job_status = (
                        "cancelled"
                        if operation_cancel.is_set() or state.cancel.is_set()
                        else "completed"
                    )
                    job_result = {
                        "status": job_status,
                        "frame_id": root_frame_id,
                        "review": result,
                    }
            except Exception as error:  # noqa: BLE001
                job_error = str(error)
            finally:
                try:
                    emit(
                        {
                            "type": "frame_update",
                            "frame_id": root_frame_id,
                            "status": frame_status,
                        }
                    )
                except Exception:
                    pass
                with self.lock:
                    if self.operations.get(root_frame_id) is operation_cancel:
                        self.operations.pop(root_frame_id, None)
                job.finish(result=job_result, error=job_error)

        thread = self._thread(
            target=target,
            name=f"openai4s-review-{root_frame_id}",
            daemon=True,
        )
        job.thread = thread
        try:
            thread.start()
        except Exception:
            with self.lock:
                if self.operations.get(root_frame_id) is operation_cancel:
                    self.operations.pop(root_frame_id, None)
                self.jobs.pop(job.job_id, None)
            raise
        return job


__all__ = [
    "AUTO_REVIEW_DEFAULT_ENV",
    "AUTO_REVIEW_NOTICE_SETTING",
    "BACKGROUND_REVIEWS_SETTING",
    "PreparedReview",
    "ReviewPorts",
    "ReviewService",
    "auto_review_default",
    "auto_review_setting",
    "legacy_auto_mode_selection",
    "settle_background_reviews",
]
