"""Implicit invariants of orchestration, judgment and RL budgets, settled as tests.

Each test names the invariant it settles and its class: **P** proven by
exhausting a stated finite domain through the real code, **S** a Hypothesis
search (a search, never a proof), **C** a counterexample, pinned and marked
``xfail(strict=True)``. ``OPENAI4S_INV_DEPTH`` raises the exhaustive bounds.

| id  | class | domain (size) or counterexample |
|-----|-------|---------------------------------|
| O01 | P | the real ``Reconciler`` over every run of 4 ticks of one BATCH or SESSION workload: a stop request or not before each tick, every ``submit`` answer (created, rejected, unknown), every ``find_by_token`` answer (none, a handle, raises), every observation (outage or one of 7 phases), at most one crash after any store write (11,230 runs) |
| O02 | P | the same 11,230 runs |
| O03 | P | the same 11,230 runs |
| O04 | P | the same 11,230 runs |
| O05 | C | created, then observed ACTIVE, then observed PENDING: the workload moves from ACTIVE back to PENDING |
| H01 | P | 273 mappings x budgets 0..30 where emptying the strings fits (8,463); 8 over-budget states (no string to shorten, a bare string, a list, escaped quotes) fit the 131,072-character budget; the fallback fits budgets 17..60 |
| H02 | P + C | P: 355 written numbers x 21 measured values within half a unit (11,697); C: "3" accepts 2.05, "0.9" accepts 0.99, "93%" accepts 0.9399, "1.5" accepts 1.401, "1000" accepts 1004 |
| H03 | P | 2,116 values ``int()`` accepts, and ``None``; 25 more JSON values (float strings and infinities clamp, NaN, words, lists and mappings are the default) |
| H04 | P | runner depths -3..8, 6 delegate requests at depth 4, Agent depths 0..6, and 126 directory chains of depth <= 5 for the manifest |
| R01 | P | every sequence of <= 3 ledger operations over integer amounts {0, 1, 2}, limits {1, 3}, probes 0..4 (7,232 runs); every sequence of <= 2 over amounts {0, 0.1, 0.2, 0.7, 3 * 0.1}, limits {0.3, 0.8, 1e10}, probed at the remainder and the float above it |
| R02 | P + C | P: every sequence of <= 3 operations over amounts {0, 0.1, 0.2, 0.7}, limits {0.3, 0.8} (8,738 runs); 0.1 and ``3 * 0.1`` committed under 0.5 refuse another 0.1, also after a rebuild; C: a commit above its estimate passes the limit |
"""

from __future__ import annotations

import collections
import copy
import itertools
import math
import os
from decimal import Decimal

import pytest

_EXTRA = max(0, int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0))


# ---------------------------------------------------------------------------
# O01-O05 the reconciler, model-checked by replaying every choice sequence
# ---------------------------------------------------------------------------

#: The invariants' own phase sets, written out rather than read from the
#: module under test, so a change to ``Phase.is_terminal`` is checked too.
_TERMINAL = frozenset({"COMPLETED", "FAILED", "CANCELLED", "LOST"})
_LIVE = frozenset({"SUBMITTING", "PENDING", "GRANTED", "ACTIVE", "RELEASING"})


class _Oracle:
    """Answers each choice point from a prefix, then with option 0."""

    def __init__(self, prefix):
        self.prefix = prefix
        self.trace: list[tuple[int, int]] = []

    def choose(self, options: int) -> int:
        position = len(self.trace)
        value = self.prefix[position] if position < len(self.prefix) else 0
        self.trace.append((value, options))
        return value


def _explore(run) -> int:
    """Run ``run(oracle)`` once for every complete choice sequence."""
    prefix: list[int] = []
    runs = 0
    while True:
        oracle = _Oracle(prefix)
        run(oracle)
        runs += 1
        trace = oracle.trace
        index = len(trace) - 1
        while index >= 0 and trace[index][0] + 1 >= trace[index][1]:
            index -= 1
        if index < 0:
            return runs
        prefix = [value for value, _ in trace[:index]] + [trace[index][0] + 1]


class _Crash(Exception):
    """The process died just after a store commit."""


