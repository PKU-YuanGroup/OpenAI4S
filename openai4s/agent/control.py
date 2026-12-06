"""Shared execution rules for provider-native control-tool batches."""

from __future__ import annotations

import posixpath
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Mapping

from openai4s.observability import carry_context
from openai4s.tools import (
    MAX_TOOL_CALLS_PER_TURN,
    finalize_tool_batch,
    get_tool,
    tool_validation_error,
)

from .actions import NativeToolBatch, NativeToolCall
from .models import ExecutionOutcome, attach_interrupted_outcome

ToolInvoker = Callable[[NativeToolCall], tuple[str, bool]]
ToolValidator = Callable[[str, object], str | None]
ToolParallelPolicy = Callable[[NativeToolCall], tuple[bool, tuple[str, ...]] | None]
GroupPreparation = Callable[[], None]

_MAX_PARALLEL_READS = 8


def call_reaches_dispatcher(
    name: Any, catalog: Any = None, arguments: Any = None
) -> bool:
    """Whether a native call would reach the dispatcher at all.

    This is a necessary condition for finalize evidence, never a sufficient
    one. An unknown tool name, or a known tool with invalid arguments, is
    refused *before* the dispatcher — ``execute_tool_call`` reports it and
    nothing runs. Pass ``arguments`` on the legacy text-parsed path, which
    invokes calls without a prior validate, to reject a known tool whose
    arguments would be refused.

    A call that passes this check can still end without executing anything:
    the tool's static precheck, the dispatcher's permission gate, an admission
    refusal, a soft-fail ``{"error": ...}`` result, or a raised dispatch. The
    executors therefore count a call as evidence only when it passes this
    check *and* its dispatch reported ``ok`` — never from this check alone.
    """
    if not isinstance(name, str) or not name:
        return False
    if catalog is None:
        tool = get_tool(name)
    else:
        getter = getattr(catalog, "get", None)
        tool = getter(name) if callable(getter) else None
    if tool is None:
        return False
    if arguments is not None and tool_validation_error(name, arguments, catalog):
        return False
    return True


def _never_cancelled() -> bool:
    return False


class _Interruption:
    """The first ``BaseException`` that stopped a batch, re-raised once closed."""

    def __init__(self) -> None:
        self.error: BaseException | None = None
        self._lock = threading.Lock()

    def record(self, error: BaseException) -> None:
        with self._lock:
            if self.error is None:
                self.error = error


def execute_native_batch(
    batch: NativeToolBatch,
    invoke: ToolInvoker,
    *,
    limit: int = MAX_TOOL_CALLS_PER_TURN,
    cancelled: Callable[[], bool] = _never_cancelled,
    validate: ToolValidator = tool_validation_error,
    parallel_policy: ToolParallelPolicy | None = None,
    max_parallel_reads: int = _MAX_PARALLEL_READS,
    prepare_group: GroupPreparation | None = None,
) -> ExecutionOutcome:
    """Execute a batch and return one canonical result for every declaration.

    Calls remain sequential unless ``parallel_policy`` positively identifies a
    contiguous leading lane as read-only and gives it non-conflicting resource
    keys.  The first mutating/unknown call is a barrier for the rest of the
    batch, which keeps environment/session mutations ordered.  Parallel results
    are always written back by the provider's original ordinal.

    A ``BaseException`` (a Ctrl-C, a ``SystemExit``) is honoured, never
    swallowed: no further call starts, every declaration still gets its
    result, and the exception propagates carrying that outcome
    (``models.interrupted_outcome``) for the Engine to record.
    """
    results: list[tuple[str, bool] | None] = [None] * len(batch.calls)
    interruption = _Interruption()
    try:
        _execute_batch(
            batch,
            invoke,
            results,
            interruption,
            limit=limit,
            cancelled=cancelled,
            validate=validate,
            parallel_policy=parallel_policy,
            max_parallel_reads=max_parallel_reads,
            prepare_group=prepare_group,
        )
    except BaseException as exc:  # noqa: BLE001 - re-raised below, once closed
        interruption.record(exc)

    # A cancellation between preflight and an empty/finished wave must still
    # close every declaration. This is also a defensive totality guard.
    for index, result in enumerate(results):
        if result is None:
            call = batch.calls[index]
            if interruption.error is not None:
                text = _interrupted_text(call, interruption.error, started=False)
            elif cancelled():
                text = _cancelled_text(call)
            else:
                text = f"[Tool error] {call.name or '<unnamed>'}: call was not run"
            results[index] = (text, False)

    parts: list[str] = []
    history: list[dict] = []
    for call, result in zip(batch.calls, results):
        assert result is not None
        text, ok = result
        parts.append(text)
        history.append(
            {
                "role": "tool",
                "tool_call_id": call.id,
                "wire_id": call.wire_id,
                "name": call.name,
                "content": text,
                "is_error": not ok,
            }
        )
    observation = finalize_tool_batch(parts, len(batch.calls), [])
    outcome = ExecutionOutcome(tuple(history), observation=observation)
    if interruption.error is not None:
        raise attach_interrupted_outcome(interruption.error, outcome)
    return outcome


