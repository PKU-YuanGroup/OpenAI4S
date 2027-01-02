"""Explicit hard/soft budget accounting for rollout allocations.

The ledger separates an estimated reservation from measured consumption.  A
hard limit rejects a reservation before provider work starts; a soft limit
records the reservation and lets the caller continue.  Once a provider
receipt is bound, an allocation cannot be released optimistically.  Unknown
terminal state keeps its reservation until an explicit reconciliation supplies
actual usage.

This is an in-process provider-neutral boundary.  A durable Store-backed
allocation ledger can persist the same records later without changing the
semantics exposed here.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal, Mapping

if TYPE_CHECKING:
    from .models import Trajectory

BudgetMode = Literal["hard", "soft"]
BudgetReservationState = Literal["reserved", "committed", "released", "unknown"]


def _text(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _amount(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number >= 0")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{name} must be a finite number >= 0")
    return result


def _amounts(name: str, values: Mapping[str, Any]) -> dict[str, float]:
    if not isinstance(values, Mapping):
        raise TypeError(f"{name} must be a mapping")
    result: dict[str, float] = {}
    for key, value in values.items():
        result[_text(f"{name} key", str(key))] = _amount(f"{name}[{key}]", value)
    return result


def _decimal(value: float) -> Fraction:
    """An amount as the exact decimal its shortest repr writes (0.1 is 1/10).

    The ledger's one arithmetic: admission, accumulated usage and the
    reported remainder are all summed in these exact values. Binary float
    sums drift (0.1 + 3 * 0.1 is the float 0.4, 4e-17 short), and so does a
    ``Decimal`` context, which rounds a sum to 28 digits.
    """
    return Fraction(repr(float(value)))


def _exact_totals(
    used: Mapping[str, float],
    reserved: Mapping[str, float],
    reservations: Iterable[BudgetReservation],
) -> tuple[dict[str, Fraction], dict[str, Fraction]]:
    """Exact used and outstanding totals, summed from the ledger's records.

    ``used`` and ``reserved`` are kept (and stored) as floats, each the
    float nearest its exact sum; committed actuals and outstanding
    estimates give back that exact sum. A stored total they do not account
    for (usage loaded without its reservations) is taken as stored.
    """
    sums: tuple[dict[str, Fraction], dict[str, Fraction]] = ({}, {})
    for item in reservations:
        if item.state == "committed":
            target, values = sums[0], item.actual
        elif item.state in {"reserved", "unknown"}:
            target, values = sums[1], item.estimated
        else:
            continue
        for name, value in values.items():
            target[name] = target.get(name, Fraction(0)) + _decimal(value)
    exact: tuple[dict[str, Fraction], dict[str, Fraction]] = ({}, {})
    for stored, summed, result in zip((used, reserved), sums, exact):
        for name in set(stored) | set(summed):
            total = summed.get(name, Fraction(0))
            value = stored.get(name, 0.0)
            result[name] = total if float(total) == value else _decimal(value)
    return exact


def _remaining(limit: float, used: Fraction, reserved: Fraction) -> float:
    """The largest float ``reserve`` would admit against the exact remainder.

    The nearest float can round up past the exact remainder; the float one
    step below it is then under it, so ``v <= remaining`` agrees with
    admission for every float ``v``.
    """
    exact = _decimal(limit) - used - reserved
    if exact <= 0:
        return 0.0
    result = float(exact)
    if _decimal(result) > exact:
        result = math.nextafter(result, 0.0)
    return result


@dataclass(frozen=True)
class BudgetReservation:
    allocation_id: str
    estimated: Mapping[str, float]
    reserved_at: int
    provider_receipt: str | None = None
    state: BudgetReservationState = "reserved"
    actual: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text("allocation_id", self.allocation_id)
        if isinstance(self.reserved_at, bool) or not isinstance(self.reserved_at, int):
            raise ValueError("reserved_at must be an integer")
        if self.reserved_at < 0:
            raise ValueError("reserved_at must be >= 0")
        if self.provider_receipt is not None:
            _text("provider_receipt", self.provider_receipt)
        if self.state not in {"reserved", "committed", "released", "unknown"}:
            raise ValueError("unsupported budget reservation state")
        object.__setattr__(self, "estimated", _amounts("estimated", self.estimated))
        object.__setattr__(self, "actual", _amounts("actual", self.actual))

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "estimated": dict(self.estimated),
            "reserved_at": self.reserved_at,
            "provider_receipt": self.provider_receipt,
            "state": self.state,
            "actual": dict(self.actual),
        }


@dataclass(frozen=True)
class BudgetState:
    limits: Mapping[str, float | None]
    modes: Mapping[str, BudgetMode]
    used: Mapping[str, float]
    reserved: Mapping[str, float]
    reservations: tuple[BudgetReservation, ...]

    def __post_init__(self) -> None:
        normalized_limits: dict[str, float | None] = {}
        for key, limit_value in self.limits.items():
            name = _text("limit key", str(key))
            normalized_limits[name] = (
                None if limit_value is None else _amount(f"limits[{name}]", limit_value)
            )
        normalized_modes: dict[str, BudgetMode] = {}
        for key, mode_value in self.modes.items():
            name = _text("mode key", str(key))
            if mode_value not in {"hard", "soft"}:
                raise ValueError("budget mode must be hard or soft")
            normalized_modes[name] = mode_value
        object.__setattr__(self, "limits", normalized_limits)
        object.__setattr__(self, "modes", normalized_modes)
        object.__setattr__(self, "used", _amounts("used", self.used))
        object.__setattr__(self, "reserved", _amounts("reserved", self.reserved))
        object.__setattr__(self, "reservations", tuple(self.reservations))

    def remaining(self, name: str) -> float | None:
        _text("budget field", name)
        limit = self.limits.get(name)
        if limit is None:
            return None
        used, reserved = _exact_totals(self.used, self.reserved, self.reservations)
        return _remaining(
            limit, used.get(name, Fraction(0)), reserved.get(name, Fraction(0))
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "limits": dict(self.limits),
            "modes": dict(self.modes),
            "used": dict(self.used),
            "reserved": dict(self.reserved),
            "remaining": {name: self.remaining(name) for name in self.limits},
            "reservations": [item.to_dict() for item in self.reservations],
        }


def task_budget(trajectory: Trajectory, max_turns: int) -> BudgetState:
    """Project task-only limits against this Episode's measured (suffix) facts.

    Do not copy a provider ledger, reservations, or unrecognized quota fields.
    Missing token evidence is unknown, not a free generation.
    """
    limits = dict(trajectory.episode.metadata["reset"]["budget"])
    decisions = trajectory.decisions
    costs = trajectory.costs
    policy = [c for c in costs if c.source == "policy_reply"]
    elapsed = sum(c.wall_time_ms or 0 for c in costs if c.source == "turn_wall")
    usage = {
        "turns": len(decisions),
        "tool_calls": sum(
            (
                len(d.action.get("calls", ()))
                if d.action["type"] == "native_tool_batch"
                else int(d.action["type"] != "none")
            )
            for d in decisions
        ),
        "tokens": sum(
            (c.prompt_tokens or 0) + (c.completion_tokens or 0) for c in policy
        ),
        "execution_seconds": elapsed / 1000,
        "wall_time_ms": elapsed,
    }
    used = {}
    turns = max_turns
    for key, limit in limits.items():
        field_name = key.removeprefix("max_")
        if field_name not in usage:
            raise ValueError(f"unsupported fork budget: {key}")
        if limit is not None:
            amount = _amount(key, limit)
            if field_name == "turns":
                if not amount.is_integer():
                    raise ValueError("turns must be integral")
                turns = min(turns, int(amount))
            if field_name == "tokens" and (
                any(
                    c.prompt_tokens is None or c.completion_tokens is None
                    for c in policy
                )
                or {c.decision_id for c in policy} != {d.decision_id for d in decisions}
            ):
                raise ValueError("token budget requires measured policy usage")
        used[key] = usage[field_name]
    limits["turns"] = turns
    used["turns"] = len(decisions)
    return BudgetState(limits, {key: "hard" for key in limits}, used, {}, ())


class BudgetExceeded(ValueError):
    """A hard budget refused estimated usage before work began."""

    def __init__(self, fields: Mapping[str, float], message: str = "budget exceeded"):
        super().__init__(message)
        self.fields = dict(fields)


class BudgetLedger:
    """Thread-safe, idempotent estimated/actual usage ledger."""

    def __init__(
        self,
        limits: Mapping[str, float | None],
        *,
        modes: Mapping[str, BudgetMode] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(limits, Mapping):
            raise TypeError("limits must be a mapping")
        self._limits = {
            _text("limit key", str(key)): (
                None if value is None else _amount(f"limits[{key}]", value)
            )
            for key, value in limits.items()
        }
        self._modes: dict[str, BudgetMode] = {key: "hard" for key in self._limits}
        if modes is not None:
            for key, mode in modes.items():
                name = _text("mode key", str(key))
                if mode not in {"hard", "soft"}:
                    raise ValueError("budget mode must be hard or soft")
                self._modes[name] = mode
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        self._used: dict[str, float] = {}
        self._reservations: dict[str, BudgetReservation] = {}

    @classmethod
    def from_snapshot(
        cls,
        limits: Mapping[str, float | None],
        *,
        modes: Mapping[str, BudgetMode] | None = None,
        used: Mapping[str, Any] | None = None,
        reservations: tuple[BudgetReservation, ...] | list[BudgetReservation] = (),
        clock_ms: Callable[[], int] | None = None,
    ) -> "BudgetLedger":
        """Rehydrate a ledger after a Store-backed snapshot was loaded."""

        ledger = cls(limits, modes=modes, clock_ms=clock_ms)
        ledger._used = _amounts("used", {} if used is None else used)
        for item in reservations:
            if not isinstance(item, BudgetReservation):
                raise TypeError("reservations must contain BudgetReservation records")
            if item.allocation_id in ledger._reservations:
                raise ValueError("stored budget reservations contain duplicate IDs")
            ledger._reservations[item.allocation_id] = item
        return ledger

    def reserve(
        self,
        allocation_id: str,
        estimated: Mapping[str, Any],
        *,
        reserved_at: int | None = None,
    ) -> BudgetReservation:
        """Reserve an estimate, refusing only fields configured as hard."""

        _text("allocation_id", allocation_id)
        estimate = _amounts("estimated", estimated)
        now = self._now(reserved_at)
        with self._lock:
            current = self._reservations.get(allocation_id)
            if current is not None:
                if dict(current.estimated) != estimate:
                    raise ValueError(
                        "allocation_id is already bound to another estimate"
                    )
                return current
            used, reserved = self._exact_totals()
            exceeded: dict[str, float] = {}
            for name, value in estimate.items():
                limit = self._limits.get(name)
                if self._modes.get(name, "hard") != "hard" or limit is None:
                    continue
                over = (
                    used.get(name, Fraction(0))
                    + reserved.get(name, Fraction(0))
                    + _decimal(value)
                    - _decimal(limit)
                )
                if over > 0:
                    exceeded[name] = float(over)
            if exceeded:
                raise BudgetExceeded(exceeded)
            result = BudgetReservation(allocation_id, estimate, now)
            self._reservations[allocation_id] = result
            return result

    def bind_receipt(
        self, allocation_id: str, provider_receipt: str
    ) -> BudgetReservation:
        _text("provider_receipt", provider_receipt)
        with self._lock:
            current = self._get(allocation_id)
            if current.provider_receipt is not None:
                if current.provider_receipt != provider_receipt:
                    raise ValueError("allocation is already bound to another receipt")
                return current
            if current.state != "reserved":
                raise ValueError("provider receipt must be bound while reserved")
            result = BudgetReservation(
                current.allocation_id,
                current.estimated,
                current.reserved_at,
                provider_receipt,
                current.state,
                current.actual,
            )
            self._reservations[allocation_id] = result
            return result

    def release(self, allocation_id: str) -> BudgetReservation:
        with self._lock:
            current = self._get(allocation_id)
            if current.state == "released":
                return current
            if current.state != "reserved" or current.provider_receipt is not None:
                raise ValueError("only an unstarted reservation can be released")
            result = self._replace(current, state="released")
            self._reservations[allocation_id] = result
            return result

    def mark_unknown(self, allocation_id: str) -> BudgetReservation:
        """Keep the estimate reserved until the provider is reconciled."""

        with self._lock:
            current = self._get(allocation_id)
            if current.state == "unknown":
                return current
            if current.state != "reserved" or current.provider_receipt is None:
                raise ValueError("unknown requires a receipt-bound reservation")
            result = self._replace(current, state="unknown")
            self._reservations[allocation_id] = result
            return result

    def commit(
        self, allocation_id: str, actual: Mapping[str, Any]
    ) -> BudgetReservation:
        """Settle measured usage; no estimate is silently treated as actual."""

        measured = _amounts("actual", actual)
        with self._lock:
            current = self._get(allocation_id)
            if current.state == "committed":
                if dict(current.actual) != measured:
                    raise ValueError(
                        "committed allocation has conflicting actual usage"
                    )
                return current
            if current.state not in {"reserved", "unknown"}:
                raise ValueError("only a reserved or unknown allocation can commit")
            if current.provider_receipt is None:
                raise ValueError("actual usage requires a provider receipt")
            used, _reserved = self._exact_totals()
            combined = dict(current.actual)
            combined.update(measured)
            missing = set(current.estimated).difference(combined)
            if missing:
                result = self._replace(current, state="unknown", actual=combined)
                self._reservations[allocation_id] = result
                return result
            result = self._replace(current, state="committed", actual=combined)
            self._reservations[allocation_id] = result
            for name, value in combined.items():
                self._used[name] = float(used.get(name, Fraction(0)) + _decimal(value))
            return result

    def reconcile(
        self, allocation_id: str, actual: Mapping[str, Any]
    ) -> BudgetReservation:
        """Settle an unknown receipt after the provider supplies all fields."""

        return self.commit(allocation_id, actual)

    def state(self) -> BudgetState:
        with self._lock:
            return BudgetState(
                self._limits,
                self._modes,
                dict(self._used),
                self._reserved_totals(),
                tuple(
                    sorted(
                        self._reservations.values(), key=lambda item: item.allocation_id
                    )
                ),
            )

    def get(self, allocation_id: str) -> BudgetReservation | None:
        with self._lock:
            return self._reservations.get(allocation_id)

    def _reserved_totals(self) -> dict[str, float]:
        totals: dict[str, Fraction] = {}
        for item in self._reservations.values():
            if item.state not in {"reserved", "unknown"}:
                continue
            for name, value in item.estimated.items():
                totals[name] = totals.get(name, Fraction(0)) + _decimal(value)
        return {name: float(total) for name, total in totals.items()}

    def _exact_totals(self) -> tuple[dict[str, Fraction], dict[str, Fraction]]:
        return _exact_totals(
            self._used, self._reserved_totals(), self._reservations.values()
        )

    def _get(self, allocation_id: str) -> BudgetReservation:
        _text("allocation_id", allocation_id)
        try:
            return self._reservations[allocation_id]
        except KeyError as exc:
            raise KeyError(f"unknown allocation {allocation_id!r}") from exc

    @staticmethod
    def _replace(current: BudgetReservation, **changes: Any) -> BudgetReservation:
        return BudgetReservation(
            changes.get("allocation_id", current.allocation_id),
            changes.get("estimated", current.estimated),
            changes.get("reserved_at", current.reserved_at),
            changes.get("provider_receipt", current.provider_receipt),
            changes.get("state", current.state),
            changes.get("actual", current.actual),
        )

    def _now(self, value: int | None) -> int:
        timestamp = self._clock_ms() if value is None else value
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp < 0
        ):
            raise ValueError("reserved_at must be an integer >= 0")
        return timestamp


class DurableBudgetLedger:
    """Store-backed wrapper preserving :class:`BudgetLedger` semantics.

    Each mutation is saved as one SQLite transaction containing limits, usage,
    and every allocation.  This is an operational snapshot rather than a
    trajectory fact; the trajectory still records the provider cost evidence
    separately.
    """

    def __init__(
        self,
        repository: Any,
        budget_id: str,
        limits: Mapping[str, float | None],
        *,
        modes: Mapping[str, BudgetMode] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self.repository = repository
        self.budget_id = _text("budget_id", budget_id)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        persisted = repository.load_budget_ledger(self.budget_id)
        requested = BudgetLedger(limits, modes=modes, clock_ms=self._clock_ms)
        if persisted is None:
            self._ledger = requested
            try:
                self._revision = self._persist(expected_revision=0)
                return
            except ValueError as error:
                if str(error) != "budget ledger revision conflict":
                    raise
                persisted = repository.load_budget_ledger(self.budget_id)
                if persisted is None:
                    raise
        self._install_persisted(persisted, requested)

    def _install_persisted(
        self, persisted: Mapping[str, Any], requested: BudgetLedger
    ) -> None:
        """Install one complete Store snapshot after construction or a CAS miss."""
        persisted_limits = persisted.get("limits")
        persisted_modes = persisted.get("modes")
        if not isinstance(persisted_limits, Mapping) or not isinstance(
            persisted_modes, Mapping
        ):
            raise ValueError("stored budget ledger has invalid limits or modes")
        if dict(requested.state().limits) != dict(persisted_limits):
            raise ValueError("budget ledger limits conflict with stored content")
        if dict(requested.state().modes) != dict(persisted_modes):
            raise ValueError("budget ledger modes conflict with stored content")
        raw_reservations = persisted.get("reservations", ())
        if not isinstance(raw_reservations, (list, tuple)):
            raise ValueError("stored budget ledger reservations are invalid")
        records_list: list[BudgetReservation] = []
        for item in raw_reservations:
            if isinstance(item, BudgetReservation):
                records_list.append(item)
            elif isinstance(item, Mapping):
                records_list.append(BudgetReservation(**item))
            else:
                raise ValueError("stored budget ledger contains an invalid reservation")
        self._ledger = BudgetLedger.from_snapshot(
            persisted_limits,
            modes=persisted_modes,
            used=persisted.get("used") or {},
            reservations=records_list,
            clock_ms=self._clock_ms,
        )
        revision = persisted.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("stored budget ledger has an invalid revision")
        self._revision = revision

    def reserve(
        self,
        allocation_id: str,
        estimated: Mapping[str, Any],
        *,
        reserved_at: int | None = None,
    ) -> BudgetReservation:
        return self._mutate(
            lambda: self._ledger.reserve(
                allocation_id, estimated, reserved_at=reserved_at
            )
        )

    def bind_receipt(
        self, allocation_id: str, provider_receipt: str
    ) -> BudgetReservation:
        return self._mutate(
            lambda: self._ledger.bind_receipt(allocation_id, provider_receipt)
        )

    def release(self, allocation_id: str) -> BudgetReservation:
        return self._mutate(lambda: self._ledger.release(allocation_id))

    def mark_unknown(self, allocation_id: str) -> BudgetReservation:
        return self._mutate(lambda: self._ledger.mark_unknown(allocation_id))

    def commit(
        self, allocation_id: str, actual: Mapping[str, Any]
    ) -> BudgetReservation:
        return self._mutate(lambda: self._ledger.commit(allocation_id, actual))

    def reconcile(
        self, allocation_id: str, actual: Mapping[str, Any]
    ) -> BudgetReservation:
        return self._mutate(lambda: self._ledger.reconcile(allocation_id, actual))

    def state(self) -> BudgetState:
        with self._lock:
            return self._ledger.state()

    def get(self, allocation_id: str) -> BudgetReservation | None:
        with self._lock:
            return self._ledger.get(allocation_id)

    def _mutate(self, operation: Callable[[], Any]) -> Any:
        """Apply and persist one transition, restoring local state on CAS loss.

        The SQLite repository protects the durable snapshot, but the in-memory
        ``BudgetLedger`` is mutated before that write.  A stale wrapper must
        not retain a reservation or usage claim after another wrapper wins the
        revision race.  Reloading the complete winning snapshot also makes
        the next operation observe the same allocation set as the Store.
        """

        with self._lock:
            before = self._ledger.state()
            try:
                result = operation()
            except BaseException:
                self._ledger = BudgetLedger.from_snapshot(
                    before.limits,
                    modes=before.modes,
                    used=before.used,
                    reservations=before.reservations,
                    clock_ms=self._clock_ms,
                )
                raise
            after = self._ledger.state()
            if after == before:
                return result
            try:
                self._revision = self._persist()
            except ValueError as error:
                if "revision conflict" in str(error):
                    persisted = self.repository.load_budget_ledger(self.budget_id)
                    if persisted is not None:
                        requested = BudgetLedger(
                            persisted.get("limits", {}),
                            modes=persisted.get("modes", {}),
                            clock_ms=self._clock_ms,
                        )
                        self._install_persisted(persisted, requested)
                else:
                    self._ledger = BudgetLedger.from_snapshot(
                        before.limits,
                        modes=before.modes,
                        used=before.used,
                        reservations=before.reservations,
                        clock_ms=self._clock_ms,
                    )
                raise
            except BaseException:
                self._ledger = BudgetLedger.from_snapshot(
                    before.limits,
                    modes=before.modes,
                    used=before.used,
                    reservations=before.reservations,
                    clock_ms=self._clock_ms,
                )
                raise
            return result

    def _persist(self, *, expected_revision: int | None = None) -> int:
        expected = self._revision if expected_revision is None else expected_revision
        return self.repository.save_budget_ledger(
            self.budget_id,
            self._ledger.state(),
            expected_revision=expected,
        )


__all__ = [
    "BudgetExceeded",
    "BudgetLedger",
    "BudgetMode",
    "BudgetReservation",
    "BudgetReservationState",
    "BudgetState",
    "DurableBudgetLedger",
]