class _ModelStore:
    """The ``WorkloadStore`` protocol with copy semantics, checking every write.

    Reads return copies and writes store copies, as a database would: the
    reconciler's in-memory objects never alias what the next tick reads.
    The real schema's two constraints (one live allocation per workload,
    one allocation per epoch) are checked, not enforced, so a violation is
    reported instead of being turned into an error the tick swallows.
    """

    def __init__(self, oracle, log, *, crashes: bool):
        self.oracle = oracle
        self.log = log
        self.crashes = crashes
        self.crashed = False
        self.frozen: str | None = None
        self.workloads: dict = {}
        self.allocations: dict = {}
        self.serial = 0
        self.violations: list[tuple] = []

    # -- reads
    def workloads_needing_attention(self):
        return [
            copy.copy(w) for w in self.workloads.values() if not w.phase.is_terminal
        ]

    def get_workload(self, workload_id):
        found = self.workloads.get(workload_id)
        return None if found is None else copy.copy(found)

    def get_allocation(self, allocation_id):
        found = self.allocations.get(allocation_id)
        return None if found is None else copy.copy(found)

    def active_allocation(self, workload_id):
        live = [
            a
            for a in self.allocations.values()
            if a.workload_id == workload_id and a.phase.is_active_allocation
        ]
        return copy.copy(live[0]) if live else None

    # -- writes
    def create_allocation(self, workload_id, epoch):
        from openai4s.orchestration.models import Allocation, SubmissionToken

        if any(
            a.workload_id == workload_id and a.epoch == epoch
            for a in self.allocations.values()
        ):
            self.violations.append(("O02", "a second allocation for one epoch", epoch))
        self.serial += 1
        allocation = Allocation(
            id=f"a{self.serial}",
            workload_id=workload_id,
            epoch=epoch,
            submission_token=SubmissionToken(f"t{self.serial}"),
        )
        self._put_allocation(allocation)
        self._commit()
        return copy.copy(allocation)

    def save_allocation(self, allocation):
        self._put_allocation(allocation)
        self._commit()

    def save_workload(self, workload):
        self._put_workload(workload)
        self._commit()

    def save_allocation_and_workload(self, allocation, workload):
        self._put_allocation(allocation)
        self._put_workload(workload)
        self._commit()

    def open_recovery_epoch(self, allocation, workload):
        self.save_allocation_and_workload(allocation, workload)

    # -- checks
    def _commit(self):
        for workload_id in self.workloads:
            live = [
                a.id
                for a in self.allocations.values()
                if a.workload_id == workload_id and a.phase.value in _LIVE
            ]
            if len(live) > 1:
                self.violations.append(("O01", "two live allocations", live))
        if self.crashes and not self.crashed and self.oracle.choose(2):
            self.crashed = True
            raise _Crash("the process died after this commit")

    def _put_allocation(self, allocation):
        old = self.allocations.get(allocation.id)
        if allocation.submission_token.value == self.frozen:
            self.violations.append(("O03", "written after find_by_token raised"))
        if old is not None and old.phase.value in _TERMINAL:
            if allocation.phase is not old.phase:
                self.violations.append(("O02", old.phase, allocation.phase))
        self._check_fence_holds(old, allocation)
        self.allocations[allocation.id] = copy.copy(allocation)
        self.log.append(("allocation", allocation.id, allocation.phase))

    def _put_workload(self, workload):
        old = self.workloads.get(workload.id)
        if old is not None and old.phase.value in _TERMINAL:
            if workload.phase is not old.phase:
                self.violations.append(("O02", old.phase, workload.phase))
        if old is not None and workload.execution_epoch < old.execution_epoch:
            self.violations.append(("O02", "epoch went back"))
        self._check_fence_holds(old, workload)
        if workload.phase.value == "CANCELLED" and (
            old is None or old.phase.value != "CANCELLED"
        ):
            self._check_cancel_conclusion(workload.id)
        self.workloads[workload.id] = copy.copy(workload)
        self.log.append(("workload", workload.id, workload.phase))

    def _check_fence_holds(self, old, new):
        """O04: once fenced (RELEASING), the next phase is a terminal one."""
        if old is not None and old.phase.value == "RELEASING":
            if new.phase.value not in _TERMINAL | {"RELEASING"}:
                self.violations.append(("O04", "un-fenced", new.phase))

    def _last(self, kind, key) -> int:
        for index in range(len(self.log) - 1, -1, -1):
            if self.log[index][0] == kind and self.log[index][1] == key:
                return index
        return -1

    def _check_cancel_conclusion(self, workload_id):
        """O04: marked cancelled only once every allocation is settled."""
        for allocation in self.allocations.values():
            if allocation.workload_id != workload_id:
                continue
            if allocation.phase.value not in _TERMINAL:
                self.violations.append(("O04", "live allocation", allocation.id))
            if allocation.handle is not None:
                observed = self._last("observe", allocation.id)
                cancelled = self._last("cancel", allocation.id)
                if (
                    observed < 0
                    or self.log[observed][2] not in _TERMINAL
                    or observed < cancelled
                ):
                    self.violations.append(("O04", "not observed gone", allocation.id))
            elif allocation.phase.value == "CANCELLED":
                asked = self._last("find", allocation.submission_token.value)
                if asked < 0 or self.log[asked][2] != "none":
                    self.violations.append(("O04", "handle-less, not asked"))


#: What ``observe`` may answer: an outage (the allocation's own phase with
#: ``BACKEND_UNAVAILABLE``, as the real backends report one) or a phase.
_OBSERVED = (
    None,
    "PENDING",
    "GRANTED",
    "ACTIVE",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "LOST",
)