def _execute_batch(
    batch: NativeToolBatch,
    invoke: ToolInvoker,
    results: list[tuple[str, bool] | None],
    interruption: _Interruption,
    *,
    limit: int,
    cancelled: Callable[[], bool],
    validate: ToolValidator,
    parallel_policy: ToolParallelPolicy | None,
    max_parallel_reads: int,
    prepare_group: GroupPreparation | None,
) -> None:
    scheduling: list[tuple[bool, tuple[str, ...]] | None] = [None] * len(batch.calls)
    for index, call in enumerate(batch.calls):
        if index >= limit:
            results[index] = (
                f"[Tool error] {call.name or '<unnamed>'}: call was not run; "
                f"the per-turn limit is {limit}",
                False,
            )
        elif call.parse_error is not None or call.arguments is None:
            detail = call.parse_error or "arguments are not a JSON object"
            results[index] = (
                f"[Tool error] {call.name or '<unnamed>'}: {detail}",
                False,
            )
        else:
            validation_error = validate(call.name, call.arguments)
            if validation_error is not None:
                results[index] = (validation_error, False)
            elif parallel_policy is not None:
                try:
                    scheduling[index] = parallel_policy(call)
                except Exception:  # noqa: BLE001 - metadata failure is a barrier
                    scheduling[index] = None

    # Parallelism is deliberately limited to the prefix before the first
    # mutating or unclassified call. A mutating tool can change environment,
    # permissions, catalogs, or dispatcher state needed by every later call.
    cursor = 0
    while cursor < len(batch.calls):
        if results[cursor] is not None:
            cursor += 1
            continue
        policy = scheduling[cursor]
        if policy is None or not policy[0]:
            break
        cursor += 1
    parallel_indices = [
        index
        for index in range(cursor)
        if results[index] is None
        and scheduling[index] is not None
        and scheduling[index][0]
    ]
    _execute_read_only_waves(
        parallel_indices,
        batch.calls,
        scheduling,
        results,
        invoke,
        cancelled,
        interruption,
        max_workers=max_parallel_reads,
        prepare_group=prepare_group,
    )

    # Everything after the safety barrier is strictly ordered. Preflight
    # failures remain in place and do not suppress canonical results later.
    for index in range(cursor, len(batch.calls)):
        if results[index] is not None:
            continue
        call = batch.calls[index]
        if interruption.error is not None:
            return
        if cancelled():
            results[index] = (_cancelled_text(call), False)
        elif (preparation_error := _prepare_error(prepare_group)) is not None:
            results[index] = (
                f"[Tool error] {call.name or '<unnamed>'}: {preparation_error}",
                False,
            )
        else:
            results[index] = _safe_invoke(call, invoke, interruption)


def tool_parallel_policy(
    call: NativeToolCall,
    catalog: Any = None,
    metadata_resolver: Callable[[str], Mapping[str, Any]] | None = None,
) -> tuple[bool, tuple[str, ...]] | None:
    """Resolve class-declared scheduling metadata for one native call."""

    resolver = get_tool if catalog is None else getattr(catalog, "get", None)
    if not callable(resolver):
        return None
    tool = resolver(call.name)
    if tool is None:
        return None
    metadata = metadata_resolver(call.name) if metadata_resolver is not None else {}
    read_only = (
        bool(metadata["read_only"]) if "read_only" in metadata else bool(tool.read_only)
    )
    return read_only, tuple(tool.resource_keys(call.arguments or {}))


