"""Bounded sub-agent delegation, cancellation, progress, and live steering.

``host.delegate`` creates a tree, not a collection of unrelated runners.  The
tree owns the session-wide spawn budget and child identities; each runner only
owns its direct children and executor.  A context variable carries that tree
through child construction, so a grandchild created by ``Agent.__post_init__``
cannot reset the budget accidentally.

Cancellation is exact and deterministic.  ``stop_child`` marks the target and
all descendants, cancels pending futures, and interrupts only the foreground
Kernel(s) owned by those child Agents.  A stopped child can never publish a
late output.  Steering messages are queued in memory and consumed by the child
context policy at model turn boundaries instead of being appended only once at
startup.
"""

from __future__ import annotations

import contextvars
import dataclasses
import math
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, TimeoutError
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from openai4s.agent.cell_record import DelegatedCellRecorder, compose_cell_hooks
from openai4s.agent.child_model import (
    ChildModelError,
    CredentialResolver,
    child_llm_config,
)
from openai4s.agent.delegation_files import (
    ChildWriteCollector,
    ChildWriteRegistry,
    files_written_field,
)
from openai4s.agent.delegation_inputs import (
    InputError,
    check_inputs,
    compare_inputs,
    declared_deviations,
    inputs_brief,
    resolve_inputs,
)
from openai4s.agent.delegation_workspace import (
    materialize_outputs_into_parent,
    prepare_child_scratch,
    private_scratch_enabled,
    publish_child_outputs,
)
from openai4s.agent.models import KernelEnvSpec
from openai4s.agent.runtime import CompactionPolicy
from openai4s.config import Config
from openai4s.host.delegation_policy import child_execution_policy
from openai4s.host.delegation_view import (
    PERSONA_OPENER,
    role_of,
    title_of,
    titles_for,
)
from openai4s.host.output_fields import delegated_output, output_fields_brief
from openai4s.observability import carry_context, delegate_step
from openai4s.security.sandbox import KernelReadIsolation
from openai4s.storage.delegation import project_browser_artifact_evidence
from openai4s.storage.delegation_attempts import (
    DelegationRequestConflict,
    delegation_identity,
    request_sha256,
)

FANOUT_CAP = 48
SESSION_CAP = 1000
MAX_DEPTH = 4

DELEGATION_PROCESS_INSTANCE_ID = f"delegation-{uuid.uuid4()}"

_TERMINAL = frozenset({"done", "failed", "stopped"})

#: Severity order for the machine-readable completion contract. A child's
#: declaration is input to the envelope build, never the record: machine
#: checks may move the status DOWN this ranking, never up.
_TASK_STATUS_RANK = {"completed": 0, "partial": 1, "blocked": 2, "failed": 3}

#: task_status values that mean "the task is not done" — the bounded retry
#: option re-runs a child exactly when its envelope lands on one of these.
_RETRYABLE_STATUS = frozenset({"partial", "blocked", "failed"})

#: Alias keys under which a structured completion carries its limitations
#: (mirrors the projection aliases in openai4s/server/completions.py without
#: importing the server layer into the delegation core).
_LIMITATION_ALIASES = ("limitations", "caveats", "限制", "局限性")

#: Record-consistency check for one child frame. It never hashes file bytes.
_EVIDENCE_SCOPE = "version_and_producer"
#: Items one evidence envelope keeps. The live socket event reuses it
#: (``workbench_state._bounded_artifact_evidence``), so both say the same.
EVIDENCE_ITEM_CAP = 12
_EVIDENCE_TEXT_LIMIT = 200
_EVIDENCE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_CELL_STATUS = frozenset({"ok", "error", "interrupted"})
_EVIDENCE_CAPTURE_KINDS = frozenset(
    {"version_created", "same_cell_merge", "head_checksum_reused"}
)
_EVIDENCE_REASONS = (
    "other_frame",
    "no_checksum",
    "no_snapshot",
    "snapshot_missing",
    "size_mismatch",
    "cell_not_recorded",
    "cell_failed",
    "cell_other_frame",
    "no_cell_receipt",
)


class DelegationError(RuntimeError):
    pass


class DelegationConflictError(DelegationError):
    """Same durable request key, different digest — HTTP 409."""

    http_status = 409