class _OracleBackend:
    """An ``AllocationBackend`` whose every answer is a choice point."""

    name = "model"

    def __init__(self, oracle, store, log):
        self.oracle = oracle
        self.store = store
        self.log = log

    def submit(self, *, allocation, spec, profile):
        from openai4s.orchestration.models import ExternalHandle, Reason
        from openai4s.orchestration.ports import Created, Rejected, Unknown

        previous = self.store._last("submit", allocation.id)
        if previous >= 0:
            # O03: a second submission of one allocation needs a "none" from
            # find_by_token after the first.
            token = allocation.submission_token.value
            answers = [
                entry[2]
                for entry in self.log[previous:]
                if entry[0] == "find" and entry[1] == token
            ]
            if not answers or answers[-1] != "none":
                self.store.violations.append(("O03", "resubmitted", allocation.id))
        self.log.append(("submit", allocation.id))
        choice = self.oracle.choose(3)
        if choice == 0:
            return Created(handle=ExternalHandle("model", allocation.id))
        if choice == 1:
            return Rejected(reason=Reason.BACKEND_REJECTED)
        return Unknown(token=allocation.submission_token)

    def find_by_token(self, token):
        from openai4s.orchestration.models import ExternalHandle

        choice = self.oracle.choose(3)
        self.log.append(("find", token.value, ("none", "handle", "raises")[choice]))
        if choice == 2:
            self.store.frozen = token.value
            raise RuntimeError("find_by_token is unavailable")
        return None if choice == 0 else ExternalHandle("model", "found-" + token.value)

    def observe(self, allocation):
        from openai4s.orchestration.models import Observation, Phase, Reason

        answer = _OBSERVED[self.oracle.choose(len(_OBSERVED))]
        self.log.append(("observe", allocation.id, answer))
        if answer is None:
            return Observation(
                phase=allocation.phase,
                reason=Reason.BACKEND_UNAVAILABLE,
                handle=allocation.handle,
            )
        return Observation(phase=Phase(answer), handle=allocation.handle)

    def cancel(self, allocation, *, reason):
        # O04: fence (workload RELEASING) and release (allocation RELEASING)
        # are durable before the backend is asked to cancel.
        workload = self.store.workloads[allocation.workload_id]
        stored = self.store.allocations[allocation.id]
        if workload.phase.value != "RELEASING" or stored.phase.value != "RELEASING":
            self.store.violations.append(("O04", "cancel before the fence"))
        self.log.append(("cancel", allocation.id))


def _reconciler_run(oracle, kind_name: str, ticks: int, *, crashes: bool):
    from openai4s.orchestration.models import (
        DesiredState,
        ResourceProfile,
        Workload,
        WorkloadKind,
        WorkloadSpec,
    )
    from openai4s.orchestration.reconciler import Reconciler

    log: list[tuple] = []
    events: collections.Counter = collections.Counter()
    store = _ModelStore(oracle, log, crashes=crashes)
    backend = _OracleBackend(oracle, store, log)
    kind = WorkloadKind(kind_name)
    spec = WorkloadSpec(
        kind=kind,
        profile=ResourceProfile("cpu"),
        command=("true",) if kind is WorkloadKind.BATCH else (),
    )
    store.workloads["wl"] = Workload(id="wl", spec=spec, owner_user_id="u")
    reconciler = Reconciler(
        store=store,
        backends={"local": backend},
        max_recoveries=1,
        on_event=lambda name, payload: events.update([name]),
    )
    for _ in range(ticks):
        workload = store.workloads["wl"]
        if (
            workload.desired_state is DesiredState.RUNNING
            and not workload.phase.is_terminal
            and oracle.choose(2)
        ):
            workload.desired_state = DesiredState.STOPPED
        store.frozen = None
        log.append(("tick",))
        report = reconciler.tick()
        for error in report.errors:
            if "find_by_token is unavailable" not in error and "died" not in error:
                store.violations.append(("error", error))
    return store, events


@pytest.fixture(scope="module")
def reconciler_runs():
    runs = 0
    violations: dict[str, list] = collections.defaultdict(list)
    events: collections.Counter = collections.Counter()
    for kind in ("BATCH", "SESSION"):

        def run(oracle, kind=kind):
            store, seen = _reconciler_run(oracle, kind, 4 + _EXTRA, crashes=True)
            events.update(seen)
            for violation in store.violations:
                if len(violations[violation[0]]) < 3:
                    violations[violation[0]].append(
                        (kind, [value for value, _ in oracle.trace], violation)
                    )

        runs += _explore(run)
    return runs, violations, events


def _assert_settled(reconciler_runs, invariant: str, *reached: str):
    runs, violations, events = reconciler_runs
    assert violations.get(invariant, []) == []
    assert violations.get("error", []) == []
    for event in reached:
        assert events[event] > 0, event
    assert runs == 11_230 or _EXTRA


def test_o01_a_workload_never_has_two_live_allocations(reconciler_runs):
    """P (INV-3). After every store write a workload has at most one
    allocation in SUBMITTING, PENDING, GRANTED, ACTIVE or RELEASING.

    Domain: every run of 4 ticks of one BATCH or one SESSION workload
    (``max_recoveries=1``) where, before each tick, a stop is requested or
    not; ``submit`` answers created, rejected or unknown; ``find_by_token``
    answers none, a handle, or raises; ``observe`` reports an outage or any
    of PENDING, GRANTED, ACTIVE, COMPLETED, FAILED, CANCELLED, LOST; and the
    process dies after at most one store commit: 11,230 runs, every one
    replayed through the real ``Reconciler`` against a copy-semantics store.
    """
    _assert_settled(
        reconciler_runs,
        "O01",
        "allocation_submission_unknown",
        "session_kernel_state_lost",
    )


