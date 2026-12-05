"""A Cell's request to a host outside the allowlist, held while the user is asked (H-62).

Under egress mode ``ask`` the Host's own ``web_fetch`` / ``web_download`` to a
host outside the categories switched on in Settings -> Network raise the
domain approval card (G-87). The kernel's egress proxy (G-76) refused the same
host outright, so a Cell's ``requests.get`` never produced a card although the
setting said "asks you first". This module is the proxy's half of that card:
:mod:`openai4s.security.egress_proxy` decides what may be asked about at all,
and this module asks, one card per host per session at a time, and hands each
waiting connection the answer.

What it keeps true:

* **The same card.** :func:`broker_ask` calls the permission broker's gate with
  ``request_network_access`` and the host: the method, target, durable
  ``permission_requests`` row, ``await_permission`` / ``permission_resolved``
  events, standing rules and Guardian review the Host's own ask uses. The card
  carries the host and fixed text only -- no path, header or body a Cell
  wrote -- so a Cell cannot speak to whoever reviews it.
* **One card per host per session.** Connections that wait for the same
  ``(session, host)`` share one request. A refusal by a person or the
  Guardian is remembered for that session until the daemon stops, so a later
  connection is refused without another card. An approval is kept only as
  wide as it was given (R1-NET-1): "once" covers the Cell that asked, so its
  other connections to that host need no second card and the next Cell asks
  again; a wider scope is the standing rule the broker consults on every ask,
  so removing the rule in Settings takes effect. A timeout, a stopped turn or
  a withdrawn request is not an answer and is not remembered. The answer
  never widens the process-wide allowlist, nor any session's grants; an
  approved ``request_network_access`` widens its own session (R1-NET-13),
  and is checked first.
* **Unattended is refused at once.** With no UI attached the gate answers
  immediately by ``OPENAI4S_UNATTENDED_APPROVAL`` (default ``deny``), exactly
  as it does for the Host's fetch. That refusal is kept for the Cell that
  asked, like "once" (R1-NET-6), so a client that retries leaves one durable
  row per host, not one per attempt; the next Cell asks again.
* **A hold never blocks anyone else.** Each proxied connection already has its
  own thread, and the gate runs on one more per card. At most
  :data:`MAX_HELD` connections wait at once, :data:`MAX_HELD_PER_LEASE` per
  kernel, well below the proxy's own connection limit, so waiting connections
  cannot take the slots others need; one past either limit is refused at once.
* **A hold ends with its request.** A waiting connection is let go when its
  client goes away, its Cell ends (finished, interrupted or killed), its
  kernel restarts or closes, or the proxy stops. When the last connection
  waiting on a card is gone the card is withdrawn (``cancelled``), so no card
  outlives the request it asks about.

Pure stdlib.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

#: How long a held connection waits for an answer before it is refused.
ASK_TIMEOUT_S = 300.0
#: Connections that may wait for an answer at once, over all kernels.
MAX_HELD = 16
#: ...and per kernel, so one kernel cannot take every waiting place.
MAX_HELD_PER_LEASE = 8
#: How often a waiting connection checks that its request still exists.
POLL_S = 0.2
#: Answers remembered (session x host); the oldest is forgotten past this.
_MAX_REMEMBERED = 4096

#: Every ``AskOutcome.detail``.
DETAILS = frozenset(
    {
        "approved",
        "declined",
        "refused",
        "timed_out",
        "cancelled",
        "withdrawn",
        "unattended",
        "busy",
    }
)


@dataclass(frozen=True)
class EgressContext:
    """Who a proxied connection belongs to, read from its kernel."""

    frame_id: str | None = None
    cell_id: str | None = None
    generation: Any = None
    store: Any = None


@dataclass(frozen=True)
class AskOutcome:
    """The answer a waiting connection acts on. ``detail`` is in :data:`DETAILS`."""

    allowed: bool
    detail: str
    message: str = ""
    remember: bool = False
    #: R1-NET-1: remembered for the Cell that asked only (an approval "once").
    cell_only: bool = False


Asker = Callable[..., AskOutcome]


def _network_tool_metadata(host: str) -> tuple[str, bool, list[str]]:
    """The audit metadata ``request_network_access`` itself declares."""

    try:
        from openai4s.tools.registry import get_tool_by_host_method

        tool = get_tool_by_host_method("request_network_access")
        if tool is not None:
            return (
                str(tool.side_effect_class),
                bool(tool.dangerous),
                list(tool.resource_keys({"domain": host})),
            )
    except Exception:  # noqa: BLE001 - the audit row keeps the declared shape
        pass
    return "high_risk", True, [f"network_policy:{host}"]


def broker_ask(
    *,
    store: Any,
    frame_id: str,
    host: str,
    scheme: str,
    cell_id: str | None,
    abandon: threading.Event,
    timeout: float,
) -> AskOutcome:
    """Raise the domain card for ``host`` through the permission broker."""

    from openai4s.permissions import broker

    side_effect, dangerous, resources = _network_tool_metadata(host)
    shown: dict[str, Any] = {
        "domain": host,
        "url": f"{scheme}://{host}",
        "requested_by": "kernel_egress_proxy",
    }
    if cell_id:
        shown["cell_id"] = cell_id
    gate = broker().gate(
        store=store,
        frame_id=frame_id,
        method="request_network_access",
        target=host,
        view=("network", f"Requesting network access to {host}", shown),
        side_effect_class=side_effect,
        resource_keys=resources,
        dangerous=dangerous,
        canonical_arguments=[{"domain": host}],
        timeout=timeout,
        abandon=abandon,
    )
    return classify(gate, store, abandon)


def classify(gate: dict, store: Any, abandon: threading.Event) -> AskOutcome:
    """Name the gate's answer from its durable record."""

    allowed = gate.get("allow") is True
    message = " ".join(str(gate.get("message") or "").split())[:200]
    decision_id = gate.get("decision_id")
    row: dict = {}
    if decision_id:
        try:
            row = store.get_permission_request(str(decision_id)) or {}
        except Exception:  # noqa: BLE001 - an unreadable record is no answer
            row = {}
    state = str(row.get("state") or "")
    context = str(row.get("resolution_context") or "")
    answered = state in {"allowed", "denied"} and context in {
        "live_thread",
        "guardian",
        "guardian_structural",
    }
    if allowed:
        # R1-NET-1: "once" is the card's "Only this call. Nothing is saved.",
        # kept for the asking Cell; a wider scope is a standing rule the broker
        # reads on every later ask, so the proxy keeps nothing of its own.
        once = answered and str(row.get("scope") or "once") == "once"
        return AskOutcome(True, "approved", message, remember=once, cell_only=once)
    if abandon.is_set() and state in {"", "cancelled"}:
        return AskOutcome(False, "withdrawn", message)
    if state == "timed_out":
        return AskOutcome(False, "timed_out", message)
    if state == "cancelled" or message == "turn cancelled":
        return AskOutcome(False, "cancelled", message)
    if context == "unattended":
        # R1-NET-6: kept for the asking Cell, so a client that retries is
        # refused from memory instead of writing a durable row per attempt;
        # the next Cell asks again (someone may be attending by then).
        return AskOutcome(False, "unattended", message, remember=True, cell_only=True)
    if state == "denied" and context == "live_thread":
        return AskOutcome(False, "declined", message, remember=True)
    return AskOutcome(False, "refused", message, remember=answered)


