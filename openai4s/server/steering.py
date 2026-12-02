"""G-48: hand a queued message to the running turn at its next step.

The owner's composer rules stay: Send queues, Stop is separate, and the queue
strip keeps "Stop and send now". This adds a third action on a queued message,
"Insert at next step". It does not stop anything: the queued item is marked
(``POST /frames/{id}/execution-queue/{execution_id}/steer``,
``steering_routes.py``) and the running
Web turn takes it at its next model-call boundary, after the tool batch or
Cell it is executing has been answered.

At that boundary the message leaves the FIFO (its ticket is cancelled with
``STEERED_REASON``), is stored as a user row of the transcript, is recorded in
the Action Ledger as a ``user`` group, and is appended to the provider history
behind the last tool result or observation. The ledger group is what keeps
resume and branch fork honest: ``reduce_action_groups`` rebuilds the same
history the live turn sent, in the same position. A user message after the
results of a tool batch is a legal request on every wire (OpenAI Chat and
Responses, Anthropic Messages, Gemini); a user message between a call and its
result is not, which is why delivery waits for the boundary.

What it never does:

* answer a pending approval, ``ask_user`` question or plan review. Delivery
  happens only on the turn's own thread, between model calls; a turn blocked
  on a question or approval delivers nothing until that gate resolves through
  its own route.
* lose a message. A turn that ends before another boundary (a final answer, a
  Stop, a failure) leaves the marked item in the queue, and it runs as the
  ordinary follow-up it was.
* steer a plan turn, a held queue, or a message that carries attachments,
  pinned comments, plan mode or an explicit task mode. Those are refused when
  the user asks, with a reason, and stay ordinary follow-ups.

The CLI has no queue and no second input channel, so ``openai4s run`` keeps
its one-request run; :class:`SteeringContextPolicy` is provider-neutral, but
only the Web composition wires an inbox to it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from openai4s.server.errors import GatewayError

#: The cancel reason a steered ticket ends with. Its queued item did not fail
#: and was not dropped: it was delivered to the running turn.
STEERED_REASON = "delivered to the running turn"

#: What the model reads ahead of the user's words. It says where the text came
#: from and that it answers nothing pending, so a model waiting on its own
#: question does not take it as the answer.
STEERING_PREAMBLE = (
    "[The user sent this while you were working. It reaches you at this step; "
    "take it into account from now on. It does not answer any question or "
    "approval that is still pending.]"
)


def steerable_submission(
    *,
    plan: bool = False,
    annos: Sequence[Any] | None = None,
    attachments: Sequence[Any] | None = None,
    task_mode: str | None = None,
) -> bool:
    """Whether a message, as submitted, may later be inserted mid-turn.

    Plain text (with ``@`` references) may. Attachments and pinned comments
    are built into the turn's first user message, and plan mode and an
    explicit task mode change how the whole turn runs, so those stay ordinary
    follow-ups.
    """

    return not (
        plan
        or annos
        or attachments
        or (task_mode is not None and str(task_mode).strip())
    )


def _queued_item(snapshot: Mapping[str, Any], execution_id: str) -> dict | None:
    for item in snapshot.get("queue") or ():
        if str(item.get("execution_id") or "") == execution_id:
            return dict(item)
    return None


def require_running_turn(runner: Any, root_frame_id: str) -> dict:
    """The queue snapshot, when an agent turn that takes steering is running.

    ``409 no_running_turn`` when nothing (or only a user cell) runs, and
    ``409 steer_unavailable_plan`` while a plan is being drafted.
    """

    snapshot: dict = runner.executions.snapshot(root_frame_id)
    owner = snapshot.get("owner") or {}
    if str((owner.get("owner") or {}).get("kind") or "") != "agent":
        raise GatewayError(
            409,
            "no agent turn is running in this session; the message will run "
            "as the next turn",
            "no_running_turn",
        )
    state = runner._existing_state(root_frame_id)  # noqa: SLF001 - same package
    if state is not None and getattr(state, "plan", False):
        raise GatewayError(
            409,
            "the running turn is drafting a plan; the message will run after it",
            "steer_unavailable_plan",
        )
    return snapshot


def request_steer(runner: Any, root_frame_id: str, execution_id: str) -> dict:
    """Mark one queued message for delivery at the running turn's next step."""

    snapshot = require_running_turn(runner, root_frame_id)
    state = runner._existing_state(root_frame_id)  # noqa: SLF001 - same package
    item = _queued_item(snapshot, execution_id)
    identity = (item or {}).get("owner") or {}
    if item is None or str(identity.get("kind") or "") != "agent":
        raise GatewayError(404, "no queued message has that execution id", "not_queued")
    if item.get("held"):
        raise GatewayError(
            409,
            "the queue is on hold after a failed turn; run or drop it first",
            "queue_held",
        )
    metadata = item.get("metadata") or {}
    if metadata.get("steerable") is False:
        raise GatewayError(
            409,
            "a message with attachments, pinned comments, plan mode or a task "
            "mode runs as its own turn",
            "steer_not_supported",
        )
    if (
        state is not None
        and item.get("branch_id")
        and (str(item.get("branch_id")) != str(getattr(state, "branch_id", "") or ""))
    ):
        raise GatewayError(
            409,
            "the message was queued on another branch",
            "steer_branch_mismatch",
        )
    if not runner.executions.annotate_queued(
        root_frame_id,
        execution_id=execution_id,
        owner=str(identity.get("kind") or ""),
        owner_id=str(identity.get("id") or ""),
        metadata={"steer": True},
    ):
        raise GatewayError(404, "no queued message has that execution id", "not_queued")
    return {
        "ok": True,
        "frame_id": root_frame_id,
        "execution_id": execution_id,
        "steer": True,
    }