def test_o02_terminal_phases_are_absorbing(reconciler_runs):
    """P (INV-6). A workload or allocation stored COMPLETED, FAILED,
    CANCELLED or LOST is never stored in another phase; the epoch never
    goes back, and no epoch gets a second allocation. Domain: as O01."""
    _assert_settled(
        reconciler_runs, "O02", "workload_terminal", "session_recovery_exhausted"
    )


def test_o03_an_unknown_submission_is_asked_about_before_a_resubmit(
    reconciler_runs,
):
    """P (INV-8). An allocation is submitted a second time only after
    ``find_by_token`` answered none since its last submission, and a
    ``find_by_token`` that raises leaves the allocation unwritten for the
    rest of the tick. Domain: as O01."""
    _assert_settled(
        reconciler_runs,
        "O03",
        "allocation_adopted",
        "cancel_reconcile_failed",
        "reconcile_error",
    )


def test_o04_the_cancel_barrier_keeps_its_order(reconciler_runs):
    """P. The backend is asked to cancel only after the workload is fenced
    (RELEASING) and the allocation released (RELEASING) durably; a fenced
    workload or allocation moves only to a terminal phase; a workload
    is marked CANCELLED only when every allocation it has is terminal, each
    one with a handle observed terminal after its cancel, each handle-less
    one answered "none" by ``find_by_token``. Domain: as O01."""
    _assert_settled(reconciler_runs, "O04", "workload_releasing", "allocation_draining")


@pytest.mark.xfail(
    strict=True,
    reason="O05: reconciler._advance records any observed phase; a requeue or lagging backend moves ACTIVE back to PENDING (may be intended)",
)
def test_o05_recorded_phase_only_moves_forward():
    """C. Submitted (PENDING), observed ACTIVE, then observed PENDING: the
    workload is stored ACTIVE and then PENDING again."""
    order = {"PENDING": 0, "GRANTED": 1, "ACTIVE": 2}
    # Before each tick "no stop"; then created; ACTIVE; PENDING.
    script = [0, 0, 0, _OBSERVED.index("ACTIVE"), 0, _OBSERVED.index("PENDING")]
    store, _events = _reconciler_run(_Oracle(script), "BATCH", 3, crashes=False)
    phases = [
        entry[2].value
        for entry in store.log
        if entry[0] == "workload" and entry[2].value in order
    ]
    assert phases == sorted(phases, key=order.__getitem__), phases


# ---------------------------------------------------------------------------
# H01 the judgment state budget
# ---------------------------------------------------------------------------