class DelegationBudget:
    """Session-scoped, injectable budget shared by every runner in a tree.

    ``spawned`` is cumulative and enforces the historical whole-session cap;
    releasing a finished child only decrements ``active`` and never refunds a
    spawn.  Gateway can keep one instance on SessionState and inject it into a
    fresh root runner each turn without relying on module-global lifecycle.
    """

    def __init__(
        self,
        root_frame_id: str | None = None,
        *,
        limit: int | None = None,
        initial_usage: Mapping[str, Any] | None = None,
        store: Any | None = None,
        owner_instance_id: str | None = None,
        runner_instance_id: str | None = None,
    ) -> None:
        initial = dict(initial_usage or {})
        if limit is None:
            limit = int(initial.get("limit") or SESSION_CAP)
        if limit < 1:
            raise ValueError("delegation budget limit must be positive")
        self.root_frame_id = root_frame_id
        self.limit = int(limit)
        self._lock = threading.Lock()
        self._spawned = max(0, int(initial.get("spawned") or 0))
        self._active = max(0, int(initial.get("active") or 0))
        self._sequence = max(0, int(initial.get("sequence") or 0))
        self._store = store
        self._owner_instance_id = owner_instance_id
        self._runner_instance_id = runner_instance_id
        self._request_index: dict[tuple[str, str], dict[str, Any]] = {}

    def reserve(
        self,
        count: int,
        *,
        depth: int,
        parent_child_id: str | None = None,
    ) -> list[str]:
        if count < 0:
            raise ValueError("delegation reservation must not be negative")
        with self._lock:
            if self._durable:
                try:
                    reservation = self._store.reserve_delegation_children(
                        root_frame_id=self.root_frame_id,
                        owner_instance_id=self._owner_instance_id,
                        runner_instance_id=self._runner_instance_id,
                        count=count,
                        depth=depth,
                        parent_child_id=parent_child_id,
                    )
                except (RuntimeError, KeyError) as error:
                    raise DelegationError(str(error)) from error
                self._sync_usage_locked(reservation.get("budget") or {})
                return [str(item) for item in reservation.get("child_ids") or ()]
            if self._spawned + count > self.limit:
                raise DelegationError(
                    f"session spawn cap reached ({self.limit}); "
                    f"already spawned {self._spawned}, requested {count}"
                )
            self._spawned += count
            self._active += count
            child_ids = []
            for _ in range(count):
                self._sequence += 1
                child_ids.append(f"child-{depth}-{self._sequence}")
            return child_ids

    def reserve_request(
        self,
        *,
        depth: int,
        parent_child_id: str | None,
        parent_action_group_id: str,
        native_call_id: str,
        request_sha256: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Reserve one child under a durable request identity."""

        group = str(parent_action_group_id or "").strip()
        call = str(native_call_id or "").strip()
        digest = str(request_sha256 or "").strip()
        if not group or not call or not digest:
            raise ValueError("delegation request identity is incomplete")
        with self._lock:
            if self._durable:
                try:
                    reservation = self._store.reserve_delegation_children(
                        root_frame_id=self.root_frame_id,
                        owner_instance_id=self._owner_instance_id,
                        runner_instance_id=self._runner_instance_id,
                        count=1,
                        depth=depth,
                        parent_child_id=parent_child_id,
                        parent_action_group_id=group,
                        native_call_id=call,
                        request_sha256=digest,
                        payload=payload,
                    )
                except DelegationRequestConflict as error:
                    raise DelegationConflictError(str(error)) from error
                except (RuntimeError, KeyError) as error:
                    raise DelegationError(str(error)) from error
                self._sync_usage_locked(reservation.get("budget") or {})
                return reservation
            key = (group, call)
            existing = self._request_index.get(key)
            if existing is not None:
                if existing["request_sha256"] != digest:
                    raise DelegationConflictError(
                        f"delegation request digest conflict for native_call_id {call!r}"
                    )
                return {**existing, "reused": True}
            if self._spawned + 1 > self.limit:
                raise DelegationError(
                    f"session spawn cap reached ({self.limit}); "
                    f"already spawned {self._spawned}, requested 1"
                )
            self._spawned += 1
            self._active += 1
            self._sequence += 1
            child_id = f"child-{depth}-{self._sequence}"
            record = {
                "child_ids": [child_id],
                "child_id": child_id,
                "request_id": f"dreq-mem-{self._sequence}",
                "attempt_id": f"datm-mem-{self._sequence}",
                "attempt_no": 1,
                "request_sha256": digest,
                "reused": False,
                "payload": dict(payload or {}),
                "budget": {
                    "root_frame_id": self.root_frame_id,
                    "limit": self.limit,
                    "spawned": self._spawned,
                    "active": self._active,
                    "remaining": max(0, self.limit - self._spawned),
                },
            }
            self._request_index[key] = record
            return record

    def continue_request(
        self,
        *,
        child_id: str,
        depth: int,
        parent_child_id: str | None,
    ) -> dict[str, Any]:
        """Spawn the next attempt. Restore never calls this."""

        if self._durable:
            try:
                reservation = self._store.continue_delegation_request(
                    root_frame_id=self.root_frame_id,
                    owner_instance_id=self._owner_instance_id,
                    runner_instance_id=self._runner_instance_id,
                    child_id=child_id,
                    depth=depth,
                    parent_child_id=parent_child_id,
                )
            except DelegationRequestConflict as error:
                raise DelegationConflictError(str(error)) from error
            except (RuntimeError, KeyError) as error:
                raise DelegationError(str(error)) from error
            with self._lock:
                self._sync_usage_locked(reservation.get("budget") or {})
            return reservation
        raise DelegationError("continue requires durable delegation storage")

    def release(self, count: int = 1) -> None:
        """Release active slots without refunding cumulative spawn usage."""

        if count < 0:
            raise ValueError("delegation release must not be negative")
        with self._lock:
            if self._durable:
                usage = self._store.release_delegation_budget(
                    root_frame_id=self.root_frame_id,
                    owner_instance_id=self._owner_instance_id,
                    runner_instance_id=self._runner_instance_id,
                    count=count,
                )
                self._sync_usage_locked(usage)
                return
            self._active = max(0, self._active - count)

    def usage(self) -> dict[str, Any]:
        with self._lock:
            if self._durable:
                try:
                    usage = self._store.delegation_budget(self.root_frame_id)
                except Exception:  # noqa: BLE001
                    usage = None
                if usage:
                    self._sync_usage_locked(usage)
            return {
                "root_frame_id": self.root_frame_id,
                "limit": self.limit,
                "spawned": self._spawned,
                "active": self._active,
                "remaining": max(0, self.limit - self._spawned),
            }

    def _set_spawned_for_compatibility(self, value: int) -> None:
        with self._lock:
            if self._durable:
                raise RuntimeError("cannot rewrite a durable delegation budget")
            self._spawned = max(0, int(value))
            self._active = min(self._active, self._spawned)

    def bind_persistence(
        self,
        *,
        store: Any,
        owner_instance_id: str,
        runner_instance_id: str,
        usage: Mapping[str, Any],
    ) -> None:
        with self._lock:
            self._store = store
            self._owner_instance_id = owner_instance_id
            self._runner_instance_id = runner_instance_id
            self._sync_usage_locked(usage)

    @property
    def _durable(self) -> bool:
        return bool(
            self.root_frame_id
            and self._store is not None
            and self._owner_instance_id
            and self._runner_instance_id
        )

    def _sync_usage_locked(self, usage: Mapping[str, Any]) -> None:
        if usage.get("root_frame_id"):
            self.root_frame_id = str(usage["root_frame_id"])
        self.limit = max(1, int(usage.get("limit") or self.limit))
        self._spawned = max(0, int(usage.get("spawned") or 0))
        self._active = max(0, int(usage.get("active") or 0))
        self._sequence = max(0, int(usage.get("sequence") or self._sequence))


class _SteeringMessage:
    __slots__ = (
        "message_id",
        "text",
        "status",
        "queued_at",
        "delivered_at",
        "boundary",
    )

    def __init__(self, message_id: str, text: str, queued_at: float) -> None:
        self.message_id = message_id
        self.text = text
        self.status = "queued"
        self.queued_at = queued_at
        self.delivered_at: float | None = None
        self.boundary: int | None = None

    def deliver(self, boundary: int, delivered_at: float) -> None:
        self.status = "delivered"
        self.boundary = boundary
        self.delivered_at = delivered_at

    def discard(self) -> None:
        if self.status == "queued":
            self.status = "discarded"

    @classmethod
    def restore(cls, value: Mapping[str, Any]) -> _SteeringMessage:
        message = cls(
            str(value.get("message_id") or "restored-message"),
            str(value.get("text_preview") or ""),
            float(value.get("queued_at") or 0.0),
        )
        state = str(value.get("status") or "discarded")
        message.status = (
            state if state in {"queued", "delivered", "discarded"} else "discarded"
        )
        message.delivered_at = (
            float(value["delivered_at"])
            if value.get("delivered_at") is not None
            else None
        )
        message.boundary = (
            int(value["boundary"]) if value.get("boundary") is not None else None
        )
        return message

    def snapshot(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "status": self.status,
            "queued_at": self.queued_at,
            "delivered_at": self.delivered_at,
            "boundary": self.boundary,
        }

    def persistence_snapshot(self) -> dict[str, Any]:
        return {**self.snapshot(), "text_preview": self.text}


class _RetryChain:
    """Cancellation shared by every immutable attempt of one logical child.

    Mutations happen while ``_DelegationTree.lock`` is held. The Event makes
    cancellation visible to the child runtime without taking that tree lock.
    """

    def __init__(self, chain_id: str) -> None:
        self.chain_id = chain_id
        self.cancel_event = threading.Event()
        self.reason = "child stopped"

    def cancel(self, reason: str) -> None:
        if not self.cancel_event.is_set():
            self.reason = reason
            self.cancel_event.set()

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()


class _Child:
    """Thread-safe state for one direct or nested sub-agent."""

    def __init__(
        self,
        child_id: str,
        name: str | None,
        spec: dict[str, Any],
        *,
        depth: int,
        parent_child_id: str | None,
        parent_frame_id: str | None,
        store: Any | None,
        budget: DelegationBudget,
        clock: Callable[[], float],
        retry_chain: _RetryChain | None = None,
        title: str | None = None,
    ) -> None:
        self.child_id = child_id
        self.name = name
        self.spec = spec
        # G-67/G-68: what a person calls this child, and the specialist it was
        # delegated to (a secondary badge). Never the role as the title.
        self.title = title if title is not None else title_of(spec)
        self.role = role_of(spec)
        self.depth = depth
        self.parent_child_id = parent_child_id
        self.parent_frame_id = parent_frame_id
        self.store = store
        self.budget = budget
        self._retry_chain = retry_chain or _RetryChain(child_id)
        self.status = "pending"
        self.result: dict[str, Any] | None = None
        self.future: Future | None = None
        self.stop_event = threading.Event()
        self._stop_reason = "child stopped"
        self.error: str | None = None
        self.frame_id: str | None = None
        self.agent: Any | None = None
        self.created_at = clock()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self._through_at: float | None = None  # when it let go of its runtime
        self.turn_boundary = 0
        self.max_turns: int | None = None
        self.last_progress_at: float | None = None
        self._clock = clock
        self._budget_released = False
        self._lock = threading.RLock()
        self._inbox: deque[_SteeringMessage] = deque()
        self._messages: list[_SteeringMessage] = []
        self.request_id: str | None = None
        self.attempt_id: str | None = None
        self.artifact_refs: list[dict[str, Any]] = []
        self.completion = threading.Event()

    def begin(self, max_turns: int) -> bool:
        with self._lock:
            if self.stop_event.is_set():
                self._mark_stopped_locked(self.stop_event_reason())
                return False
            self.status = "running"
            self.started_at = self._clock()
            self.max_turns = max_turns
            return True

    def attach_agent(self, agent: Any) -> bool:
        """Attach the exact runtime; return whether it was already stopped."""

        with self._lock:
            self.agent = agent
            return self.stop_event.is_set()

    def detach_agent(self, agent: Any) -> None:
        with self._lock:
            if self.agent is agent:
                self.agent = None
                self._through_at = self._clock()

    def ran_since(self, moment: float) -> bool:
        """A stopped child has a finish time before its runtime is through."""

        with self._lock:
            if self.status == "running" or self.agent is not None:
                return True
            ends = (self.finished_at, self._through_at)
            return any(end is not None and end >= moment for end in ends)

    def set_frame(self, frame_id: str) -> None:
        with self._lock:
            self.frame_id = frame_id

    def set_future(self, future: Future) -> None:
        with self._lock:
            self.future = future
            should_cancel = self.stop_event.is_set()
        if should_cancel:
            future.cancel()

    def request_stop(self, reason: str) -> tuple[bool, Any | None, Future | None]:
        """Atomically stop state and return runtime handles to signal outside."""

        with self._lock:
            if self.status in _TERMINAL:
                return False, None, self.future
            first = not self.stop_event.is_set()
            if first:
                self._stop_reason = reason
                self.stop_event.set()
            self._mark_stopped_locked(reason)
            return first, self.agent, self.future

    def stop_event_reason(self) -> str:
        with self._lock:
            return self._stop_reason

    def finish_done(self, result: dict[str, Any]) -> bool:
        with self._lock:
            if self.stop_event.is_set():
                self._mark_stopped_locked(self.stop_event_reason())
                return False
            self.status = "done"
            self.result = result
            self.error = None
            self.finished_at = self._clock()
            self._discard_queued_locked()
            self._release_budget_locked()
            self.completion.set()
            return True

    def finish_failed(self, error: str, result: dict[str, Any]) -> bool:
        with self._lock:
            if self.stop_event.is_set():
                self._mark_stopped_locked(self.stop_event_reason())
                return False
            self.status = "failed"
            self.error = error
            self.result = result
            self.finished_at = self._clock()
            self._discard_queued_locked()
            self._release_budget_locked()
            self.completion.set()
            return True

    def stopped_result(self) -> dict[str, Any]:
        with self._lock:
            self._mark_stopped_locked(self.stop_event_reason())
            return dict(self.result or {})

    def enqueue(self, message: _SteeringMessage) -> tuple[bool, int]:
        with self._lock:
            if self.status in _TERMINAL or self.stop_event.is_set():
                return False, len(self._inbox)
            self._inbox.append(message)
            self._messages.append(message)
            return True, len(self._inbox)

    def consume_steering(self, boundary: int) -> list[_SteeringMessage]:
        with self._lock:
            messages = list(self._inbox)
            self._inbox.clear()
            now = self._clock()
            for message in messages:
                message.deliver(boundary, now)
            return messages

    def mark_boundary(self, boundary: int) -> None:
        with self._lock:
            self.turn_boundary = max(self.turn_boundary, boundary)
            self.last_progress_at = self._clock()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            queued = sum(message.status == "queued" for message in self._messages)
            delivered = sum(message.status == "delivered" for message in self._messages)
            discarded = sum(message.status == "discarded" for message in self._messages)
            output = (self.result or {}).get("output")
            if self.status == "stopped":
                output = None
            snap = {
                "child_id": self.child_id,
                "name": self.name,
                "title": self.title,
                "role": self.role,
                "status": self.status,
                "task_status": (self.result or {}).get("task_status"),
                "output": output,
                "error": self.error,
                "depth": self.depth,
                "parent_child_id": self.parent_child_id,
                "parent_frame_id": self.parent_frame_id,
                "frame_id": self.frame_id,
                "request_id": self.request_id,
                "attempt_id": self.attempt_id,
                "artifact_refs": list(self.artifact_refs),
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "progress": {
                    "turn_boundary": self.turn_boundary,
                    "max_turns": self.max_turns,
                    "last_progress_at": self.last_progress_at,
                },
                "steering": {
                    "queued": queued,
                    "delivered": delivered,
                    "discarded": discarded,
                    "messages": [message.snapshot() for message in self._messages],
                },
                "overrides": _public_overrides(self.spec),
            }
            evidence = (self.result or {}).get("artifact_evidence")
            if evidence is not None:
                snap["artifact_evidence"] = evidence
            return snap

    def persistence_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "child_id": self.child_id,
                "name": self.name,
                "title": self.title,
                "role": self.role,
                "status": self.status,
                "depth": self.depth,
                "parent_child_id": self.parent_child_id,
                "parent_frame_id": self.parent_frame_id,
                "frame_id": self.frame_id,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "turn_boundary": self.turn_boundary,
                "max_turns": self.max_turns,
                "last_progress_at": self.last_progress_at,
                "overrides": _public_overrides(self.spec),
                "result": self.result,
                "error": self.error,
                "request_id": self.request_id,
                "attempt_id": self.attempt_id,
                "artifact_refs": list(self.artifact_refs),
                # Every terminal persists its stop_reason: the stopped reason
                # text for stopped children (unchanged), the engine's
                # stop_reason (submitted/max_turns/error) for the rest.
                "stop_reason": (
                    self._stop_reason
                    if self.status == "stopped"
                    else (self.result or {}).get("stop_reason")
                ),
                "task_status": (self.result or {}).get("task_status"),
            }

    @classmethod
    def from_persisted(
        cls,
        value: Mapping[str, Any],
        *,
        store: Any | None,
        budget: DelegationBudget,
        clock: Callable[[], float],
    ) -> _Child:
        overrides = value.get("overrides")
        spec = dict(overrides) if isinstance(overrides, Mapping) else {}
        if value.get("name"):
            spec["name"] = value["name"]
        stored_result = value.get("result")
        stored_title = value.get("title") or (
            stored_result.get("title") if isinstance(stored_result, Mapping) else None
        )
        child = cls(
            str(value["child_id"]),
            value.get("name"),
            spec,
            depth=max(0, int(value.get("depth") or 0)),
            parent_child_id=value.get("parent_child_id"),
            parent_frame_id=value.get("parent_frame_id"),
            store=store,
            budget=budget,
            clock=clock,
            title=str(stored_title) if stored_title else None,
        )
        if isinstance(stored_result, Mapping) and stored_result.get("role"):
            child.role = str(stored_result["role"])
        state = str(value.get("status") or "stopped")
        child.status = state if state in _TERMINAL else "stopped"
        child.frame_id = value.get("frame_id")
        child.result = (
            dict(value["result"]) if isinstance(value.get("result"), Mapping) else None
        )
        child.error = value.get("error")
        child.created_at = float(value.get("created_at") or 0.0)
        child.started_at = (
            float(value["started_at"]) if value.get("started_at") is not None else None
        )
        child.finished_at = (
            float(value["finished_at"])
            if value.get("finished_at") is not None
            else None
        )
        progress = value.get("progress")
        if isinstance(progress, Mapping):
            child.turn_boundary = max(0, int(progress.get("turn_boundary") or 0))
            child.max_turns = (
                int(progress["max_turns"])
                if progress.get("max_turns") is not None
                else None
            )
            child.last_progress_at = (
                float(progress["last_progress_at"])
                if progress.get("last_progress_at") is not None
                else None
            )
        steering = value.get("steering")
        rows = steering.get("messages") if isinstance(steering, Mapping) else ()
        for row in rows or ():
            if not isinstance(row, Mapping):
                continue
            message = _SteeringMessage.restore(row)
            child._messages.append(message)
            if message.status == "queued":
                child._inbox.append(message)
        child._stop_reason = str(value.get("stop_reason") or "restored terminal child")
        if child.status == "stopped":
            child.stop_event.set()
        child._budget_released = True
        child.request_id = value.get("request_id")
        child.attempt_id = value.get("attempt_id")
        refs = value.get("artifact_refs")
        child.artifact_refs = (
            [dict(item) for item in refs] if isinstance(refs, list) else []
        )
        if child.status in _TERMINAL:
            child.completion.set()
        return child

    def _mark_stopped_locked(self, reason: str) -> None:
        was_terminal = self.status in _TERMINAL
        self.status = "stopped"
        self.error = None
        self.finished_at = self.finished_at or self._clock()
        # Deliberately no task_status: a stopped child's task was neither
        # completed nor judged — the daemon-restart repair path leaves the
        # column NULL for the same reason.
        self.result = {
            "child_id": self.child_id,
            "name": self.name,
            "title": self.title,
            "role": self.role,
            "stop_reason": "stopped",
            "output": None,
            "completion_bullets": [],
            "error": None,
            "reason": reason,
            "frame_id": self.frame_id,
            "turns": self.turn_boundary or None,
            "max_turns": self.max_turns,
            "environment": None,
            "limitations": [],
            "artifacts": [],
        }
        self._discard_queued_locked()
        if not was_terminal:
            self._release_budget_locked()
        self.completion.set()

    def _discard_queued_locked(self) -> None:
        self._inbox.clear()
        for message in self._messages:
            message.discard()

    def _release_budget_locked(self) -> None:
        if self._budget_released:
            return
        self._budget_released = True
        self.budget.release()


#: Child step kinds that are worth relaying into the parent Timeline: skill
#: loads, environment switches/installs, artifact saves, nested delegation.
#: Everything else (searches, fetches, reads…) is dropped unless it ends in an
#: error — never per-chunk output.
_CHILD_STEP_KINDS = frozenset({"skill", "env", "artifact", "delegate"})

#: Per-child relay budget. A 48-way fan-out must not evict the turn's own
#: prose and cards from the bounded WS replay buffer, so after this many
#: forwarded steps the rest collapse into one "N more steps elided" marker.
_CHILD_STEP_CAP = 200

#: Bound on begin-events stashed for possible error escalation.
_CHILD_STEP_STASH_CAP = 32


class _ChildStepForwarder:
    """Bounded relay of one child's meaningful semantic steps.

    Installed as the child dispatcher's ``on_step`` by ``_run_one`` whenever
    the tree carries a session step sink (Web only — the CLI has no sink and
    is unchanged). Each begin event is decorated with the child identity under
    ``input["delegation"]`` so the UI and the durable root-keyed
    ``frame_steps`` rows can attribute it; end events ride the same step_id.
    Steps of non-meaningful kinds are stashed and relayed only when they end
    in an error, so failures stay visible without per-chunk noise.
    """

    def __init__(
        self,
        sink: Callable[[dict[str, Any]], None],
        *,
        child_id: str,
        frame_id: str | None,
        name: str | None,
        depth: int,
        title: str | None = None,
        role: str | None = None,
    ) -> None:
        self._sink = sink
        self._decoration = {
            "delegation_child_id": child_id,
            "child_frame_id": frame_id,
            "child_name": name,
            "depth": depth,
        }
        # G-68: the sub-card a relayed step lands in is titled by these.
        if title:
            self._decoration["child_title"] = title
        if role:
            self._decoration["child_role"] = role
        # SCI-22: the delegation card this child's steps belong under -- the
        # `delegate` step that started it (its context is carried here).
        parent_step = delegate_step()
        if parent_step:
            self._decoration["parent_step_id"] = parent_step
        self._lock = threading.Lock()
        self._forwarded_ids: set[str] = set()
        self._pending_begin: dict[str, dict[str, Any]] = {}
        self._forwarded = 0
        self._elided = 0

    def __call__(self, event: dict[str, Any]) -> None:
        try:
            self._relay(event)
        except Exception:  # noqa: BLE001 - observability must not break a child
            pass

    def _decorated(self, event: dict[str, Any]) -> dict[str, Any]:
        payload = dict(event)
        base = payload.get("input")
        merged = dict(base) if isinstance(base, dict) else {}
        merged["delegation"] = dict(self._decoration)
        payload["input"] = merged
        return payload

    def _emit_begin_locked(self, event: dict[str, Any]) -> bool:
        if self._forwarded >= _CHILD_STEP_CAP:
            self._elided += 1
            return False
        self._forwarded += 1
        self._sink(self._decorated(event))
        return True

    def _relay(self, event: dict[str, Any]) -> None:
        step_id = str(event.get("step_id") or "")
        phase = event.get("phase")
        if not step_id:
            return
        with self._lock:
            if phase == "begin":
                if event.get("kind") in _CHILD_STEP_KINDS:
                    if self._emit_begin_locked(event):
                        self._forwarded_ids.add(step_id)
                elif len(self._pending_begin) < _CHILD_STEP_STASH_CAP:
                    self._pending_begin[step_id] = dict(event)
                return
            if step_id in self._forwarded_ids:
                self._forwarded_ids.discard(step_id)
                self._sink(dict(event))
                return
            stashed = self._pending_begin.pop(step_id, None)
            if stashed is not None and event.get("status") == "error":
                # Errors are meaningful whatever their kind: relay the stashed
                # begin so the end has a card to land on.
                if self._emit_begin_locked(stashed):
                    self._sink(dict(event))

    def flush(self) -> None:
        """Emit the single elision marker once the child run is over."""
        with self._lock:
            elided = self._elided
            self._elided = 0
            name = (
                self._decoration.get("child_title")
                or self._decoration.get("child_name")
                or self._decoration.get("delegation_child_id")
            )
        if not elided:
            return
        step_id = f"s-elide-{uuid.uuid4().hex[:12]}"
        try:
            self._sink(
                self._decorated(
                    {
                        "phase": "begin",
                        "step_id": step_id,
                        "kind": "delegate",
                        "title": f"{name}: further steps elided",
                        "input": {},
                    }
                )
            )
            self._sink(
                {
                    "phase": "end",
                    "step_id": step_id,
                    "status": "done",
                    "output": {"elided": elided},
                    "summary": f"{elided} more steps elided",
                }
            )
        except Exception:  # noqa: BLE001 - the marker is best effort
            pass


class _DelegationTree:
    """Shared identities, budget, lineage, and event projection for one tree."""

    def __init__(
        self,
        *,
        budget: DelegationBudget | None = None,
        event_sink: Callable[[dict[str, Any]], None] | None = None,
        child_step_sink: Callable[[dict[str, Any]], None] | None = None,
        persistence_sink: Callable[[_Child], None] | None = None,
        trusted_capture_admission: Callable[[], str | None] | None = None,
        trusted_capture_lease: Callable[[], Any] | None = None,
        destination_credential: CredentialResolver | None = None,
        clock: Callable[[], float] = time.time,
        default_model: Callable[[], Any] | None = None,
    ) -> None:
        self.lock = threading.RLock()
        # Stage 1 Web Artifact capture brackets a delegated Cell with a shared
        # workspace snapshot. The gate is separate from ``lock`` so steering,
        # cancellation and status reads remain live while one synchronous
        # lineage owns capture. RLock is intentional: a child may synchronously
        # delegate a grandchild on the same Host-RPC thread.
        self.trusted_capture_gate = threading.RLock()
        self.budget = budget or DelegationBudget()
        self.message_sequence = 0
        self.children: dict[str, _Child] = {}
        self.event_sink = event_sink
        # The session step sink child dispatchers forward their meaningful
        # steps into (root-keyed on the Web). Lives on the tree so nested
        # runners — which adopt the tree through the contextvar — inherit it
        # without per-level threading.
        self.child_step_sink = child_step_sink
        self.persistence_sink = persistence_sink
        self.trusted_capture_admission = trusted_capture_admission
        self.trusted_capture_lease = trusted_capture_lease
        # Answers what a child moved off its parent's model destination may be
        # dispatched under (see `openai4s.agent.child_model`). On the tree, so
        # a grandchild's nested runner -- which an Agent builds without it --
        # is judged by the same owner. None: the process environment answers.
        self.destination_credential = destination_credential
        # G-51: the session's sub-agent model, for a spec that names none.
        # Read at each delegation, so a change applies to the next child.
        self.default_model = default_model
        self.clock = clock
        # H-76: which child frame wrote each workspace file, for the parent's
        # Artifact sweep (see `openai4s.agent.delegation_files`).
        self.written_files = ChildWriteRegistry()

    def allocate(
        self, *, parent_child_id: str | None, depth: int, count: int
    ) -> list[str]:
        with self.lock:
            if parent_child_id is not None:
                parent = self.children.get(parent_child_id)
                if (
                    parent is None
                    or parent.stop_event.is_set()
                    or parent.snapshot()["status"] != "running"
                ):
                    raise DelegationError(
                        "cannot delegate from a stopped or finished child"
                    )
            return self.budget.reserve(
                count,
                depth=depth,
                parent_child_id=parent_child_id,
            )

    def register(self, child: _Child) -> None:
        with self.lock:
            self.children[child.child_id] = child
        self.emit("registered", child)

    def create_retry(
        self,
        previous: _Child,
        *,
        spec: dict[str, Any],
        depth: int,
        parent_child_id: str | None,
        parent_frame_id: str | None,
        store: Any | None,
        direct_children: dict[str, _Child],
    ) -> _Child | None:
        """Atomically refuse cancellation or reserve and register one retry."""

        with self.lock:
            chain = previous._retry_chain
            if chain.cancelled():
                return None
            child_ids = self.allocate(
                parent_child_id=parent_child_id,
                depth=depth,
                count=1,
            )
            child = _Child(
                child_ids[0],
                spec.get("name"),
                spec,
                depth=depth + 1,
                parent_child_id=parent_child_id,
                parent_frame_id=parent_frame_id,
                store=store,
                budget=self.budget,
                clock=self.clock,
                retry_chain=chain,
                title=previous.title,
            )
            self.children[child.child_id] = child
            direct_children[child.child_id] = child
            # Publish registration before cancellation can observe the child;
            # otherwise a stopped event could race ahead of "registered".
            self.emit("registered", child)
            return child

    def cancel_retry_subtrees(
        self, child_ids: Sequence[str], reason: str
    ) -> list[tuple[_Child, bool, Any | None, Future | None]]:
        """Cancel attempts, their retry siblings, and all nested descendants.

        Chain cancellation and child stop publication share the same tree lock
        as ``create_retry``. Therefore a retry is either registered and stopped
        here, or observes the cancelled chain before consuming another budget
        slot; it cannot appear in the gap after a cancellation snapshot.
        """

        with self.lock:
            affected: set[str] = set()
            frontier = list(child_ids)
            while frontier:
                current = frontier.pop(0)
                if current in affected:
                    continue
                child = self.children.get(current)
                if child is None:
                    continue
                chain = child._retry_chain
                chain.cancel(reason)
                related = [
                    candidate.child_id
                    for candidate in self.children.values()
                    if candidate._retry_chain is chain
                    or candidate.parent_child_id == current
                ]
                affected.add(current)
                frontier.extend(item for item in related if item not in affected)

            stopped = []
            for child in self.children.values():
                if child.child_id not in affected:
                    continue
                first, agent, future = child.request_stop(reason)
                stopped.append((child, first, agent, future))
            return stopped

    def restore(self, children: Sequence[_Child]) -> None:
        with self.lock:
            for child in children:
                self.children[child.child_id] = child
                for message in child._messages:
                    try:
                        sequence = int(message.message_id.rsplit("-", 1)[-1])
                    except (TypeError, ValueError):
                        continue
                    self.message_sequence = max(self.message_sequence, sequence)

    def next_message_id(self) -> str:
        with self.lock:
            self.message_sequence += 1
            return f"steer-{self.message_sequence}"

    def descendants(self, child_id: str, *, include_self: bool = True) -> list[_Child]:
        with self.lock:
            found: list[_Child] = []
            frontier = [child_id]
            while frontier:
                current = frontier.pop(0)
                child = self.children.get(current)
                if child is not None and (include_self or current != child_id):
                    found.append(child)
                frontier.extend(
                    candidate.child_id
                    for candidate in self.children.values()
                    if candidate.parent_child_id == current
                )
            return found

    def subtree(self, parent_child_id: str | None) -> list[_Child]:
        with self.lock:
            if parent_child_id is None:
                return list(self.children.values())
        return self.descendants(parent_child_id, include_self=False)

    def emit(self, event: str, child: _Child, **extra: Any) -> None:
        persist = self.persistence_sink
        if persist is not None:
            try:
                persist(child)
            except Exception:  # noqa: BLE001
                pass
        sink = self.event_sink
        if sink is None:
            return
        payload = {
            "type": "delegation_child_event",
            "event": event,
            "at": self.clock(),
            "child": child.snapshot(),
            **extra,
        }
        try:
            sink(payload)
        except Exception:  # noqa: BLE001 - observability cannot strand a child
            pass


_ACTIVE_DELEGATION: contextvars.ContextVar[tuple[_DelegationTree, str] | None] = (
    contextvars.ContextVar("openai4s_active_delegation", default=None)
)


class _ChildCancellation:
    def __init__(self, child: _Child) -> None:
        self._child = child

    def cancelled(self) -> bool:
        return self._child.stop_event.is_set() or self._child._retry_chain.cancelled()


def _child_context_budget(cfg: Config):
    """A budget provider for one child's model, or None if it cannot be known.

    Returning None restores the previous behaviour deliberately: an unknown
    model falls back to the configured default rather than to a guess, and a
    capability lookup that raises must not take the child down with it.
    """

    def _budget(_state: Any) -> int | None:
        try:
            from openai4s.llm import get_model_capabilities

            capabilities = get_model_capabilities(
                str(getattr(cfg.llm, "provider", "") or ""),
                str(getattr(cfg.llm, "model", "") or ""),
                base_url=str(getattr(cfg.llm, "base_url", "") or ""),
            )
            return (
                capabilities.usable_context_tokens
                or capabilities.context_window_tokens
                or None
            )
        except Exception:  # noqa: BLE001 - an unknown model is not a failure
            return None

    return _budget


class _SteeringContextPolicy:
    """Inject newly delivered parent messages before each child model turn."""

    def __init__(self, cfg: Config, child: _Child, tree: _DelegationTree) -> None:
        # The child's OWN model decides when the child compacts. This was a
        # bare `CompactionPolicy(cfg)`, which falls back to
        # `cfg.context_window_tokens` -- the daemon default, 262,144 -- while
        # the Web session path has always derived the budget from the model's
        # declared capability. A child may run a different model than its
        # parent (`overrides["model"]`), which is exactly when the two numbers
        # diverge: a child on a model whose usable window is 136,000 tokens
        # would compact against 262,144 and sail past its real limit, learning
        # about it as a provider rejection rather than as a compaction.
        self._base = CompactionPolicy(
            cfg, context_budget_provider=_child_context_budget(cfg)
        )
        self._child = child
        self._tree = tree

    def bind_runtime(self, **providers: Any) -> None:
        """Fill in providers only the child's ``Agent.run`` can build.

        The tool catalogue and the kernel cwd exist only inside the run, so
        the loop hands them in after construction; a provider the base policy
        already carries (the child's own context budget) is kept.  Without
        this a child priced its trigger without tool schemas and never got
        the kernel-readable copy of an oversized output.
        """
        for name, value in providers.items():
            if getattr(self._base, name, None) is None:
                setattr(self._base, name, value)

    def prepare(self, state: Any) -> Sequence[Mapping[str, Any]]:
        boundary = int(getattr(state, "turn", 0)) + 1
        self._child.mark_boundary(boundary)
        self._tree.emit("progress", self._child)
        messages = self._child.consume_steering(boundary)
        if messages:
            state.messages.append(
                {
                    "role": "user",
                    "content": (
                        "[Steering from the parent at this turn boundary]\n"
                        + "\n".join(f"- {message.text}" for message in messages)
                    ),
                }
            )
            self._tree.emit(
                "steering_delivered",
                self._child,
                message_ids=[message.message_id for message in messages],
                boundary=boundary,
            )
        return self._base.prepare(state)


class DelegationRunner:
    """Direct-child facade backed by one session-wide delegation tree."""

    def __init__(
        self,
        cfg: Config,
        child_max_turns: int | None = None,
        depth: int = 0,
        parent_frame_id: str | None = None,
        store: Any | None = None,
        *,
        event_sink: Callable[[dict[str, Any]], None] | None = None,
        child_step_sink: Callable[[dict[str, Any]], None] | None = None,
        budget: DelegationBudget | None = None,
        delegation_tree: _DelegationTree | None = None,
        parent_child_id: str | None = None,
        owner_instance_id: str | None = None,
        runner_instance_id: str | None = None,
        workspace: str | Path | None = None,
        read_isolation: KernelReadIsolation | None = None,
        cell_hooks_factory: Callable[[str], object] | None = None,
        trusted_capture_admission: Callable[[], str | None] | None = None,
        trusted_capture_lease: Callable[[], Any] | None = None,
        env: KernelEnvSpec | None = None,
        private_scratch: bool | None = None,
        cancelled: Callable[[], bool] | None = None,
        destination_credential: CredentialResolver | None = None,
        rl_context: Mapping[str, Any] | None = None,
        default_model: Callable[[], Any] | None = None,
    ) -> None:
        if depth < 0 or depth > MAX_DEPTH:
            raise ValueError(f"delegation depth must be between 0 and {MAX_DEPTH}")
        active = _ACTIVE_DELEGATION.get()
        if delegation_tree is None and active is not None:
            delegation_tree = active[0]
        if parent_child_id is None and active is not None:
            parent_child_id = active[1]
        self.cfg = cfg
        self.child_max_turns = child_max_turns
        self.depth = depth
        self.parent_frame_id = parent_frame_id
        self.parent_child_id = parent_child_id
        self.store = store
        self.cancelled = cancelled
        # Children run here instead of in os.getcwd(). The Web gateway passes
        # the parent session's workspace so a delegated child's kernels and
        # relative file writes land where the parent's artifact capture looks,
        # never in the daemon's launch directory. None preserves the CLI
        # contract: each child resolves its own process cwd at run() start.
        self.workspace = workspace
        # Carried unchanged through every nesting level. This is a process
        # boundary selected by the Web owner, not a child-model option.
        self.read_isolation = read_isolation
        # Interpreter/environment inheritance: the parent session's selection,
        # threaded into each child Agent (which threads it into ITS nested
        # runner), so every descendant kernel runs the same environment. None
        # preserves the CLI contract (sys.executable, no env). Re-stamped per
        # Web turn alongside workspace/read_isolation.
        self.env = env
        # Feature-flagged child-private scratch. Default follows the strict
        # env flag (off). Tests pass an explicit bool so they do not mutate
        # process environment.
        self.private_scratch = (
            bool(private_scratch)
            if private_scratch is not None
            else private_scratch_enabled()
        )
        # Web embedding supplies the Artifact boundary.  The delegation core
        # only forwards this duck-typed hook and remains independent of server
        # storage or UI projections.
        self.cell_hooks_factory = cell_hooks_factory
        self.owner_instance_id = owner_instance_id or DELEGATION_PROCESS_INSTANCE_ID
        self.runner_instance_id = runner_instance_id or f"runner-{uuid.uuid4()}"
        # The current decision is supplied by HostDispatcher at the delegation
        # boundary; this initial value covers embedded callers that construct a
        # runner directly.
        self.rl_context = dict(rl_context or {})
        if (
            delegation_tree is not None
            and budget is not None
            and delegation_tree.budget is not budget
        ):
            raise ValueError("budget conflicts with delegation_tree budget")
        restored: dict[str, Any] | None = None
        if (
            delegation_tree is None
            and parent_frame_id
            and store is not None
            and callable(getattr(store, "restore_delegation_tree", None))
        ):
            restored = store.restore_delegation_tree(
                root_frame_id=parent_frame_id,
                owner_instance_id=self.owner_instance_id,
                runner_instance_id=self.runner_instance_id,
                budget_limit=(budget.limit if budget is not None else SESSION_CAP),
            )
            usage = restored.get("budget") or {}
            if budget is None:
                budget = DelegationBudget(
                    parent_frame_id,
                    limit=int(usage.get("limit") or SESSION_CAP),
                    initial_usage=usage,
                    store=store,
                    owner_instance_id=self.owner_instance_id,
                    runner_instance_id=self.runner_instance_id,
                )
            else:
                budget.bind_persistence(
                    store=store,
                    owner_instance_id=self.owner_instance_id,
                    runner_instance_id=self.runner_instance_id,
                    usage=usage,
                )

        persistence_sink = None
        if restored is not None:

            def persist(child: _Child) -> None:
                store.persist_delegation_child(
                    root_frame_id=parent_frame_id,
                    owner_instance_id=self.owner_instance_id,
                    runner_instance_id=self.runner_instance_id,
                    child=child.persistence_snapshot(),
                    messages=[
                        message.persistence_snapshot() for message in child._messages
                    ],
                )

            persistence_sink = persist

        self._tree = delegation_tree or _DelegationTree(
            budget=(budget or DelegationBudget(parent_frame_id)),
            event_sink=event_sink,
            child_step_sink=child_step_sink,
            persistence_sink=persistence_sink,
            trusted_capture_admission=trusted_capture_admission,
            trusted_capture_lease=trusted_capture_lease,
            destination_credential=destination_credential,
        )
        if destination_credential is not None:
            self._tree.destination_credential = destination_credential
        if default_model is not None:
            self._tree.default_model = default_model
        if trusted_capture_admission is not None:
            self._tree.trusted_capture_admission = trusted_capture_admission
        if trusted_capture_lease is not None:
            self._tree.trusted_capture_lease = trusted_capture_lease
        self.budget = self._tree.budget
        if event_sink is not None and self._tree.event_sink is None:
            self._tree.event_sink = event_sink
        if child_step_sink is not None and self._tree.child_step_sink is None:
            self._tree.child_step_sink = child_step_sink
        self._lock = self._tree.lock
        self._children: dict[str, _Child] = {}
        if restored is not None:
            restored_children = [
                _Child.from_persisted(
                    item,
                    store=store,
                    budget=self.budget,
                    clock=self._tree.clock,
                )
                for item in restored.get("children") or ()
            ]
            self._tree.restore(restored_children)
            self._children = {
                child.child_id: child
                for child in restored_children
                if child.parent_child_id == self.parent_child_id
            }
        self._pool = ThreadPoolExecutor(max_workers=FANOUT_CAP)

    @property
    def _spawned(self) -> int:
        """Compatibility view of the former runner-local counter."""

        return int(self.budget.usage()["spawned"])

    @_spawned.setter
    def _spawned(self, value: int) -> None:
        self.budget._set_spawned_for_compatibility(value)

    def _reserve(self, n: int) -> list[str]:
        return self._tree.allocate(
            parent_child_id=self.parent_child_id,
            depth=self.depth,
            count=n,
        )

    def _child_from_reservation(
        self, reservation: Mapping[str, Any], spec: dict[str, Any]
    ) -> tuple[_Child, bool]:
        child_id = str((reservation.get("child_ids") or [""])[0])
        reused = bool(reservation.get("reused"))
        existing = self._tree.children.get(child_id) or self._children.get(child_id)
        if reused:
            child = existing or self._restore_one_child(child_id)
            if child is None:
                raise DelegationError(
                    f"reused delegation child {child_id!r} is not available"
                )
            if reservation.get("request_id"):
                child.request_id = str(reservation["request_id"])
            if reservation.get("attempt_id"):
                child.attempt_id = str(reservation["attempt_id"])
            return child, True
        child = _Child(
            child_id,
            spec.get("name"),
            spec,
            depth=self.depth + 1,
            parent_child_id=self.parent_child_id,
            parent_frame_id=self.parent_frame_id,
            store=self.store,
            budget=self.budget,
            clock=self._tree.clock,
        )
        child.request_id = (
            str(reservation["request_id"]) if reservation.get("request_id") else None
        )
        child.attempt_id = (
            str(reservation["attempt_id"]) if reservation.get("attempt_id") else None
        )
        self._children[child.child_id] = child
        self._tree.register(child)
        return child, False

    def _restore_one_child(self, child_id: str) -> _Child | None:
        if self.store is None or not self.parent_frame_id:
            return None
        # The browser tree omits result bodies. Restore needs the stored
        # result, which the full-text read returns. A store that only
        # exposes the browser tree still resolves the child identity.
        reader = getattr(self.store, "delegation_child_record", None)
        item: Mapping[str, Any] | None
        if callable(reader):
            loaded = reader(self.parent_frame_id, child_id)
            item = loaded if isinstance(loaded, Mapping) else None
        else:
            tree = self.store.delegation_tree(self.parent_frame_id)
            item = next(
                (
                    candidate
                    for candidate in tree.get("children") or ()
                    if isinstance(candidate, Mapping)
                    and str(candidate.get("child_id") or "") == child_id
                ),
                None,
            )
        if item is None:
            return None
        child = _Child.from_persisted(
            item,
            store=self.store,
            budget=self.budget,
            clock=self._tree.clock,
        )
        self._tree.children[child.child_id] = child
        if child.parent_child_id == self.parent_child_id:
            self._children[child.child_id] = child
        return child

    def _reuse_child(self, child: _Child, *, wait: bool, is_list: bool) -> Any:
        """Return an existing child without spawning and without charging budget."""

        if child.status in _TERMINAL:
            result = self._enrich_result(child.result or child.snapshot(), child)
            return [result] if is_list else result
        if wait:
            child.completion.wait()
            result = self._enrich_result(child.result or child.snapshot(), child)
            return [result] if is_list else result
        handle = self._enrich_result(child.snapshot(), child)
        return [handle] if is_list else handle

    @staticmethod
    def _enrich_result(
        result: Mapping[str, Any] | None, child: _Child
    ) -> dict[str, Any]:
        payload = dict(result or {})
        payload.setdefault("child_id", child.child_id)
        payload["request_id"] = child.request_id
        payload["attempt_id"] = child.attempt_id
        payload["artifact_refs"] = list(
            payload.get("artifact_refs") or child.artifact_refs or []
        )
        return payload

    def _run_one(self, child: _Child) -> dict[str, Any]:
        spec = child.spec
        execution_policy = child_execution_policy(spec)
        max_turns = _child_turn_budget(spec, self.child_max_turns, self.cfg.max_turns)
        if not child.begin(max_turns):
            self._persist_status(child, "stopped")
            self._tree.emit("stopped", child)
            return child.stopped_result()
        self._tree.emit("running", child)
        try:
            child_cfg = _child_config(self.cfg, spec, self._tree.destination_credential)
        except DelegationError as error:
            # Admission already refused this for a new request; a restored or
            # retried child can still meet it when the destination's
            # credential went away in between. Failed before any provider
            # request, never dispatched under the parent's key instead.
            detail = str(error)
            failed = {
                "child_id": child.child_id,
                "name": child.name,
                "title": child.title,
                "role": child.role,
                "stop_reason": "error",
                "task_status": "failed",
                "output": None,
                "completion_bullets": [],
                "error": detail,
                "frame_id": None,
                "turns": None,
                "max_turns": max_turns,
                "environment": self._child_environment(None),
                "limitations": [],
                "artifacts": [],
                "artifact_refs": [],
            }
            child.finish_failed(detail, failed)
            self._persist_status(child, "failed")
            self._tree.emit("failed", child)
            return failed

        child_frame_id: str | None = None
        if self.store is not None:
            child_frame_id = self.store.new_frame(
                parent_id=self.parent_frame_id,
                kind="delegate",
                name=spec.get("name") or child.child_id,
                model=child_cfg.llm.model,
                depth=child.depth,
            )
            child.set_frame(child_frame_id)
            # SCI-21: an approval card the child raises names it by its task,
            # not only "Sub-agent" (two children of one kind ran side by side).
            headline = _task_headline(spec)
            if headline:
                try:
                    self.store.update_frame(child_frame_id, task_summary=headline)
                except Exception:  # noqa: BLE001 - a label must never fail a child
                    pass
            self._tree.emit("frame_attached", child)
            # stderr: stdout is the result channel of `openai4s run --json` and
            # `openai4s benchmark --json`, and this line made both unparseable.
            print(
                f"[delegate] frame_id={child_frame_id} "
                f"child={child.child_id} depth={child.depth} "
                f"leaf={child.depth >= MAX_DEPTH}",
                file=sys.stderr,
            )

        # Delegated Agents are costly worker processes from the trainer's
        # perspective. Give each worker its own Episode and retain the parent
        # decision as a join key, while leaving Action Ledger ownership with
        # the child Agent itself.
        trajectory_recorder = None
        trajectory_episode = None
        trajectory_parent_decision_id: str | None = None
        child_rl_context: dict[str, Any] | None = None
        parent_rl = spec.get("_rl_parent_context")
        if self.store is not None and isinstance(parent_rl, Mapping):
            parent_episode_id = str(parent_rl.get("episode_id") or "").strip()
            trajectory_parent_decision_id = (
                str(parent_rl.get("decision_id") or "").strip() or None
            )
            if parent_episode_id:
                from openai4s.rl.models import Episode

                child_episode_id = str(
                    child_frame_id or f"{parent_episode_id}:worker:{child.child_id}"
                )
                episode = Episode(
                    episode_id=child_episode_id,
                    task=_spec_to_task(spec),
                    session_id=str(self.parent_frame_id or parent_episode_id),
                    created_at=int(time.time() * 1000),
                    policy_name="delegated-worker",
                    policy_version=str(child_cfg.llm.model or "unknown"),
                    parent_episode_id=parent_episode_id,
                    metadata={
                        "source": "delegation",
                        "training_policy": False,
                        "child_id": child.child_id,
                        "parent_decision_id": trajectory_parent_decision_id,
                    },
                )
                # The recorder's durable episode write happens inside the
                # guard below, so a failed write becomes this child's failure.
                trajectory_episode = episode
                child_rl_context = {"episode_id": child_episode_id}

        # Recording is unconditional whenever the child has a durable frame;
        # the stage-1 Artifact capture hooks stay optional (their flag
        # defaults off) and compose after the recorder so a capture failure
        # can never lose the execution record.
        recorder = (
            DelegatedCellRecorder(self.store, child_frame_id)
            if self.store is not None and child_frame_id
            else None
        )
        capture_hooks = (
            self.cell_hooks_factory(child_frame_id)
            if self.cell_hooks_factory is not None and child_frame_id
            else None
        )

        token = _ACTIVE_DELEGATION.set((self._tree, child.child_id))
        agent: Any | None = None
        step_forwarder: _ChildStepForwarder | None = None
        # R1-RUN-9: the background jobs the child left running, stopped at its end.
        background_stopped: list[str] = []
        scratch = None
        child_workspace = self.workspace
        if self.private_scratch and self.workspace:
            scratch = prepare_child_scratch(
                data_dir=self.cfg.data_dir,
                root_frame_id=str(self.parent_frame_id or "cli"),
                child_id=child.child_id,
                parent_workspace=self.workspace,
            )
            child_workspace = str(scratch.directory)
        # H-76: the files this child's own kernel opened for writing.
        write_collector = (
            ChildWriteCollector(
                self._tree.written_files, child_frame_id, child_workspace
            )
            if child_frame_id
            else None
        )
        try:
            from openai4s.agent.loop import Agent

            if trajectory_episode is not None:
                from openai4s.rl.recorder import TrajectoryRecorder

                trajectory_recorder = TrajectoryRecorder(
                    trajectory_episode, repository=getattr(self.store, "rl", None)
                )
            agent_kwargs: dict[str, Any] = dict(
                cfg=child_cfg,
                max_turns=max_turns,
                verbose=False,
                use_skills=(
                    not execution_policy.restricted
                    or "skills" in execution_policy.allowed
                ),
                allow_delegate=(
                    child.depth < MAX_DEPTH
                    and execution_policy.allows_alias("delegation")
                ),
                frame_id=child_frame_id,
                delegate_depth=child.depth,
                cancellation=_ChildCancellation(child),
                context_policy=_SteeringContextPolicy(child_cfg, child, self._tree),
                workspace=child_workspace,
                read_isolation=self.read_isolation,
                cell_execution_hooks=compose_cell_hooks(
                    recorder, write_collector, capture_hooks
                ),
                delegated_cell_hooks_factory=self.cell_hooks_factory,
                env=self.env,
                # Child kernel lifetimes become durable generation rows under
                # the child frame, so artifact environment provenance resolves
                # the child's real interpreter instead of assuming the daemon.
                generations=self.store,
                # G-70: the first turn says what is already in the working
                # directory, so the child does not probe for it.
                first_turn_note=workspace_manifest(child_workspace).strip(),
                # H-78: the child's replies are charged to its own frame row.
                meter_frame=child_frame_id is not None,
            )
            if trajectory_recorder is not None:
                agent_kwargs.update(
                    trajectory_recorder=trajectory_recorder,
                    trajectory_parent_decision_id=trajectory_parent_decision_id,
                    rl_context=child_rl_context,
                )
            agent = Agent(**agent_kwargs)
            agent.dispatcher.set_child_execution_policy(execution_policy)
            # Item 12: both completion doors send a result short of the
            # parent's fields back to the child once, before it is final.
            set_required_output = getattr(agent.dispatcher, "set_required_output", None)
            if callable(set_required_output):
                set_required_output(spec.get("output_schema"))
            step_sink = self._tree.child_step_sink
            if step_sink is not None:
                # D8: relay the child's meaningful semantic steps (bounded,
                # decorated with the child identity) into the parent session's
                # step sink. Lives on the tree, so nested descendants forward
                # too; the CLI has no sink and stays silent.
                step_forwarder = _ChildStepForwarder(
                    step_sink,
                    child_id=child.child_id,
                    frame_id=child_frame_id,
                    name=child.name or spec.get("name"),
                    depth=child.depth,
                    title=child.title,
                    role=child.role,
                )
                agent.dispatcher.on_step = step_forwarder
            if recorder is not None:
                # The Agent creates its generation registrar inside run(), so
                # the reader is bound late and resolved per cell.
                recorder.bind_generation_source(agent.current_kernel_generation_id)
            if child.attach_agent(agent):
                if trajectory_recorder is not None:
                    try:
                        trajectory_recorder.terminate("cancelled", "cancelled")
                    except Exception:  # noqa: BLE001 - trajectory is observational
                        pass
                return child.stopped_result()
            result = agent.run(_spec_to_task(spec))
        except BaseException as error:  # noqa: BLE001 - child failure is a result
            background_stopped = _stop_child_background(agent)
            if trajectory_recorder is not None:
                try:
                    if child.stop_event.is_set():
                        trajectory_recorder.terminate("cancelled", "cancelled")
                    else:
                        trajectory_recorder.terminate("failed", "error")
                except Exception:  # noqa: BLE001 - trajectory is observational
                    pass
            if child.stop_event.is_set():
                self._persist_status(child, "stopped")
                self._tree.emit("stopped", child)
                return child.stopped_result()
            detail = str(error) or type(error).__name__
            failed = {
                "child_id": child.child_id,
                "name": child.name,
                "title": child.title,
                "role": child.role,
                "stop_reason": "error",
                "task_status": "failed",
                "output": None,
                "completion_bullets": [],
                "error": detail,
                "frame_id": child_frame_id,
                "turns": None,
                "max_turns": max_turns,
                "environment": self._child_environment(child_frame_id),
                "limitations": [],
                "artifacts": self._child_artifacts(child_frame_id),
                "artifact_refs": self._publish_scratch(child, scratch, child_frame_id),
                **self._child_usage(child, child_frame_id),
                **_input_report(spec, child_workspace, None),
                **files_written_field(write_collector),
                **_background_stopped_field(background_stopped),
            }
            self._attach_artifact_evidence(failed, child_frame_id)
            child.finish_failed(detail, failed)
            self._persist_status(child, "failed")
            self._tree.emit("failed", child)
            return failed
        finally:
            if agent is not None:
                background_stopped += _stop_child_background(agent)
                _leave_sandboxes_to_session(agent)
                child.detach_agent(agent)
            if step_forwarder is not None:
                step_forwarder.flush()
            _ACTIVE_DELEGATION.reset(token)

        # Cancellation wins every race, including a late host.submit_output.
        if (
            trajectory_recorder is not None
            and trajectory_recorder.episode.status == "running"
        ):
            try:
                if result.get("stop_reason") == "submitted":
                    trajectory_recorder.terminate("completed", "submitted")
                else:
                    trajectory_recorder.terminate("failed", "error")
            except Exception:  # noqa: BLE001 - trajectory is observational
                pass
        if child.stop_event.is_set() or result.get("stop_reason") == "cancelled":
            child.request_stop(child.stop_event_reason())
            self._persist_status(child, "stopped")
            self._tree.emit("stopped", child)
            return child.stopped_result()

        submitted = result.get("submitted_output") or {}
        sent_back = getattr(agent.dispatcher, "sent_back_result", None)
        if not submitted and callable(sent_back):
            # Item 12: the child stopped before it finished again after its
            # result was sent back for a missing field (the reminder came on
            # its last turn, for one). The parent reads that result, and the
            # schema check below names the field it lacks.
            submitted = sent_back() or {}
        artifact_refs = self._publish_scratch(child, scratch, child_frame_id)
        out = {
            "child_id": child.child_id,
            "name": spec.get("name"),
            "title": child.title,
            "role": child.role,
            "stop_reason": result.get("stop_reason"),
            "output": submitted.get("output"),
            "completion_bullets": submitted.get("completion_bullets", []),
            "final_message": result.get("final_message"),
            "frame_id": child_frame_id,
            "turns": result.get("turns"),
            "max_turns": max_turns,
            "environment": self._child_environment(child_frame_id),
            "limitations": _completion_limitations(submitted.get("output")),
            "artifacts": self._child_artifacts(child_frame_id),
            "artifact_refs": artifact_refs,
            "request_id": child.request_id,
            "attempt_id": child.attempt_id,
            **self._child_usage(child, child_frame_id),
            **_input_report(spec, child_workspace, submitted.get("output")),
            **files_written_field(write_collector),
            **_background_stopped_field(background_stopped),
        }
        self._attach_artifact_evidence(out, child_frame_id)
        schema = spec.get("output_schema")
        if schema is not None:
            from openai4s.host.completion import validate_output_schema

            # A ``finalize_response`` hands the named fields over in its
            # ``fields`` object; the parent reads them where it asked for them.
            out["output"] = delegated_output(out["output"], schema)
            violation = validate_output_schema(out["output"], schema)
            if violation:
                error = f"output_schema violation: {violation}"
                out["error"] = error
                out["task_status"] = "failed"
                child.finish_failed(error, out)
                self._persist_status(child, "failed")
                self._tree.emit("failed", child)
                return out

        # Single-writer task_status derivation: the child's declaration is
        # input; require_artifacts is verified against the store and can only
        # downgrade the claim.
        missing = _missing_required_artifacts(
            _validated_require_artifacts(spec), out["artifacts"]
        )
        if missing is not None:
            out["missing_artifacts"] = missing
        out["task_status"] = _derive_task_status(
            result.get("stop_reason"), submitted, result.get("final_message"), missing
        )

        if result.get("stop_reason") in ("max_turns", "no_progress"):
            # A child that exhausted its turn budget, or whose no-progress
            # circuit tripped, did not finish its task; 'done' would launder
            # that into success. The envelope keeps the raw stop_reason; the
            # durable lifecycle records failure.
            error = (
                "max_turns exhausted before completion"
                if result.get("stop_reason") == "max_turns"
                else "no_progress: the child kept repeating the same action"
            )
            out["error"] = error
            child.finish_failed(error, out)
            self._persist_status(child, "failed")
            self._tree.emit("failed", child)
            return out

        # A stop arriving between schema validation and publication still wins.
        if not child.finish_done(out):
            self._persist_status(child, "stopped")
            self._tree.emit("stopped", child)
            return child.stopped_result()
        self._persist_status(child, "done")
        self._tree.emit("done", child)
        return out

    def _child_environment(self, child_frame_id: str | None) -> dict[str, Any]:
        """The environment actually in effect for one child, honestly sourced.

        The configured :class:`KernelEnvSpec` is the baseline; when the child
        worker really spawned it registered a durable kernel generation under
        the child frame, and that row (which also reflects a mid-run
        ``env_use`` switch) overrides the configuration.
        """
        env = self.env
        info: dict[str, Any] = {
            "python": env.python if env is not None else None,
            "env_name": env.env_name if env is not None else None,
            "env_root": env.env_root if env is not None else None,
            "r_env": env.r_env if env is not None else None,
            "generation_id": None,
        }
        if self.store is None or not child_frame_id:
            return info
        reader = getattr(self.store, "latest_kernel_generation", None)
        if not callable(reader):
            return info
        try:
            row = reader(child_frame_id, "python")
        except Exception:  # noqa: BLE001 - provenance must not fail the child
            row = None
        if isinstance(row, Mapping):
            info["generation_id"] = row.get("generation_id")
            environment = row.get("environment")
            if isinstance(environment, Mapping):
                if environment.get("interpreter"):
                    info["python"] = environment["interpreter"]
                if environment.get("environment_name") is not None:
                    info["env_name"] = environment["environment_name"]
                if environment.get("environment_root") is not None:
                    info["env_root"] = environment["environment_root"]
        return info

    def _child_usage(self, child: _Child, child_frame_id: str | None) -> dict[str, Any]:
        """H-78: how long the child ran and the tokens its own frame recorded.

        ``usage`` is read back from the child's ``frames`` row -- the row the
        child page's header reads -- so the card and that header cannot
        disagree. No store or frame omits it rather than reporting zero.
        """
        extra: dict[str, Any] = {}
        if child.started_at is not None:
            elapsed = self._tree.clock() - child.started_at
            extra["duration_s"] = round(max(0.0, elapsed), 1)
        if self.store is None or not child_frame_id:
            return extra
        try:
            frame = self.store.get_frame(child_frame_id) or {}
        except Exception:  # noqa: BLE001 - a usage read must not fail the child
            return extra
        extra["usage"] = {
            "input_tokens": int(frame.get("input_tokens") or 0),
            "output_tokens": int(frame.get("output_tokens") or 0),
        }
        return extra

    def _child_artifacts(self, child_frame_id: str | None) -> list[str]:
        """Artifact names the store attributes to the child frame — never
        the child's own claims."""
        if self.store is None or not child_frame_id:
            return []
        reader = getattr(self.store, "artifact_names_for_frame", None)
        if not callable(reader):
            return []
        try:
            names = reader(child_frame_id)
        except Exception:  # noqa: BLE001 - evidence lookup must not fail the child
            return []
        return [str(name) for name in names or ()]

    def _artifact_evidence(self, child_frame_id: str | None) -> dict[str, Any] | None:
        """Store-derived version check for this child, or None when there is no frame.

        A missing store or frame omits the key. A read or projection error
        returns an empty unavailable envelope and never fails the child.
        """
        if self.store is None or not child_frame_id:
            return None
        reader = getattr(self.store, "artifact_evidence_rows_for_frame", None)
        if not callable(reader):
            return _evidence_unavailable()
        try:
            rows = reader(child_frame_id, limit=EVIDENCE_ITEM_CAP)
            return _project_artifact_evidence(rows, child_frame_id)
        except Exception:  # noqa: BLE001 - evidence lookup must not fail the child
            return _evidence_unavailable()

    def _attach_artifact_evidence(
        self, envelope: dict[str, Any], child_frame_id: str | None
    ) -> None:
        evidence = self._artifact_evidence(child_frame_id)
        if evidence is not None:
            envelope["artifact_evidence"] = evidence

    def _publish_scratch(
        self,
        child: _Child,
        scratch: Any,
        child_frame_id: str | None,
    ) -> list[dict[str, Any]]:
        if scratch is None:
            return list(child.artifact_refs)
        refs = publish_child_outputs(
            scratch,
            store=self.store,
            child_frame_id=child_frame_id,
            root_frame_id=self.parent_frame_id,
            data_dir=self.cfg.data_dir,
        )
        child.artifact_refs = refs
        return refs

    def _run_with_retries(self, child: _Child) -> dict[str, Any]:
        """Run one child, then apply its bounded ``retries`` option.

        Each retry is a NEW child (a terminal delegation row is immutable and
        every attempt consumes session budget normally), re-run with the
        previous attempt's limitations appended to the request. The final
        attempt's envelope is what the caller sees. There is no other
        automatic retry anywhere in the delegation runtime.
        """
        result = self._run_one(child)
        budget = _retry_budget(child.spec)
        attempt = 0
        while (
            attempt < budget
            and result.get("task_status") in _RETRYABLE_STATUS
            and result.get("stop_reason") != "stopped"
            and not child.stop_event.is_set()
            and not child._retry_chain.cancelled()
        ):
            attempt += 1
            retry_spec = _retry_spec(child.spec, result, attempt)
            try:
                retry_child = self._tree.create_retry(
                    child,
                    spec=retry_spec,
                    parent_child_id=self.parent_child_id,
                    depth=self.depth,
                    parent_frame_id=self.parent_frame_id,
                    store=self.store,
                    direct_children=self._children,
                )
            except DelegationError:
                # Budget exhausted: the honest last result stands.
                break
            if retry_child is None:
                break
            child = retry_child
            result = self._run_one(retry_child)
        return result

    def __call__(self, spec: dict[str, Any]) -> Any:
        if self.depth >= MAX_DEPTH:
            raise DelegationError(
                f"agents at depth {MAX_DEPTH} are leaves and cannot delegate"
            )
        request = spec.get("request")
        wait = spec.get("wait", True)
        if isinstance(request, list):
            items, is_list = request, True
        elif request is None and spec.get("task"):
            # G-69: a structured brief may carry its task in `task` alone;
            # the one child inherits every field from the call.
            items, is_list = [{}], False
        else:
            items, is_list = [request], False
        if len(items) > FANOUT_CAP:
            raise DelegationError(
                f"delegate fanout {len(items)} exceeds cap {FANOUT_CAP}; "
                "split into multiple waves"
            )
        if self.cell_hooks_factory is not None and (not wait or len(items) != 1):
            # Stage 1's Web hook proves authorship by bracketing one child
            # Code Cell with a shared-workspace snapshot and durable capture.
            # Two children executing Cells concurrently can each observe the
            # other's writes, so no directory-diff algorithm can truthfully
            # attribute those bytes. Reject before reserving budget or creating
            # child rows. Synchronous single-child delegation, including a
            # nested chain, remains safe because the blocked ancestor cannot
            # mutate the workspace while its child executes.
            raise DelegationError(
                "parallel delegation is unavailable while trusted Artifact "
                "capture is enabled; delegate one child with wait=true"
            )
        if self.cell_hooks_factory is not None:
            admission = self._tree.trusted_capture_admission
            if admission is not None:
                try:
                    refusal = admission()
                except BaseException:
                    refusal = "trusted Artifact capture admission could not be verified"
                if refusal:
                    raise DelegationError(str(refusal))
        lease = nullcontext()
        if self.cell_hooks_factory is not None:
            lease_factory = self._tree.trusted_capture_lease
            if lease_factory is not None:
                try:
                    lease = lease_factory()
                except BaseException as error:
                    raise DelegationError(
                        "trusted Artifact capture admission could not be verified"
                    ) from error
                if not callable(getattr(lease, "__enter__", None)) or not callable(
                    getattr(lease, "__exit__", None)
                ):
                    raise DelegationError(
                        "trusted Artifact capture admission could not be verified"
                    )
        with lease:
            capture_gate = None
            if self.cell_hooks_factory is not None:
                capture_gate = self._tree.trusted_capture_gate
                if not capture_gate.acquire(blocking=False):
                    # Waiting would strand a parent Cell behind work it is
                    # itself awaiting, so contention is an admission refusal
                    # rather than a queue.
                    raise DelegationError(
                        "another delegated child owns trusted Artifact capture; "
                        "wait for it to finish before delegating again"
                    )
            try:
                return self._call_admitted(
                    spec, items, is_list=is_list, wait=bool(wait)
                )
            finally:
                if capture_gate is not None:
                    capture_gate.release()

    def _call_admitted(
        self,
        spec: dict[str, Any],
        items: list[Any],
        *,
        is_list: bool,
        wait: bool,
    ) -> Any:
        """Spawn after trusted-capture admission has become exclusive."""

        child_specs = [
            _with_default_model(_normalize_item(item, spec), self._tree.default_model)
            for item in items
        ]
        # The enclosing call's value is dispatcher-owned: _m_delegate strips a
        # caller-supplied one before attaching the bound RL context. Dropping
        # it too would leave an RL-bound root's children without a parent.
        trusted_parent = spec.get("_rl_parent_context")
        parent_context = (
            trusted_parent
            if isinstance(trusted_parent, Mapping) and trusted_parent
            else self.rl_context
        )
        for child_spec in child_specs:
            # A fan-out item is untrusted input too; never preserve a forged
            # parent pointer it carries.
            child_spec.pop("_rl_parent_context", None)
            if parent_context:
                child_spec["_rl_parent_context"] = dict(parent_context)
        if self.parent_child_id is not None:
            with self._tree.lock:
                parent = self._tree.children.get(self.parent_child_id)
            if parent is None:
                raise DelegationError("delegation parent is no longer available")
            child_specs = [
                _apply_parent_execution_ceiling(child_spec, parent.spec)
                for child_spec in child_specs
            ]
        if self.cell_hooks_factory is not None:
            child_specs = [
                _apply_trusted_capture_ceiling(child_spec) for child_spec in child_specs
            ]
        for child_spec in child_specs:
            try:
                child_execution_policy(child_spec)
                _child_turn_budget(
                    child_spec,
                    self.child_max_turns,
                    self.cfg.max_turns,
                )
            except (TypeError, ValueError) as error:
                raise DelegationError(
                    f"invalid child execution policy: {error}"
                ) from error
            # Before any budget is reserved or row written: a model override
            # that would move the child somewhere no credential was entered
            # for is refused here, in the delegating Cell, at no cost.
            _child_config(self.cfg, child_spec, self._tree.destination_credential)
            _validated_require_artifacts(child_spec)
            if _retry_budget(child_spec) > 0 and not wait:
                # An asynchronous child is collected once through its own
                # handle; a retry's replacement result would be unobservable.
                raise DelegationError(
                    "retries requires wait: true — collect an asynchronous "
                    "child and re-delegate explicitly instead"
                )
        # H-77: hash every attached file once, before budget or rows; a file
        # that cannot be named by its bytes refuses the call.
        self._resolve_attached_inputs(child_specs)
        identity = delegation_identity(spec)
        if identity is not None and len(child_specs) == 1:
            with self._tree.lock:
                if self.parent_child_id is not None:
                    parent = self._tree.children.get(self.parent_child_id)
                    if (
                        parent is None
                        or parent.stop_event.is_set()
                        or parent.snapshot()["status"] != "running"
                    ):
                        raise DelegationError(
                            "cannot delegate from a stopped or finished child"
                        )
                reservation = self.budget.reserve_request(
                    depth=self.depth,
                    parent_child_id=self.parent_child_id,
                    parent_action_group_id=identity[0],
                    native_call_id=identity[1],
                    request_sha256=request_sha256(child_specs[0]),
                    payload=child_specs[0],
                )
                child, reused = self._child_from_reservation(
                    reservation, child_specs[0]
                )
            if reused:
                return self._reuse_child(child, wait=wait, is_list=is_list)
            children = [child]
        else:
            child_ids = self._reserve(len(items))
            children = []
            # Distinct within the call, as the step card names them.
            titles = titles_for(child_specs)
            for child_id, child_spec, title in zip(child_ids, child_specs, titles):
                child = _Child(
                    child_id,
                    child_spec.get("name"),
                    child_spec,
                    depth=self.depth + 1,
                    parent_child_id=self.parent_child_id,
                    parent_frame_id=self.parent_frame_id,
                    store=self.store,
                    budget=self.budget,
                    clock=self._tree.clock,
                    title=title,
                )
                with self._tree.lock:
                    self._children[child.child_id] = child
                self._tree.register(child)
                children.append(child)

        # A pooled thread starts with whatever context it was created in --
        # `ThreadPoolExecutor.submit` copies nothing -- so a child would run
        # with no execution principal and no correlation id. The principal
        # matters most: a sub-agent reads user data through the same `host.*`
        # surface its parent does, and `resolve()` refuses an execution that
        # carries none, so without this every delegated read in team mode
        # fails closed. A child runs as its parent, never wider.
        #
        # One wrapper *per child*, not one for the fan-out: `carry_context`
        # captures a single `Context`, and a `Context` cannot be entered
        # twice concurrently -- sharing one across a fan-out raises "cannot
        # enter context: already entered" in every sibling but the first.
        if not wait:
            for child in children:
                child.set_future(self._pool.submit(carry_context(self._run_one), child))
            handles = [child.snapshot() for child in children]
            return handles if is_list else handles[0]

        if len(children) == 1:
            # On the caller's own thread, which already has the context.
            results = [self._run_with_retries(children[0])]
        else:
            futures = [
                self._pool.submit(carry_context(self._run_with_retries), child)
                for child in children
            ]
            for child, future in zip(children, futures):
                child.set_future(future)
            results = [future.result() for future in futures]
        results = _with_inputs_check(results)
        return results if is_list else results[0]

    def _resolve_attached_inputs(self, child_specs: list[dict[str, Any]]) -> None:
        """H-77: record each attached file's hash on the child specs.

        One call's children that name the same inputs share one resolution,
        so a fan-out compares every child against the same recorded bytes.
        """
        resolved: dict[str, list[dict]] = {}
        for child_spec in child_specs:
            # Runner-owned: a caller-supplied `_inputs` would be a forged hash.
            child_spec.pop("_inputs", None)
            raw = child_spec.get("inputs")
            if raw is None:
                continue
            key = repr(raw)
            if key not in resolved:
                try:
                    resolved[key] = resolve_inputs(raw, self.workspace)
                except InputError as error:
                    raise DelegationError(f"delegate inputs: {error}") from error
            child_spec["_inputs"] = resolved[key]

    def children(self) -> list[dict[str, Any]]:
        with self._tree.lock:
            direct = list(self._children.values())
        return [child.snapshot() for child in direct]

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None] | None) -> None:
        """(Re)point the shared tree's live delegation event sink."""

        self._tree.event_sink = sink

    def set_child_step_sink(
        self, sink: Callable[[dict[str, Any]], None] | None
    ) -> None:
        """(Re)point the shared tree's child step relay target."""

        self._tree.child_step_sink = sink

    def set_trusted_capture_admission(
        self, admission: Callable[[], str | None] | None
    ) -> None:
        """Update the shared tree's Web-owned capture precondition."""

        self._tree.trusted_capture_admission = admission

    def set_trusted_capture_lease(self, lease: Callable[[], Any] | None) -> None:
        """Update the shared tree's atomic capture lifetime."""

        self._tree.trusted_capture_lease = lease

    def producer_for(self, path: str | os.PathLike[str]) -> str | None:
        """H-76: the child frame whose kernel wrote ``path``, if unchanged since."""

        return self._tree.written_files.producer_for(path)

    def remote_for(self, path: str | os.PathLike[str]) -> list[dict[str, Any]] | None:
        """What the child Cell that wrote ``path`` had computed elsewhere, if any."""

        return self._tree.written_files.remote_for(path)

    def ran_since(self, moment: float) -> bool:
        """Whether any child of the tree could write files at ``moment`` or later."""

        with self._tree.lock:
            children = list(self._tree.children.values())
        return any(child.ran_since(moment) for child in children)

    def collect(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        """Wait within one call-wide budget, then snapshot every target."""

        child_ids = spec.get("child_ids")
        timeout = spec.get("timeout")
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 <= timeout <= 3600
            or not math.isfinite(timeout)
        ):
            raise ValueError(
                "collect timeout must be a finite number between 0 and 3600 seconds"
            )
        deadline = None if timeout is None else time.monotonic() + timeout
        # Only a missing `child_ids` means every child. `[]` is what a filter
        # that matched none passes on: read as "every child", it made the
        # caller wait for the children it had just ruled out.
        with self._tree.lock:
            targets = (
                list(self._children.values())
                if child_ids is None
                else [
                    self._children[item] for item in child_ids if item in self._children
                ]
            )
        stop_waiting = False
        for child in targets:
            if self.cancelled is not None and self.cancelled():
                self.cancel_all()
                break
            future = child.future
            while future is not None and not future.done():
                if self.cancelled is not None and self.cancelled():
                    self.cancel_all()
                    stop_waiting = True
                    break
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    stop_waiting = True
                    break
                # Never hold the tree lock while waiting or calling a runtime
                # cancellation hook. A short wait also makes None cancellable.
                wait_for = 0.25 if remaining is None else min(0.25, remaining)
                try:
                    future.result(timeout=wait_for)
                except TimeoutError:
                    pass
                except BaseException:  # noqa: BLE001 - handled in the final snapshot
                    break
            if stop_waiting:
                break

        output: list[dict[str, Any]] = []
        for child in targets:
            future = child.future
            if future is not None and future.done():
                try:
                    future.result(timeout=0)
                except CancelledError:
                    child.request_stop(child.stop_event_reason())
                except BaseException as error:  # noqa: BLE001
                    detail = str(error) or type(error).__name__
                    failed = {
                        "child_id": child.child_id,
                        "stop_reason": "error",
                        "task_status": "failed",
                        "output": None,
                        "error": detail,
                    }
                    child.finish_failed(detail, failed)
            # Timeout only ends this observation. An unfinished Future keeps
            # its real state and all request/attempt/Artifact identities.
            output.append(self._enrich_result(child.result or child.snapshot(), child))
        return output

    def continue_child(self, child_id: str, *, wait: bool = True) -> dict[str, Any]:
        """Create the next attempt for a durable request.

        Restore never calls this. After a daemon restart the original child
        stays stopped until the caller continues it explicitly.
        """

        if self.cell_hooks_factory is not None and not wait:
            raise DelegationError(
                "parallel delegation is unavailable while trusted Artifact "
                "capture is enabled; delegate one child with wait=true"
            )
        reservation = self.budget.continue_request(
            child_id=child_id,
            depth=self.depth,
            parent_child_id=self.parent_child_id,
        )
        payload = dict(reservation.get("payload") or {})
        if not payload.get("request"):
            payload["request"] = payload.get("task") or payload.get("name") or child_id
        with self._tree.lock:
            child, _reused = self._child_from_reservation(reservation, payload)
        if wait:
            return self._enrich_result(self._run_with_retries(child), child)
        child.set_future(self._pool.submit(carry_context(self._run_one), child))
        return self._enrich_result(child.snapshot(), child)

    def materialize_child(
        self,
        child_id: str,
        *,
        paths: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Copy published child Artifact versions into the parent workspace.

        Never deletes Artifact versions.
        """

        if not self.workspace:
            raise DelegationError("materialize requires a parent workspace")
        with self._tree.lock:
            child = self._children.get(child_id) or self._tree.children.get(child_id)
        if child is None:
            child = self._restore_one_child(child_id)
        if child is None:
            raise KeyError(f"no such child {child_id!r}")
        refs = list(child.artifact_refs)
        if (
            not refs
            and child.result
            and isinstance(child.result.get("artifact_refs"), list)
        ):
            refs = list(child.result["artifact_refs"])
        return materialize_outputs_into_parent(
            parent_workspace=self.workspace,
            artifact_refs=refs,
            store=self.store,
            paths=paths,
        )

    def stop_child(self, child_id: str) -> dict[str, Any]:
        return self._stop_subtree(
            child_id,
            f"stopped by parent {self.parent_child_id or 'root'}",
        )

    def _stop_subtree(self, child_id: str, reason: str) -> dict[str, Any]:
        with self._tree.lock:
            if child_id not in self._children:
                raise KeyError(f"no such child {child_id!r}")
            stopped = self._tree.cancel_retry_subtrees([child_id], reason)
        self._signal_stopped(stopped, direct_ids={child_id})
        return self._children[child_id].snapshot()

    def _signal_stopped(
        self,
        stopped: Sequence[tuple[_Child, bool, Any | None, Future | None]],
        *,
        direct_ids: set[str],
    ) -> None:
        """Signal runtime handles after atomic tree cancellation is published."""

        for child, first, agent, future in stopped:
            if future is not None:
                future.cancel()
            if first and agent is not None:
                try:
                    agent.interrupt_foreground()
                except Exception:  # noqa: BLE001 - exact interrupt is best effort
                    pass
            if child.snapshot()["status"] == "stopped":
                self._persist_status(child, "stopped")
                self._tree.emit(
                    "stopped",
                    child,
                    propagated=child.child_id not in direct_ids,
                )

    def send_message(self, spec: dict[str, Any]) -> dict[str, Any]:
        child_id = spec["child_id"]
        with self._tree.lock:
            child = self._children.get(child_id)
        if child is None:
            raise KeyError(f"no such child {child_id!r}")
        message = _SteeringMessage(
            self._tree.next_message_id(),
            str(spec.get("message", "")),
            self._tree.clock(),
        )
        accepted, queued = child.enqueue(message)
        if not accepted:
            return {
                "ok": False,
                "child_id": child_id,
                "message_id": message.message_id,
                "status": "rejected",
                "queued": queued,
                "reason": f"child is {child.snapshot()['status']}",
            }
        self._tree.emit("steering_queued", child, message_id=message.message_id)
        return {
            "ok": True,
            "child_id": child_id,
            "message_id": message.message_id,
            "status": "queued",
            "queued": queued,
            "delivered": False,
        }

    def delegation_stats(self) -> dict[str, Any]:
        children = self._tree.subtree(self.parent_child_id)
        usage = self.budget.usage()
        stats: dict[str, Any] = {
            "total": len(children),
            "direct_total": len(self._children),
            "running": 0,
            "done": 0,
            "failed": 0,
            "stopped": 0,
            "pending": 0,
            "spawned_session": usage["spawned"],
            "active_session": usage["active"],
            "remaining_session_budget": usage["remaining"],
            "budget_root_frame_id": usage["root_frame_id"],
            "depth": self.depth,
        }
        for child in children:
            status = child.snapshot()["status"]
            stats[status] = stats.get(status, 0) + 1
        return stats

    def cancel_all(self, reason: str = "parent cancelled") -> list[str]:
        """Cancel every descendant owned by this runner's subtree."""

        with self._tree.lock:
            direct_ids = list(self._children)
            stopped = self._tree.cancel_retry_subtrees(direct_ids, reason)
        self._signal_stopped(stopped, direct_ids=set(direct_ids))
        return direct_ids

    def close(self, *, cancel: bool = False) -> None:
        if cancel:
            self.cancel_all("delegation runner closed")
        self._pool.shutdown(wait=False, cancel_futures=cancel)

    def _persist_status(self, child: _Child, status: str) -> None:
        snapshot = child.snapshot()
        frame_id = snapshot.get("frame_id")
        if child.store is None or not frame_id:
            return
        try:
            child.store.update_frame(frame_id, status=status)
        except Exception:  # noqa: BLE001 - state remains observable in memory
            pass


def _evidence_unavailable() -> dict[str, Any]:
    return {
        "scope": _EVIDENCE_SCOPE,
        "items": [],
        "total": 0,
        "truncated": False,
        "unavailable": True,
        "checked_at": time.time(),
    }


def _evidence_text(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value[:_EVIDENCE_TEXT_LIMIT]


def _evidence_checksum(value: Any) -> str | None:
    if isinstance(value, str) and _EVIDENCE_SHA256.fullmatch(value):
        return value
    return None


def _snapshot_reason(path: Any, size_bytes: Any) -> str | None:
    """One snapshot reason, or None when the recorded file is present and sized.

    This stats the path. It does not read or hash the bytes.
    """
    if not isinstance(path, str) or not path.strip():
        return "no_snapshot"
    try:
        if not os.path.isfile(path):
            return "snapshot_missing"
        actual = os.path.getsize(path)
    except OSError:
        return "snapshot_missing"
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
        return "size_mismatch"
    if actual != size_bytes:
        return "size_mismatch"
    return None


def _latest_observation(observations: list[Any]) -> Mapping[str, Any] | None:
    best: Mapping[str, Any] | None = None
    best_key: tuple[int, str] | None = None
    for obs in observations:
        if not isinstance(obs, Mapping):
            continue
        try:
            stamp = int(obs.get("created_at") or 0)
        except (TypeError, ValueError):
            stamp = 0
        key = (stamp, str(obs.get("observation_id") or ""))
        if best_key is None or key > best_key:
            best = obs
            best_key = key
    return best


def _cell_receipt(
    cell_id: Any, cells: Any, child_frame_id: str
) -> tuple[str | None, str | None]:
    """``(cell_status, reason)``. A missing Cell id is noted, not a failure."""
    if not isinstance(cell_id, str) or not cell_id:
        return None, "no_cell_receipt"
    cell = cells.get(cell_id) if isinstance(cells, Mapping) else None
    if not isinstance(cell, Mapping):
        return None, "cell_not_recorded"
    if cell.get("frame_id") != child_frame_id:
        return None, "cell_other_frame"
    status = cell.get("status")
    if status == "ok":
        return "ok", None
    if status in _EVIDENCE_CELL_STATUS:
        return str(status), "cell_failed"
    return None, "cell_failed"


def _attributed_to_frame(
    version: Mapping[str, Any],
    observations: list[Any],
    child_frame_id: str,
) -> bool:
    """True when this version row or one of its observations names the child."""
    if version.get("frame_id") == child_frame_id:
        return True
    return any(
        isinstance(obs, Mapping) and obs.get("frame_id") == child_frame_id
        for obs in observations
    )


def _project_artifact_evidence(rows: Any, child_frame_id: str) -> dict[str, Any]:
    """Turn one frame's raw capture rows into the bounded public evidence object."""
    if not isinstance(rows, Mapping):
        raise TypeError("artifact evidence rows must be a mapping")
    raw_versions = rows.get("versions")
    raw_observations = rows.get("observations")
    if not isinstance(raw_versions, list) or not isinstance(raw_observations, list):
        raise TypeError("artifact evidence rows are incomplete")
    seen: list[Mapping[str, Any]] = []
    seen_ids: set[str] = set()
    for row in raw_versions:
        if not isinstance(row, Mapping):
            continue
        version_id = row.get("version_id")
        if not isinstance(version_id, str) or not version_id or version_id in seen_ids:
            continue
        seen_ids.add(version_id)
        seen.append(row)
    reported = rows.get("total")
    if isinstance(reported, bool) or not isinstance(reported, int) or reported < 0:
        reported = len(seen)
    total = max(reported, len(seen))
    kept = seen[:EVIDENCE_ITEM_CAP]
    kept_ids = {str(row["version_id"]) for row in kept}
    by_version: dict[str, list[Any]] = {}
    for obs in raw_observations:
        if not isinstance(obs, Mapping):
            continue
        version_id = obs.get("version_id")
        if isinstance(version_id, str) and version_id in kept_ids:
            by_version.setdefault(version_id, []).append(obs)
    cells = rows.get("cells")
    items: list[dict[str, Any]] = []
    for version in kept:
        version_id = str(version["version_id"])
        observations = by_version.get(version_id, [])
        frame_observations = [
            obs
            for obs in observations
            if isinstance(obs, Mapping) and obs.get("frame_id") == child_frame_id
        ]
        owned = version.get("frame_id") == child_frame_id
        latest = _latest_observation(frame_observations)
        # An owned version that already names a Cell keeps that Cell. One
        # that does not adopts the latest same-frame observation, so a later
        # failed or interrupted producer cannot stay "verified" on an empty
        # producing_cell_id. A version with neither stays cell-less.
        cell_id = version.get("producing_cell_id") if owned else None
        if not isinstance(cell_id, str) or not cell_id:
            cell_id = latest.get("producing_cell_id") if latest is not None else None
        kind = latest.get("capture_kind") if latest is not None else None
        capture_kind = kind if kind in _EVIDENCE_CAPTURE_KINDS else None
        checksum = _evidence_checksum(version.get("checksum"))
        size_bytes = version.get("size_bytes")
        public_size = (
            size_bytes
            if isinstance(size_bytes, int) and not isinstance(size_bytes, bool)
            else None
        )
        found: list[str] = []
        if not _attributed_to_frame(version, observations, child_frame_id):
            found.append("other_frame")
        if checksum is None:
            found.append("no_checksum")
        snapshot_reason = _snapshot_reason(version.get("snapshot_path"), size_bytes)
        if snapshot_reason is not None:
            found.append(snapshot_reason)
        cell_status, cell_reason = _cell_receipt(cell_id, cells, child_frame_id)
        if cell_reason is not None:
            found.append(cell_reason)
        reasons = [code for code in _EVIDENCE_REASONS if code in found][:4]
        blocking = [code for code in found if code != "no_cell_receipt"]
        items.append(
            {
                "filename": _evidence_text(version.get("filename")),
                "artifact_id": _evidence_text(version.get("artifact_id")),
                "version_id": _evidence_text(version_id),
                "checksum": checksum,
                "size_bytes": public_size,
                "capture_kind": capture_kind,
                "producing_cell_id": _evidence_text(cell_id),
                "cell_status": cell_status,
                "verdict": (
                    "insufficient_evidence"
                    if blocking
                    else "verified_version_and_producer"
                ),
                "reasons": reasons,
            }
        )
    return project_browser_artifact_evidence(
        {
            "scope": _EVIDENCE_SCOPE,
            "items": items,
            "total": total,
            "truncated": total > len(items),
            # Frozen when the child finishes. A later panel read does not re-check.
            "checked_at": time.time(),
        }
    )


def _derive_task_status(
    stop_reason: Any,
    submitted: Mapping[str, Any],
    final_message: Any,
    missing_artifacts: list[str] | None,
) -> str:
    """The single authoritative task_status derivation for one child envelope.

    The child's declaration (``submit_output``'s top-level ``task_status`` or
    ``finalize_response``'s property, which lands inside ``output``) is input;
    machine checks can only DOWNGRADE it. ``max_turns`` is at best partial —
    failed when the child produced literally nothing. A terminated child that
    never submitted is failed regardless of what its transport said.
    """
    if stop_reason in ("max_turns", "no_progress"):
        return "partial" if (submitted or final_message) else "failed"
    if not submitted and stop_reason != "submitted":
        return "failed"
    declared = submitted.get("task_status")
    if declared is None:
        output = submitted.get("output")
        if isinstance(output, Mapping):
            declared = output.get("task_status")
    if not isinstance(declared, str) or declared not in _TASK_STATUS_RANK:
        declared = "completed"
    status = declared
    if missing_artifacts:
        # Required artifacts the store cannot attribute to this child cap the
        # status at partial; a declared blocked/failed already ranks lower.
        if _TASK_STATUS_RANK[status] < _TASK_STATUS_RANK["partial"]:
            status = "partial"
    return status


def _completion_limitations(output: Any) -> list[str]:
    """The child's own structured limitations, normalized to a string list."""
    if not isinstance(output, Mapping):
        return []
    for key in _LIMITATION_ALIASES:
        value = output.get(key)
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        if isinstance(value, (list, tuple)):
            items = [str(item).strip() for item in value if str(item).strip()]
            if items:
                return items
    return []


def _validated_require_artifacts(spec: Mapping[str, Any]) -> list[str] | None:
    """Parse ``require_artifacts``: exact names or trailing-star globs only."""
    raw = spec.get("require_artifacts")
    if raw is None:
        return None
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        raise DelegationError(
            "require_artifacts must be a list of artifact filenames "
            "(exact names or trailing-star globs)"
        )
    patterns: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if not name:
            raise DelegationError(
                "require_artifacts must contain only non-empty filenames"
            )
        if "*" in name[:-1]:
            raise DelegationError(
                f"require_artifacts pattern {name!r} is invalid: '*' is only "
                "supported as a trailing glob"
            )
        patterns.append(name)
    return patterns


def _missing_required_artifacts(
    patterns: list[str] | None, produced: list[str]
) -> list[str] | None:
    """Which required names/globs no store-attributed artifact satisfies."""
    if patterns is None:
        return None
    missing: list[str] = []
    for pattern in patterns:
        if pattern.endswith("*"):
            prefix = pattern[:-1]
            if not any(name.startswith(prefix) for name in produced):
                missing.append(pattern)
        elif pattern not in produced:
            missing.append(pattern)
    return missing


def _retry_budget(spec: Mapping[str, Any]) -> int:
    """The clamped 0..2 bounded-retry option; malformed values are refused."""
    raw = spec.get("retries")
    if raw is None:
        return 0
    if isinstance(raw, bool):
        raise DelegationError("retries must be an integer (clamped to 0-2)")
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        raise DelegationError("retries must be an integer (clamped to 0-2)") from None
    return max(0, min(2, parsed))


def _retry_spec(
    spec: Mapping[str, Any], previous: Mapping[str, Any], attempt: int
) -> dict[str, Any]:
    """The re-run spec: same task, previous limitations appended as context."""
    retry = dict(spec)
    # The retry loop owns the budget; a nested reading of the option must not
    # multiply it.
    retry.pop("retries", None)
    lines = [
        f"[Retry {attempt}] The previous attempt ended with "
        f"task_status={previous.get('task_status')}."
    ]
    if previous.get("error"):
        lines.append(f"Previous error: {previous['error']}")
    limitations = previous.get("limitations") or []
    if limitations:
        lines.append("Previous limitations:")
        lines.extend(f"- {item}" for item in limitations)
    if previous.get("missing_artifacts"):
        lines.append(
            "Missing required artifacts: "
            + ", ".join(str(item) for item in previous["missing_artifacts"])
        )
    note = "\n".join(lines)
    request = retry.get("request")
    if isinstance(request, str):
        retry["request"] = request + "\n\n" + note
    elif isinstance(request, Mapping):
        inner = dict(request)
        for key in ("task", "prompt"):
            if inner.get(key):
                inner[key] = f"{inner[key]}\n\n{note}"
                break
        else:
            inner["task"] = note
        retry["request"] = inner
    else:
        summary = str(retry.get("context_summary") or "")
        retry["context_summary"] = (summary + "\n\n" + note).strip()
    return retry


def _normalize_item(item: Any, parent_spec: dict[str, Any]) -> dict[str, Any]:
    inherited = {
        key: value
        for key in (
            "task",
            "name",
            "context_summary",
            # G-69: a fan-out shares its brief's context, output format and
            # constraints; an item's own value wins.
            "context",
            "output_format",
            "constraints",
            "output_schema",
            "model",
            "provider",
            "steps",
            "max_steps",
            "max_turns",
            "permissions",
            "capabilities",
            "skill_names",
            "connectors",
            "unrestricted",
            "require_artifacts",
            "retries",
            # H-77: a fan-out's attached files are every child's inputs.
            "inputs",
            "_rl_parent_context",
            # SCI-21: each item carries the same specialist persona prefix.
            "_persona_chars",
            # G-68: and the specialist role that persona belongs to.
            "_role",
        )
        if (value := parent_spec.get(key)) is not None
    }
    if isinstance(item, str):
        return {"request": item, **inherited}
    if isinstance(item, dict):
        # Explicit null == absent == default, on the nested door too: the
        # top-level wire codec already drops None values, so a None inside a
        # fan-out item must inherit rather than clobber the inherited value
        # (or crash the turn-budget parser on a present-but-None steps).
        item = {key: value for key, value in item.items() if value is not None}
        if "prompt" in item and "request" not in item and "task" not in item:
            # `prompt` is the third spelling of an item's ask (the Host service
            # decorates it like `request` and `task`). Spread into the child
            # as is, no reader of the child's spec saw it: the child was told
            # "(no task provided)" and had no name. It is the item's task.
            item["task"] = item.pop("prompt")
        normalized = dict(inherited)
        normalized.update(item)
        # `update` lets a child REPLACE what it inherited, which for a resource
        # allowlist means delegating is the way out of it: a child restricted
        # to one Skill could name three and get three. Narrow instead, so the
        # child's own list can only ever be a subset of its parent's. `None`
        # on either side inherits the other, which is what the tri-state means.
        from openai4s.host import resource_allowlist

        for key in ("skill_names", "connectors"):
            if key in inherited or key in item:
                narrowed = resource_allowlist.narrow(inherited.get(key), item.get(key))
                if narrowed is None:
                    normalized.pop(key, None)
                else:
                    normalized[key] = sorted(narrowed)
        # The RL parent binding is a dispatcher-owned join key. A fan-out
        # item may narrow execution settings, but it must not replace the
        # parent decision supplied on the enclosing delegation call.
        if "_rl_parent_context" in inherited:
            normalized["_rl_parent_context"] = inherited["_rl_parent_context"]
        return normalized
    raise DelegationError(
        f"delegate: each request item must be str or dict, got {type(item).__name__}"
    )


def _task_headline(spec: Mapping[str, Any], limit: int = 120) -> str:
    """The first sentence of a child's task, bounded: what the user calls it."""
    request = spec.get("request")
    if isinstance(request, dict):
        request = request.get("request") or request.get("task") or request.get("prompt")
    ask = request or spec.get("task")
    # A named specialist's persona is prepended to whichever field carries the
    # ask (`host.delegation._with_persona`, or `task` for a brief or a
    # `{"task": ...}` item); the user asked for what follows it. A shared
    # brief's `task` beside a request is not decorated, hence the opener test.
    persona = spec.get("_persona_chars")
    if (
        isinstance(ask, str)
        and type(persona) is int
        and 0 < persona < len(ask)
        and ask.startswith(PERSONA_OPENER)
    ):
        ask = ask[persona:]
    text = " ".join(str(ask or "").split())
    if not text:
        return ""
    end = re.search(r"[.!?。！？](?:\s|$)", text)
    if end is not None and end.start() > 0:
        text = text[: end.start() + 1]
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


#: G-69: the fixed headings a structured brief reaches the child under.
BRIEF_HEADINGS = (
    ("context", "## Prior context"),
    ("task", "## Current task"),
    ("output_format", "## Output format"),
    ("constraints", "## Constraints"),
)


def _brief_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "\n".join(
            f"- {str(item).strip()}" for item in value if str(item).strip()
        )
    return str(value or "").strip()


def _structured_brief(spec: Mapping[str, Any]) -> str | None:
    """The child's first message under fixed headings, or None for a free-text spec.

    A spec is structured when it names any of ``context``, ``output_format``
    or ``constraints``. Its task is ``task`` (or the free-text ``request``);
    ``context_summary`` joins the prior context; a specialist persona the
    Host service prepended to the task opens the message, above the headings.
    """
    if not any(spec.get(key) for key in ("context", "output_format", "constraints")):
        return None
    sections: dict[str, str] = {
        "context": "\n\n".join(
            part
            for part in (
                _brief_text(spec.get("context")),
                _brief_text(spec.get("context_summary")),
            )
            if part
        ),
        "output_format": _brief_text(spec.get("output_format")),
        "constraints": _brief_text(spec.get("constraints")),
    }
    task = spec.get("task")
    request = spec.get("request")
    if isinstance(request, Mapping):
        request = request.get("task") or request.get("prompt") or request.get("request")
    task_text = _brief_text(task) or _brief_text(
        request if isinstance(request, str) else ""
    )
    if (
        task
        and isinstance(request, str)
        and request.strip()
        and request.strip() != task_text
    ):
        task_text = task_text + "\n\n" + request.strip()
    persona = ""
    persona_chars = spec.get("_persona_chars")
    if (
        type(persona_chars) is int
        and 0 < persona_chars < len(task_text)
        and task_text.startswith(PERSONA_OPENER)
    ):
        persona, task_text = task_text[:persona_chars], task_text[persona_chars:]
    sections["task"] = task_text.strip() or "(no task provided)"
    body = "\n\n".join(
        f"{heading}\n{sections[key]}"
        for key, heading in BRIEF_HEADINGS
        if sections[key]
    )
    return (persona + body).strip()


#: G-70: how much of the working directory a child's first message lists.
MANIFEST_MAX_ENTRIES = 40
MANIFEST_MAX_DEPTH = 3
#: Entries looked at before the listing stops counting.
MANIFEST_SCAN_LIMIT = 2000
_MANIFEST_SKIP_DIRS = frozenset(
    {"__pycache__", ".ipynb_checkpoints", "node_modules", ".venv"}
)


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def workspace_manifest(directory: str | os.PathLike[str] | None) -> str:
    """A capped listing of a child's working directory for its first message.

    A recorded child spent its first turns reading `.` and then a file it had
    not produced yet, and was stopped by the no-progress circuit. The listing
    says what exists (relative paths and sizes; hidden and cache directories
    skipped; at most ``MANIFEST_MAX_ENTRIES``) and, when nothing does, that
    the directory is empty. ``""`` when there is no directory to describe.
    """
    if directory is None:
        return ""
    root = Path(directory)
    if not root.is_dir():
        return ""
    entries: list[tuple[str, int]] = []
    seen = 0
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack and seen <= MANIFEST_SCAN_LIMIT:
        current, depth = stack.pop()
        try:
            children = sorted(os.scandir(current), key=lambda item: item.name)
        except OSError:
            continue
        for item in children:
            if item.name.startswith(".") or item.name in _MANIFEST_SKIP_DIRS:
                continue
            seen += 1
            if seen > MANIFEST_SCAN_LIMIT:
                break
            try:
                if item.is_dir(follow_symlinks=False):
                    if depth + 1 < MANIFEST_MAX_DEPTH:
                        stack.append((Path(item.path), depth + 1))
                    continue
                if not item.is_file(follow_symlinks=False):
                    continue
                size = item.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            entries.append((Path(item.path).relative_to(root).as_posix(), size))
    if not entries:
        return (
            "\n\n## Working directory\n"
            "The working directory is empty: no inputs and no earlier outputs. "
            "Create what you need by running code; do not try to read files "
            "that do not exist yet."
        )
    entries.sort()
    shown = entries[:MANIFEST_MAX_ENTRIES]
    more = len(entries) - len(shown)
    lines = [f"- {path} ({_human_size(size)})" for path, size in shown]
    if more > 0 or seen > MANIFEST_SCAN_LIMIT:
        lines.append(f"- … and more not listed ({max(more, 1)}+ files)")
    return (
        "\n\n## Working directory\n"
        "Files already here (paths relative to the working directory). Anything "
        "not listed does not exist until you or a cell write it, so do not "
        "read an output before you have produced it:\n" + "\n".join(lines)
    )


def _input_report(
    spec: Mapping[str, Any], workspace: str | Path | None, output: Any
) -> dict[str, Any]:
    """H-77: the attached files re-hashed where the child ran, and what it
    declared. Empty for a child given no inputs, so its envelope is as before."""
    attached = spec.get("_inputs")
    if not isinstance(attached, list) or not attached:
        return {}
    return {
        "inputs": check_inputs(attached, workspace),
        "deviations": declared_deviations(output),
    }


def _with_inputs_check(results: list[Any]) -> list[Any]:
    """H-77: stamp the call's cross-child input comparison on each envelope
    that carries an input check, so the parent reads the verdict directly."""
    check = compare_inputs(results)
    if check is None:
        return results
    return [
        (
            {**result, "inputs_check": check}
            if isinstance(result, dict) and result.get("inputs")
            else result
        )
        for result in results
    ]


#: R1-RUN-9: how long a sub-agent's end waits for each background job it
#: stops: the Stop's SIGINT, then its exact kill at 5 s, plus a margin.
_CHILD_BACKGROUND_STOP_WAIT_S = 7.0


def _stop_child_background(agent: Any) -> list[str]:
    """R1-RUN-9: stop the background jobs a sub-agent leaves running; their ids.

    The child's dispatcher holds them, and it ends with the child: nothing
    could wait for, read or stop them afterwards, and they ran on to their
    end. Each gets the Stop a person's Stop gives (``stop_requested``,
    SIGINT, then the exact kill), and the child's end waits for them,
    bounded, so its result is not published while they still run. Only this
    child's own executor is touched; the parent's jobs are in another.
    """
    dispatcher = getattr(agent, "dispatcher", None)
    executor = getattr(dispatcher, "_bg_executor", None)
    if executor is None:
        return []
    try:
        running = [
            str(job["exec_id"])
            for job in executor.list_jobs()
            if job.get("status") == "running"
        ]
    except Exception:  # noqa: BLE001 - the child's result still stands
        return []
    stopped: list[str] = []
    for exec_id in running:
        try:
            if executor.stop(exec_id).get("ok"):
                stopped.append(exec_id)
        except Exception:  # noqa: BLE001 - one job never blocks the others
            pass
    for exec_id in stopped:
        try:
            executor.wait(exec_id, _CHILD_BACKGROUND_STOP_WAIT_S)
        except Exception:  # noqa: BLE001 - the stop is already under way
            pass
    return stopped


def _leave_sandboxes_to_session(agent: Any) -> None:
    """Say that nobody uses what the sub-agent has rented and not released.

    Until then the session's own agent leaves it alone when it closes a handle.
    """
    compute = getattr(getattr(agent, "dispatcher", None), "_compute", None)
    if compute is not None:
        compute.retire()


def _background_stopped_field(stopped: list[str]) -> dict[str, Any]:
    """The child result's ``background_stopped`` -- the cancel route's word."""
    return {"background_stopped": list(stopped)} if stopped else {}


def _spec_to_task(spec: dict[str, Any]) -> str:
    task = _spec_to_task_text(spec)
    # Item 12: the fields the parent asked for, and how to hand them back.
    fields = output_fields_brief(spec.get("output_schema"))
    if fields:
        task = task + "\n\n" + fields
    attached = spec.get("_inputs")
    if isinstance(attached, list) and attached:
        # H-77: the attached files, by hash, and the rule for using them.
        task = task + "\n\n" + inputs_brief(attached)
    return task


def _spec_to_task_text(spec: dict[str, Any]) -> str:
    structured = _structured_brief(spec)
    if structured is not None:
        return structured
    parts: list[str] = []
    if spec.get("task"):
        parts.append(str(spec["task"]))
    request = spec.get("request")
    if isinstance(request, str):
        parts.append(request)
    elif isinstance(request, dict):
        if request.get("task"):
            parts.append(str(request["task"]))
        elif request.get("prompt"):
            parts.append(str(request["prompt"]))
        else:
            parts.append(str(request))
    if spec.get("context_summary"):
        parts.append(f"\nContext from the parent agent:\n{spec['context_summary']}")
    return "\n".join(part for part in parts if part).strip() or "(no task provided)"


def _apply_parent_execution_ceiling(
    spec: Mapping[str, Any], parent_spec: Mapping[str, Any]
) -> dict[str, Any]:
    """Prevent a nested child from widening its parent's authority."""

    merged = dict(spec)
    parent_policy = child_execution_policy(parent_spec)
    child_policy = child_execution_policy(merged)
    if parent_policy.restricted:
        if merged.get("unrestricted") is True:
            raise DelegationError(
                "nested child cannot widen a restricted parent capability policy"
            )
        if "capabilities" not in merged:
            merged["capabilities"] = sorted(parent_policy.allowed)
        else:
            denied = sorted(
                capability
                for capability in child_policy.allowed
                if not parent_policy.permits_capability(capability)
            )
            if denied:
                raise DelegationError(
                    "nested child capabilities exceed parent policy: "
                    + ", ".join(denied)
                )
        merged["unrestricted"] = False

    severity = {"allow": 0, "ask": 1, "deny": 2}
    combined = dict(parent_policy.permissions)
    for key, decision in child_policy.permissions.items():
        parent_decision = parent_policy.decision(key)
        if (
            parent_decision is not None
            and severity[parent_decision] > severity[decision]
        ):
            decision = parent_decision
        combined[key] = decision
    if combined:
        merged["permissions"] = combined

    # Resource allowlists are narrowed here too, not only in `_normalize_item`.
    # The two narrow against different things and only this one bounds a
    # grandchild: `_normalize_item` narrows an item against the *delegate()
    # call's own kwargs*, while this runs on the nested path and narrows
    # against the parent CHILD's spec. Without it, a child restricted to one
    # Skill or connector could delegate a grandchild that named three and get
    # three — the same widening the `_normalize_item` fix closed, one level
    # further down.
    from openai4s.host import resource_allowlist

    for key in ("skill_names", "connectors"):
        if key in merged or key in parent_spec:
            narrowed = resource_allowlist.narrow(parent_spec.get(key), merged.get(key))
            if narrowed is None:
                merged.pop(key, None)
            else:
                merged[key] = sorted(narrowed)
    return merged


def _apply_trusted_capture_ceiling(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Forbid asynchronous child kernels that outlive capture ownership."""

    merged = dict(spec)
    permissions = dict(child_execution_policy(merged).permissions)
    # This is a mandatory Stage 1 provenance ceiling, not a caller preference.
    # It is applied after nested-policy merging so neither an unrestricted
    # child nor an explicit allow can widen it back open.
    permissions["background"] = "deny"
    merged["permissions"] = permissions
    return merged


def _with_default_model(
    spec: dict[str, Any], default_model: Callable[[], Any] | None
) -> dict[str, Any]:
    """G-51: the sub-agent model the session (or instance) chose, for a spec
    that names no model or provider. It goes through the same
    ``child_llm_config`` checks as a model the spec named itself."""

    if default_model is None or "model" in spec or "provider" in spec:
        return spec
    try:
        chosen = default_model()
    except Exception:  # noqa: BLE001 - an unreadable setting keeps the parent's
        return spec
    if not chosen:
        return spec
    return {**spec, "model": chosen}


def _child_config(
    cfg: Config,
    spec: Mapping[str, Any],
    destination_credential: CredentialResolver | None = None,
) -> Config:
    """The child's configuration, never mutating the parent's.

    Model/provider overrides apply, and the credential follows the endpoint
    rather than the parent: see :func:`openai4s.agent.child_model.child_llm_config`.
    """

    child = dataclasses.replace(cfg)
    try:
        child.llm = child_llm_config(cfg.llm, spec, destination_credential)
    except ChildModelError as error:
        raise DelegationError(str(error)) from error
    return child


def _child_turn_budget(
    spec: Mapping[str, Any], configured: int | None, default: int
) -> int:
    for key in ("max_turns", "max_steps", "steps"):
        if key not in spec:
            continue
        value = spec.get(key)
        if isinstance(value, bool) or value is None:
            raise DelegationError(f"{key} must be a positive integer")
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise DelegationError(f"{key} must be a positive integer") from None
        if parsed <= 0:
            raise DelegationError(f"{key} must be a positive integer")
        return parsed
    for value in (configured, default):
        if value is not None and not isinstance(value, bool) and int(value) > 0:
            return int(value)
    return max(1, int(default))


def _public_overrides(spec: Mapping[str, Any]) -> dict[str, Any]:
    overrides = {
        key: spec[key]
        for key in (
            "model",
            "provider",
            "steps",
            "max_steps",
            "max_turns",
            "permissions",
            "capabilities",
            "skill_names",
            "connectors",
            "unrestricted",
            "require_artifacts",
            "retries",
        )
        if key in spec
    }
    model = overrides.get("model")
    if isinstance(model, Mapping):
        overrides["model"] = {
            key: model[key]
            for key in (
                "provider",
                "model",
                "base_url",
                "max_tokens",
                "temperature",
                "timeout_s",
            )
            if key in model
        }
    return overrides


__all__ = [
    "DelegationBudget",
    "DelegationConflictError",
    "DelegationError",
    "DelegationRunner",
    "FANOUT_CAP",
    "MAX_DEPTH",
    "SESSION_CAP",
]