def model_text(text: str) -> str:
    """The provider-history content of one delivered message."""

    return STEERING_PREAMBLE + "\n\n" + str(text or "").strip()


def claim_steering(
    runner: Any,
    st: Any,
    *,
    action_ledger: Any,
    emit: Callable[[dict], None],
) -> list[dict[str, Any]]:
    """Take every marked queued message of this session, in queue order.

    Runs on the turn's own thread at a model-call boundary. Each message is
    taken only if its exact ticket is still queued (``cancel`` is the claim):
    a message the user dropped or edited a moment earlier is not delivered.
    Returns the user messages to append to the provider history.
    """

    root_frame_id = str(st.root_frame_id)
    snapshot = runner.executions.snapshot(root_frame_id)
    branch_id = str(getattr(st, "branch_id", "") or "")
    delivered: list[dict[str, Any]] = []
    for item in snapshot.get("queue") or ():
        metadata = item.get("metadata") or {}
        identity = item.get("owner") or {}
        if not metadata.get("steer") or item.get("held"):
            continue
        if str(identity.get("kind") or "") != "agent":
            continue
        if item.get("branch_id") and str(item["branch_id"]) != branch_id:
            continue
        execution_id = str(item.get("execution_id") or "")
        job = runner._jobs.get(str(identity.get("id") or ""))  # noqa: SLF001
        text = str(getattr(job, "steer_text", "") or "") if job is not None else ""
        if not execution_id or not text.strip():
            continue
        # Set before the cancel: the job's thread wakes on it and reports
        # "steered", not "cancelled".
        job.steered = True
        result = runner.executions.cancel(
            root_frame_id,
            execution_id=execution_id,
            owner=str(identity.get("kind") or ""),
            owner_id=str(identity.get("id") or ""),
            reason=STEERED_REASON,
        )
        if not result.get("ok"):
            job.steered = False
            continue
        delivered.append(
            _deliver(
                runner,
                st,
                job=job,
                text=text,
                execution_id=execution_id,
                action_ledger=action_ledger,
                emit=emit,
            )
        )
    return delivered


def _deliver(
    runner: Any,
    st: Any,
    *,
    job: Any,
    text: str,
    execution_id: str,
    action_ledger: Any,
    emit: Callable[[dict], None],
) -> dict[str, Any]:
    root_frame_id = str(st.root_frame_id)
    resolved, refs = text, []
    try:
        resolved, refs = runner._resolve_mentions(  # noqa: SLF001
            st, text, getattr(job, "steer_mentions", None) or None
        )
    except Exception:  # noqa: BLE001 - an unresolvable reference keeps the words
        resolved, refs = text, []
    metadata: dict[str, Any] = {"steering": True}
    if refs:
        metadata["artifact_refs"] = refs
    stored = runner.store.add_message(
        root_frame_id=root_frame_id,
        branch_id=getattr(st, "branch_id", None),
        role="user",
        content=text,
        frame_id=root_frame_id,
        metadata=metadata,
    )
    message = {"role": "user", "content": model_text(resolved)}
    if action_ledger is not None:
        action_ledger.append_user(message)
    created = stored.get("created_at")
    emit(
        {
            "type": "user_message",
            "frame_id": root_frame_id,
            "message_id": stored.get("message_id"),
            "role": "user",
            "content": text,
            "created_at": _iso(created),
            "request_id": getattr(job, "request_id", "") or "",
            "execution_id": execution_id,
            "steering": True,
        }
    )
    emit(
        {
            "type": "steering_delivered",
            "frame_id": root_frame_id,
            "execution_id": execution_id,
            "message_id": stored.get("message_id"),
        }
    )
    return message


def _iso(ms: Any) -> str | None:
    """``created_at`` milliseconds as the gateway's ``user_message`` spells it."""

    if not isinstance(ms, (int, float)) or isinstance(ms, bool):
        return None
    try:
        stamp = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SteeringContextPolicy:
    """Append delivered steering messages, then prepare context as before.

    ``take`` is called once per model decision, before the wrapped policy
    (compaction) sees the history, so a delivered message is priced and kept
    like any other user message.
    """

    def __init__(
        self,
        base: Any,
        take: Callable[[Any], Sequence[Mapping[str, Any]]],
    ) -> None:
        self.base = base
        self.take = take

    def prepare(self, state: Any) -> Sequence[Mapping[str, Any]]:
        for message in self.take(state) or ():
            state.messages.append(dict(message))
        prepared: Sequence[Mapping[str, Any]] = self.base.prepare(state)
        return prepared

    def __getattr__(self, name: str) -> Any:
        # The wrapped policy's other seams (``bind_runtime``, breaker state)
        # stay reachable for callers that read them.
        return getattr(self.base, name)


__all__ = [
    "STEERED_REASON",
    "STEERING_PREAMBLE",
    "SteeringContextPolicy",
    "claim_steering",
    "model_text",
    "request_steer",
    "steerable_submission",
]