def _strings(alphabet: str, max_len: int):
    for length in range(max_len + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


def test_h01_truncated_mapping_fits_whenever_its_strings_can_absorb_it():
    """P. ``_truncate_mapping(data, n)`` returns ``data`` itself when it
    fits, and otherwise -- whenever ``data`` with every string emptied fits
    -- a mapping with the same keys, every string a prefix of the original,
    every other value unchanged, whose canonical JSON is at most ``n``.

    Domain: mappings over keys {a, b} (none, one or both) with values every
    string over {x, "} of length <= 3 or the integer 7 (273 mappings), x
    budgets 0..30: 8,463 cases.
    """
    from openai4s.host.judgment import _canonical, _truncate_mapping

    values = [*_strings('x"', 3 + _EXTRA), 7]
    mappings = [{}]
    mappings += [{"a": v} for v in values]
    mappings += [{"a": v, "b": w} for v in values for w in values]
    cut = 0
    for data in mappings:
        floor = {k: "" if isinstance(v, str) else v for k, v in data.items()}
        for budget in range(31):
            out = _truncate_mapping(dict(data), budget)
            if len(_canonical(data)) <= budget:
                assert out == data
            elif len(_canonical(floor)) <= budget:
                cut += 1
                assert out.keys() == data.keys(), (data, budget)
                for key, value in data.items():
                    if isinstance(value, str):
                        assert value.startswith(out[key]), (data, budget)
                    else:
                        assert out[key] == value
                assert len(_canonical(out)) <= budget, (data, budget, out)
    assert len(mappings) == 1 + len(values) + len(values) ** 2 >= 273
    assert cut > 1000


def test_h01_truncated_state_fits_the_state_budget():
    """P. Every over-budget state is cut to one whose canonical JSON fits the
    131,072-character budget, and as close to it as the shape allows: a
    mapping with no string to shorten (a list of 30,000 numbers used to be
    cut to ``{"_truncated": <first 131,072 characters>}``, 131,091 long), a
    bare string, a non-mapping value, and text whose quotes and backslashes
    double when escaped.

    Domain: 8 states, each over the budget.
    """
    from openai4s.host.judgment import (
        CHARS_PER_TOKEN,
        STATE_TOKEN_BUDGET,
        _canonical,
        _truncate_state,
    )

    budget = STATE_TOKEN_BUDGET * CHARS_PER_TOKEN
    states = [
        {"rows": list(range(30_000))},
        {"rows": list(range(30_000)), "note": ""},
        {"quotes": ['"'] * 40_000},
        "x" * (budget + 1),
        '"' * budget,
        "\\" * budget,
        list(range(30_000)),
        ['"\\'] * 30_000,
    ]
    for state in states:
        assert len(_canonical(state)) > budget
        out, truncated = _truncate_state(state)
        size = len(_canonical(out))
        assert truncated and size <= budget, (str(state)[:40], size)
        # Close to the budget: at most one escaped character short of it.
        assert size >= budget - 2 or isinstance(out, dict), (str(state)[:40], size)


def test_h01_fallback_fits_every_budget_the_wrapper_fits():
    """P. Where no string is left to shorten, ``_truncate_mapping`` keeps
    the longest prefix of the encoding that fits: the result fits every
    budget at least as large as ``{"_truncated":""}`` (17 characters).

    Domain: mappings over keys {a, b} with values a string over {x, "} of
    length <= 3 or the list ``[7, '"']`` (one with no string to shorten),
    every mapping holding the list, x budgets 17..60.
    """
    from openai4s.host.judgment import _canonical, _truncate_mapping

    values = [*_strings('x"', 3 + _EXTRA), [7, '"']]
    mappings = [{"a": [7, '"']}]
    mappings += [{"a": [7, '"'], "b": v} for v in values]
    for data in mappings:
        for budget in range(17, 61):
            out = _truncate_mapping(dict(data), budget)
            assert len(_canonical(out)) <= budget, (data, budget, out)


# ---------------------------------------------------------------------------
# H02 a number written in the summary against the measured metric
# ---------------------------------------------------------------------------


def _written_numbers():
    tokens = [str(i) for i in range(21)]
    tokens += [f"{i / 10:.1f}" for i in range(31)]
    tokens += [f"{i / 100:.2f}" for i in range(101)]
    tokens += [f"{i}%" for i in range(101)]
    tokens += [f"{i / 10:.1f}%" for i in range(101)]
    return tokens


def test_h02_a_measured_value_that_rounds_to_the_written_number_is_accepted():
    """P. Every measured value within half a unit of the written number's
    last digit -- every value that rounds to it -- is accepted, in either
    reading of a percent ("93%" as 93 or as 0.93).

    Domain: 355 written numbers (0..20; 0.0..3.0; 0.00..1.00; 0%..100%;
    0.0%..10.0%) x 21 offsets of j/20 of a unit, j in -10..10, around each
    reading: 11,697 checks.
    """
    from openai4s.host.completion import _claimed_number_matches

    checks = 0
    for token in _written_numbers():
        text = token.rstrip("%")
        written = Decimal(text)
        unit = Decimal(1).scaleb(written.as_tuple().exponent)
        readings = [(written, unit)]
        if token.endswith("%"):
            readings.append((written / 100, unit / 100))
        for value, step in readings:
            for j in range(-10, 11):
                checks += 1
                actual = float(value + step * j / 20)
                assert _claimed_number_matches(token, actual), (token, actual)
    assert checks == 11_697


@pytest.mark.xfail(
    strict=True,
    reason="H02: completion._claimed_number_matches allows a whole unit of the last digit (and 0.5% relative), not half",
)
@pytest.mark.parametrize(
    ("token", "actual"),
    [("3", 2.05), ("0.9", 0.99), ("93%", 0.9399), ("1.5", 1.401), ("1000", 1004.0)],
)
def test_h02_a_number_that_does_not_round_to_the_metric_is_refused(token, actual):
    """C. Each measured value rounds to something else at the written
    precision (2, 1.0, 94%, 1.4, 1004), yet the written number is accepted.
    The last one passes through the 0.5% relative tolerance, not the unit."""
    from openai4s.host.completion import _claimed_number_matches

    places = -Decimal(token.rstrip("%")).as_tuple().exponent
    measured = Decimal(repr(actual)) * (100 if token.endswith("%") else 1)
    assert round(measured, places) != Decimal(token.rstrip("%"))
    assert not _claimed_number_matches(token, actual)


# ---------------------------------------------------------------------------
# H03 the session list limit
# ---------------------------------------------------------------------------


def test_h03_bounded_limit_is_an_int_in_range_for_every_int_like_value():
    """P. ``_bounded_limit(value)`` is an ``int`` in [1, 100] for every value
    ``int()`` accepts, the value itself for 1..100, and the default for
    ``None``.

    Domain: integers -300..300 and +-10**30 (603), both booleans, floats
    -150.75..150.75 in steps of 0.25 (1,207, 906 of them non-integral),
    integer strings "-150".."150" (301) and " 42 ", "+7", "007": 2,116
    values, each with defaults 20 and 50.
    """
    from openai4s.host.session import _bounded_limit

    values: list = list(range(-300, 301)) + [10**30, -(10**30), True, False]
    values += [i / 4 for i in range(-603, 604)]
    values += [str(i) for i in range(-150, 151)] + [" 42 ", "+7", "007"]
    for default in (20, 50):
        assert _bounded_limit(None, default=default) == default
        for value in values:
            result = _bounded_limit(value, default=default)
            assert type(result) is int and 1 <= result <= 100, (value, result)
            if type(value) is int and 1 <= value <= 100:
                assert result == value
    assert len(values) == 2116


@pytest.mark.parametrize("value", ["10.0", math.inf, math.nan, "abc"])
def test_h03_bounded_limit_is_total_over_json_values(value):
    """P. A cell passing ``limit="10.0"`` (or Infinity, NaN, a word) used to
    get a host-call error; it now gets a limit in 1..100."""
    from openai4s.host.session import _bounded_limit

    assert 1 <= _bounded_limit(value, default=50) <= 100


def test_h03_bounded_limit_reads_every_json_value():
    """P. Over every kind of JSON value, ``_bounded_limit`` is an ``int`` in
    1..100: a number written as a float string or an infinity is clamped
    like a number, and a value that names no number is the default.

    Domain: 25 values (numbers, numeric and other strings, the
    infinities, NaN, booleans, a list, a mapping) x defaults 20 and 50.
    """
    from openai4s.host.session import _bounded_limit

    expected = {
        "10.0": 10,
        " 1e3 ": 100,
        "-0.5": 1,
        "42.9": 42,
        "inf": 100,
        "-Infinity": 1,
        math.inf: 100,
        -math.inf: 1,
        1e300: 100,
        -1e300: 1,
        7.9: 7,
        "7": 7,
        3: 3,
        True: 1,
    }
    for default in (20, 50):
        for value, limit in expected.items():
            assert _bounded_limit(value, default=default) == limit, value
        for value in (math.nan, "nan", "abc", "", "0x10", [], [5], {}, {"n": 5}):
            assert _bounded_limit(value, default=default) == default, value
        assert _bounded_limit(None, default=default) == default
        assert _bounded_limit(False, default=default) == 1


# ---------------------------------------------------------------------------
# H04 delegation depth
# ---------------------------------------------------------------------------


def _delegation_cfg(tmp_path):
    from openai4s.config import Config, LLMConfig

    return Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )


class _Escaped(Exception):
    """A depth-4 runner went past its refusal."""


def test_h04_delegation_depth_stays_within_max_depth(tmp_path, monkeypatch):
    """P. A ``DelegationRunner`` exists only at depths 0..``MAX_DEPTH`` (4);
    at depth 4 every delegate call is refused before anything is admitted;
    a runner below 4 creates its child one level down; and the CLI
    ``Agent`` installs a runner, at its own depth, only below 4.

    Domain: runner depths -3..8 (12); 6 delegate requests at depth 4 (one
    text, a list, a task brief, none, ``wait=False``, a fan-out over the
    cap); child creation at depths 0..3; Agent depths 0..6. No call reaches
    a model: a refused call that went on would raise ``_Escaped``.
    """
    import openai4s.agent.loop as loop_mod
    from openai4s.agent import delegation

    cfg = _delegation_cfg(tmp_path)
    assert delegation.MAX_DEPTH == 4
    requests = [
        {"request": "x"},
        {"request": ["a", "b"]},
        {"task": "t"},
        {},
        {"request": "x", "wait": False},
        {"request": ["a"] * (delegation.FANOUT_CAP + 1)},
    ]
    for depth in range(-3, 9):
        if not 0 <= depth <= delegation.MAX_DEPTH:
            with pytest.raises(ValueError):
                delegation.DelegationRunner(cfg, depth=depth)
            continue
        runner = delegation.DelegationRunner(cfg, depth=depth)

        def escaped(*args, **kwargs):
            raise _Escaped

        runner._call_admitted = escaped
        if depth == delegation.MAX_DEPTH:
            for request in requests:
                with pytest.raises(delegation.DelegationError, match="leaves"):
                    runner(dict(request))
        else:
            child, reused = runner._child_from_reservation(
                {"child_ids": [f"child-{depth}"]}, {"task": "t"}
            )
            assert (child.depth, reused) == (depth + 1, False)
        runner._pool.shutdown(wait=False)

    monkeypatch.chdir(tmp_path)
    for depth in range(7):
        agent = loop_mod.Agent(
            cfg=cfg, use_skills=False, allow_delegate=True, delegate_depth=depth
        )
        agent._ensure_delegation_runner()
        runner = agent._delegation_runner
        if depth < delegation.MAX_DEPTH:
            assert agent.allow_delegate and runner.depth == depth
            runner._pool.shutdown(wait=False)
        else:
            assert not agent.allow_delegate and runner is None