def _execute_read_only_waves(
    indices: list[int],
    calls: tuple[NativeToolCall, ...],
    scheduling: list[tuple[bool, tuple[str, ...]] | None],
    results: list[tuple[str, bool] | None],
    invoke: ToolInvoker,
    cancelled: Callable[[], bool],
    interruption: _Interruption,
    *,
    max_workers: int,
    prepare_group: GroupPreparation | None,
) -> None:
    remaining = list(indices)
    worker_limit = max(1, int(max_workers))
    while remaining:
        if interruption.error is not None:
            return
        if cancelled():
            for index in remaining:
                results[index] = (_cancelled_text(calls[index]), False)
            return
        wave: list[int] = []
        deferred: list[int] = []
        occupied: list[tuple[str, ...]] = []
        for index in remaining:
            policy = scheduling[index]
            keys = policy[1] if policy is not None else ()
            if any(_resources_conflict(keys, prior) for prior in occupied):
                deferred.append(index)
                continue
            wave.append(index)
            occupied.append(keys)
        preparation_error = _prepare_error(prepare_group)
        if preparation_error is not None:
            for index in wave:
                call = calls[index]
                results[index] = (
                    f"[Tool error] {call.name or '<unnamed>'}: " f"{preparation_error}",
                    False,
                )
            remaining = deferred
            continue
        if len(wave) == 1:
            index = wave[0]
            results[index] = _safe_invoke(calls[index], invoke, interruption)
        else:
            with ThreadPoolExecutor(
                max_workers=min(worker_limit, len(wave)),
                thread_name_prefix="openai4s-tool-read",
            ) as pool:
                # One wrapper *per call*: a pool thread starts with an empty
                # context, so the execution principal and correlation id set
                # for this turn were gone inside a parallel wave -- in team
                # mode `frames` batched with another read failed with
                # `PrincipalRequired`, and alone (run on this thread) it worked.
                futures = {
                    index: pool.submit(
                        carry_context(_safe_invoke), calls[index], invoke, interruption
                    )
                    for index in wave
                }
                # Resolve in provider order even when physical completion order
                # differs, preserving a stable assistant/tool history group.
                try:
                    for index in wave:
                        results[index] = futures[index].result()
                except BaseException as exc:  # noqa: BLE001 - a Ctrl-C on this wait
                    interruption.record(exc)
                    for future in futures.values():
                        future.cancel()
            # The pool has joined: a call that finished keeps its answer.
            for index in wave:
                future = futures[index]
                if results[index] is None and future.done() and not future.cancelled():
                    results[index] = future.result()
        remaining = deferred


def _safe_invoke(
    call: NativeToolCall,
    invoke: ToolInvoker,
    interruption: _Interruption,
) -> tuple[str, bool]:
    try:
        return invoke(call)
    except Exception as exc:  # noqa: BLE001 — close every protocol call
        try:
            detail = str(exc)
        except Exception:  # noqa: BLE001
            detail = type(exc).__name__
        return f"[Tool error] {call.name or '<unnamed>'}: {detail}", False
    except BaseException as exc:  # noqa: BLE001 - answered, then re-raised
        interruption.record(exc)
        return _interrupted_text(call, exc, started=True), False


def _prepare_error(prepare_group: GroupPreparation | None) -> str | None:
    if prepare_group is None:
        return None
    try:
        prepare_group()
        return None
    except Exception as exc:  # noqa: BLE001 - close every protocol call
        try:
            detail = str(exc)
        except Exception:  # noqa: BLE001
            detail = type(exc).__name__
        return f"batch preparation failed: {detail}"


def _interrupted_text(
    call: NativeToolCall, error: BaseException, *, started: bool
) -> str:
    when = "while it ran" if started else "before execution"
    return (
        f"[Tool error] {call.name or '<unnamed>'}: "
        f"run was interrupted ({type(error).__name__}) {when}"
    )


def _cancelled_text(call: NativeToolCall) -> str:
    return (
        f"[Tool error] {call.name or '<unnamed>'}: "
        "run was cancelled before execution"
    )


def _resources_conflict(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if not left or not right:
        # Missing resource identity is not proof of independence.
        return True
    for first in left:
        first_namespace, _, first_target = first.partition(":")
        for second in right:
            second_namespace, _, second_target = second.partition(":")
            if first_namespace != second_namespace:
                continue
            if first_target in {"", "*"} or second_target in {"", "*"}:
                return True
            if first == second:
                return True
            if first_namespace == "workspace" and _workspace_paths_overlap(
                first_target, second_target
            ):
                return True
    return False


def _workspace_paths_overlap(first: str, second: str) -> bool:
    """Whether one workspace target is the other or an ancestor of it.

    Compared after lexical normalisation (no filesystem access), so ``a/``,
    ``./a`` and ``a//`` are the directory ``a``. The root, anything above it,
    and an absolute path beside a relative one (the root is unknown here)
    are not proof of independence.
    """
    paths = []
    for target in (first, second):
        path = posixpath.normpath(target)
        if path.startswith("//"):  # POSIX keeps a leading "//"; it is "/"
            path = "/" + path.lstrip("/")
        if all(part in {".", ".."} for part in path.split("/")):
            return True
        paths.append(path)
    left, right = paths
    if left.startswith("/") != right.startswith("/"):
        return True
    return (
        left == right
        or left.startswith(right.rstrip("/") + "/")
        or right.startswith(left.rstrip("/") + "/")
    )


__all__ = [
    "ToolInvoker",
    "ToolParallelPolicy",
    "GroupPreparation",
    "call_reaches_dispatcher",
    "execute_native_batch",
    "tool_parallel_policy",
]