def root_frame(store: Any, frame_id: str | None) -> str:
    """The session (root frame) a frame belongs to."""

    try:
        frame = store.get_frame(frame_id) if store is not None and frame_id else None
        if frame:
            return str(frame.get("root_frame_id") or frame_id)
    except Exception:  # noqa: BLE001 - the frame itself is the narrower key
        pass
    return str(frame_id or "")


class _Card:
    __slots__ = ("waiters", "done", "abandon", "outcome")

    def __init__(self) -> None:
        self.waiters = 0
        self.done = threading.Event()
        self.abandon = threading.Event()
        self.outcome: AskOutcome | None = None


class EgressAsks:
    """The proxy's open cards and remembered answers."""

    def __init__(
        self,
        *,
        asker: Asker = broker_ask,
        timeout: float = ASK_TIMEOUT_S,
        max_held: int = MAX_HELD,
        max_held_per_lease: int = MAX_HELD_PER_LEASE,
        poll: float = POLL_S,
    ) -> None:
        self.asker = asker
        self.timeout = float(timeout)
        self.max_held = int(max_held)
        self.max_held_per_lease = int(max_held_per_lease)
        self.poll = float(poll)
        self._lock = threading.Lock()
        self._cards: dict[tuple[str, str], _Card] = {}
        #: ``(session, host)`` for a refusal, ``(session, host, cell)`` for an
        #: approval given once (R1-NET-1).
        self._answers: OrderedDict[tuple[str, ...], AskOutcome] = OrderedDict()
        self._held = 0
        self._held_by: dict[str, int] = {}

    def held(self) -> int:
        """Connections waiting for an answer right now."""

        with self._lock:
            return self._held

    def hold(
        self,
        *,
        host: str,
        scheme: str,
        owner: str,
        context: EgressContext,
        still_waiting: Callable[[], str | None],
    ) -> AskOutcome:
        """Wait for the answer about ``host`` for this connection's session.

        ``still_waiting`` is polled while the card is open; any reason it
        returns ends this connection's wait as ``withdrawn``.
        """

        key = (root_frame(context.store, context.frame_id), host)
        start = False
        with self._lock:
            slot: tuple[str, ...] = key
            known = self._answers.get(slot)
            if known is None and context.cell_id:
                slot = (*key, str(context.cell_id))
                known = self._answers.get(slot)
            if known is not None:
                self._answers.move_to_end(slot)
                return AskOutcome(known.allowed, known.detail, known.message)
            if (
                self._held >= self.max_held
                or self._held_by.get(owner, 0) >= self.max_held_per_lease
            ):
                return AskOutcome(False, "busy")
            card = self._cards.get(key)
            if card is None or card.abandon.is_set():
                # A card whose last waiter just left is being withdrawn; a new
                # waiter asks afresh rather than inherit that withdrawal.
                card = _Card()
                self._cards[key] = card
                start = True
            card.waiters += 1
            self._held += 1
            self._held_by[owner] = self._held_by.get(owner, 0) + 1
        try:
            if start:
                asker = threading.Thread(
                    target=self._ask,
                    args=(key, card, context, host, scheme),
                    name="openai4s-egress-ask",
                    daemon=True,
                )
                try:
                    asker.start()
                except RuntimeError:
                    self._settle(
                        key,
                        card,
                        AskOutcome(False, "refused", "the approval could not start"),
                    )
            while not card.done.wait(self.poll):
                reason = still_waiting()
                if reason:
                    return AskOutcome(False, "withdrawn", reason)
            return card.outcome or AskOutcome(False, "refused")
        finally:
            with self._lock:
                card.waiters -= 1
                self._held -= 1
                left = self._held_by.get(owner, 1) - 1
                if left > 0:
                    self._held_by[owner] = left
                else:
                    self._held_by.pop(owner, None)
                if card.waiters <= 0 and not card.done.is_set():
                    card.abandon.set()

    def _ask(
        self,
        key: tuple[str, str],
        card: _Card,
        context: EgressContext,
        host: str,
        scheme: str,
    ) -> None:
        try:
            outcome = self.asker(
                store=context.store,
                frame_id=str(context.frame_id or ""),
                host=host,
                scheme=scheme,
                cell_id=context.cell_id,
                abandon=card.abandon,
                timeout=self.timeout,
            )
            if not isinstance(outcome, AskOutcome) or outcome.detail not in DETAILS:
                outcome = AskOutcome(False, "refused", "the approval failed closed")
        except Exception:  # noqa: BLE001 - an approval that broke never allows
            outcome = AskOutcome(False, "refused", "the approval failed closed")
        remember_as: tuple[str, ...] | None = key if outcome.remember else None
        if outcome.remember and outcome.cell_only:
            remember_as = (*key, str(context.cell_id)) if context.cell_id else None
        self._settle(key, card, outcome, remember_as)

    def _settle(
        self,
        key: tuple[str, str],
        card: _Card,
        outcome: AskOutcome,
        remember_as: tuple[str, ...] | None = None,
    ) -> None:
        with self._lock:
            if self._cards.get(key) is card:
                del self._cards[key]
            if remember_as is not None:
                self._answers[remember_as] = outcome
                self._answers.move_to_end(remember_as)
                while len(self._answers) > _MAX_REMEMBERED:
                    self._answers.popitem(last=False)
        card.outcome = outcome
        card.done.set()

    def cell_approvals(self) -> list[tuple[str, str, str]]:
        """``(session, host, cell)`` for each approval given once (R1-NET-5)."""

        with self._lock:
            return [
                (key[0], key[1], key[2])
                for key, outcome in self._answers.items()
                if len(key) == 3 and outcome.allowed
            ]

    def close(self) -> None:
        """Withdraw every open card (the proxy is stopping)."""

        with self._lock:
            cards = list(self._cards.values())
        for card in cards:
            card.abandon.set()


__all__ = [
    "ASK_TIMEOUT_S",
    "AskOutcome",
    "DETAILS",
    "EgressAsks",
    "EgressContext",
    "MAX_HELD",
    "MAX_HELD_PER_LEASE",
    "POLL_S",
    "broker_ask",
    "classify",
    "root_frame",
]