def test_h04_workspace_manifest_stops_at_its_depth(tmp_path):
    """P. ``workspace_manifest`` lists exactly the files fewer than
    ``MANIFEST_MAX_DEPTH`` (3) directories deep, and says the directory is
    empty when none is.

    Domain: a chain of nested directories ``d1/d2/...`` of depth 0..5 with
    one file at every subset of its levels: 126 trees.
    """
    from openai4s.agent.delegation import MANIFEST_MAX_DEPTH, workspace_manifest

    trees = 0
    for deepest in range(6):
        for levels in itertools.product((False, True), repeat=deepest + 1):
            trees += 1
            root = tmp_path / f"tree-{trees}"
            expected = []
            for level, has_file in enumerate(levels):
                folder = "/".join(f"d{i}" for i in range(1, level + 1))
                (root / folder).mkdir(parents=True, exist_ok=True)
                if has_file:
                    name = f"{folder}/f{level}.txt" if folder else f"f{level}.txt"
                    (root / name).write_text("x", encoding="utf-8")
                    if level < MANIFEST_MAX_DEPTH:
                        expected.append(name)
            manifest = workspace_manifest(root)
            listed = sorted(
                line[2:].rsplit(" (", 1)[0]
                for line in manifest.splitlines()
                if line.startswith("- ")
            )
            assert listed == sorted(expected), (levels, manifest)
            assert ("is empty" in manifest) == (not expected)
    assert trees == 126


# ---------------------------------------------------------------------------
# R01 / R02 the RL budget ledger
# ---------------------------------------------------------------------------


def _ledger_sequences(amounts, max_len: int):
    templates = [("reserve", amount) for amount in amounts]
    templates += [("commit", k, mode) for k in range(3) for mode in ("same", "zero")]
    templates += [("release", k) for k in range(3)]
    templates += [("unknown", k) for k in range(3)]
    for length in range(max_len + 1):
        yield from itertools.product(templates, repeat=length)


def _play(ledger, operations) -> None:
    """Apply operations; one the ledger refuses changes nothing."""
    from openai4s.rl.budget import BudgetExceeded

    ids: list[str] = []
    estimates: dict[str, float] = {}
    for operation in operations:
        if operation[0] == "reserve":
            allocation_id = f"a{len(ids)}"
            try:
                ledger.reserve(allocation_id, {"usd": operation[1]})
            except BudgetExceeded:
                continue
            ids.append(allocation_id)
            estimates[allocation_id] = operation[1]
            continue
        if operation[1] >= len(ids):
            continue
        allocation_id = ids[operation[1]]
        try:
            if operation[0] == "release":
                ledger.release(allocation_id)
                continue
            ledger.bind_receipt(allocation_id, f"receipt-{allocation_id}")
            if operation[0] == "unknown":
                ledger.mark_unknown(allocation_id)
            else:
                same = operation[2] == "same"
                actual = estimates[allocation_id] if same else 0
                ledger.commit(allocation_id, {"usd": actual})
        except ValueError:
            continue


def test_r01_admission_agrees_with_the_reported_remainder_on_integers():
    """P. With integer amounts, ``reserve(v)`` is admitted exactly when
    ``v <= state().remaining()``.

    Domain: every sequence of <= 3 operations (reserve 0, 1 or 2; bind and
    commit the k-th reservation at its estimate or at 0; release it; bind
    and mark it unknown; k in 0..2) under limits {1, 3} (7,232 runs), each
    final state probed with v in 0..4 on a copy of the ledger.
    """
    from openai4s.rl.budget import BudgetExceeded, BudgetLedger

    runs = 0
    for limit in (1, 3):
        for operations in _ledger_sequences((0, 1, 2), 3 + _EXTRA):
            runs += 1
            ledger = BudgetLedger({"usd": limit}, clock_ms=lambda: 0)
            _play(ledger, operations)
            state = ledger.state()
            remaining = state.remaining("usd")
            for probe in range(5):
                copy_ = BudgetLedger.from_snapshot(
                    {"usd": limit},
                    used=state.used,
                    reservations=state.reservations,
                    clock_ms=lambda: 0,
                )
                try:
                    copy_.reserve("probe", {"usd": probe})
                    admitted = True
                except BudgetExceeded:
                    admitted = False
                assert admitted == (probe <= remaining), (limit, operations, probe)
    assert runs >= 7232


def test_r01_admission_agrees_with_the_reported_remainder_on_decimals():
    """P. Limit 0.3 with 0.1 committed: ``remaining()`` used to report
    0.19999999999999998 while ``reserve(0.2)`` was admitted; both now use
    the same exact decimals, and ``remaining()`` reports 0.2."""
    from openai4s.rl.budget import BudgetExceeded, BudgetLedger

    ledger = BudgetLedger({"usd": 0.3}, clock_ms=lambda: 0)
    ledger.reserve("a", {"usd": 0.1})
    ledger.bind_receipt("a", "receipt-a")
    ledger.commit("a", {"usd": 0.1})
    remaining = ledger.state().remaining("usd")
    try:
        ledger.reserve("b", {"usd": 0.2})
        admitted = True
    except BudgetExceeded:
        admitted = False
    assert admitted == (0.2 <= remaining), remaining
    assert remaining == 0.2


def test_r01_admission_agrees_with_the_reported_remainder_on_fractions():
    """P. With fractional amounts, ``reserve(v)`` is admitted exactly when
    ``v <= state().remaining()``, at the remainder itself and at the next
    float above it.

    Domain: every sequence of <= 2 operations (as R01's integer test) over
    amounts {0, 0.1, 0.2, 0.7, 3 * 0.1} under limits {0.3, 0.8, 1e10}, each
    final state probed with 0.1, 0.2, the remainder and the float after it
    on a ledger rebuilt from the state, as a Store snapshot is.
    """
    from openai4s.rl.budget import BudgetExceeded, BudgetLedger

    runs = 0
    for limit in (0.3, 0.8, 1e10):
        for operations in _ledger_sequences((0, 0.1, 0.2, 0.7, 3 * 0.1), 2 + _EXTRA):
            runs += 1
            ledger = BudgetLedger({"usd": limit}, clock_ms=lambda: 0)
            _play(ledger, operations)
            state = ledger.state()
            remaining = state.remaining("usd")
            for probe in (0.1, 0.2, remaining, math.nextafter(remaining, math.inf)):
                copy_ = BudgetLedger.from_snapshot(
                    {"usd": limit},
                    used=state.used,
                    reservations=state.reservations,
                    clock_ms=lambda: 0,
                )
                assert copy_.state().remaining("usd") == remaining
                try:
                    copy_.reserve("probe", {"usd": probe})
                    admitted = True
                except BudgetExceeded:
                    admitted = False
                assert admitted == (probe <= remaining), (limit, operations, probe)
    assert runs >= 3 * 307


def _exact_spend(ledger) -> Decimal:
    """Committed actuals plus outstanding estimates, in exact decimals."""
    total = Decimal(0)
    for reservation in ledger.state().reservations:
        if reservation.state == "committed":
            total += sum(Decimal(str(v)) for v in reservation.actual.values())
        elif reservation.state in {"reserved", "unknown"}:
            total += sum(Decimal(str(v)) for v in reservation.estimated.values())
    return total


def test_r02_the_ledger_never_spends_past_its_limit():
    """P. When no commit exceeds its estimate, committed actuals plus
    outstanding (reserved or unknown) estimates stay within the hard limit,
    summed exactly in decimal from the ledger's own records.

    Domain: every sequence of <= 3 operations (as R01) over amounts
    {0, 0.1, 0.2, 0.7} -- 0.1 + 0.7 rounds down in binary -- under limits
    {0.3, 0.8}: 8,738 runs.
    """
    from openai4s.rl.budget import BudgetLedger

    runs = 0
    for limit in (0.3, 0.8):
        for operations in _ledger_sequences((0, 0.1, 0.2, 0.7), 3 + _EXTRA):
            runs += 1
            ledger = BudgetLedger({"usd": limit}, clock_ms=lambda: 0)
            _play(ledger, operations)
            assert _exact_spend(ledger) <= Decimal(str(limit)), (limit, operations)
    assert runs >= 8738


def test_r02_float_accumulation_never_admits_past_the_limit():
    """P (found here, beyond the inventory). Limit 0.5; commits of 0.1 and
    of a computed ``3 * 0.1`` (0.30000000000000004) used to sum to the float
    0.4, so another 0.1 was admitted: exactly 0.50000000000000004 spent.
    ``used`` is now accumulated in the same exact decimals admission reads,
    so that 0.1 is refused, also by a ledger rebuilt from the state."""
    from openai4s.rl.budget import BudgetExceeded, BudgetLedger

    ledger = BudgetLedger({"usd": 0.5}, clock_ms=lambda: 0)
    for allocation_id, cost in (("a", 0.1), ("b", 3 * 0.1)):
        ledger.reserve(allocation_id, {"usd": cost})
        ledger.bind_receipt(allocation_id, f"receipt-{allocation_id}")
        ledger.commit(allocation_id, {"usd": cost})
    state = ledger.state()
    rebuilt = BudgetLedger.from_snapshot(
        {"usd": 0.5},
        used=state.used,
        reservations=state.reservations,
        clock_ms=lambda: 0,
    )
    for candidate in (ledger, rebuilt):
        with pytest.raises(BudgetExceeded):
            candidate.reserve("c", {"usd": 0.1})
        assert _exact_spend(candidate) <= Decimal("0.5")
    # The stored float is still the nearest one: the format is unchanged.
    assert state.used == {"usd": 0.4}


@pytest.mark.xfail(
    strict=True,
    reason="R02: rl/budget.commit records a measured overrun without re-checking the limit (likely by design: the spend happened)",
)
def test_r02_a_commit_above_its_estimate_stays_within_the_limit():
    """C. Limit 1: reserve 1, then the provider reports 2 actually spent.
    The commit is recorded, ``used`` is 2, and every later reservation is
    refused."""
    from openai4s.rl.budget import BudgetLedger

    ledger = BudgetLedger({"usd": 1}, clock_ms=lambda: 0)
    ledger.reserve("a", {"usd": 1})
    ledger.bind_receipt("a", "receipt-a")
    ledger.commit("a", {"usd": 2})
    assert _exact_spend(ledger) <= Decimal(1)
