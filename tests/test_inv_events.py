"""Invariants of the per-session event stream, settled by enumeration.

Every check drives the real ``WSHub`` with real ``WSConnection`` objects whose
``send_json`` records what would go on the wire. The concurrent proofs use a
small stateless model checker: producer threads run one at a time and give
the turn away only at the points where ``broadcast`` really can be preempted
-- between two broadcasts, and inside the visibility check it makes outside
the hub lock -- and every schedule of those turns is executed.

| id | class | domain (size) |
|---|---|---|
| EVT-SEQ-MONOTONE | P | every schedule of 2 producers x 2 events and one late subscriber (since 0, or the cursor 2) against a subscriber present from the start (2 x 1,078 schedules) |
| EVT-REPLAY-EXACT | P | every stream of 3 events over 9 kinds (729; 4 events, 6,561 at depth 1) x every subscription point x every cursor the stream has reached, with the resume window at its real size and cut to 2 events (8,680 subscriptions); and the late subscriber with cursor 2 of EVT-SEQ-MONOTONE |
| EVT-STALE-CURSOR | P | counter 0..3 x cursor {-1..5} x epoch {none, empty, ours, another, ours upper-cased, ours plus a space} x window {idle, running} (336 subscriptions) |
| EVT-REFUSED-NO-SEQ | P | window {none, running e1, finished e1, running without an id} x 13 event types x execution {none, e1, e2} x status {none, processing} (312 broadcasts) |
"""

from __future__ import annotations

import io
import itertools
import json
import os
import threading
from typing import Any, Callable

from openai4s.server import gateway

_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH") or 0)
ROOT = "root-1"


class _Client(gateway.WSConnection):
    """A real connection whose frames are recorded instead of written."""

    def __init__(self, check: Callable[[str], bool] | None = None) -> None:
        super().__init__(io.BytesIO())
        self.received: list[dict] = []
        self.visibility_check = check

    def send_json(self, obj: dict) -> None:
        self.received.append(json.loads(json.dumps(obj)))

    def close(self) -> None:
        """Close, then join the writer thread the connection started.

        From Python 3.13 a thread that ends unjoined keeps its stack mapped
        until its handle is freed, and a client here sits in a reference
        cycle (the watcher's check closes over the interleaver, whose
        producers hold the hub, which holds the clients), so only the cyclic
        collector frees it. 3.14's incremental collector does so late: in a
        replay of CI's py3.14 row the worker that ran this file kept 34 GB of
        the model checker's 4,312 writer stacks mapped, which glibc 2.43
        merges into one accountable mapping. Under the kernel's default
        overcommit heuristic a fork of a process holding one mapping larger
        than RAM plus swap fails with ENOMEM, which is how that row lost
        test_h24_figure_capture_by_content when it ran on the same worker.
        """
        super().close()
        self._writer.join(timeout=10)


def _subscribe(hub, client, since=0, epoch=None) -> None:
    hub.add(client)
    hub.subscribe(ROOT, client, since, epoch)


def _stream_view(received: list[dict]) -> tuple[dict | None, list[dict]]:
    """The first replay header and every sequenced event, in arrival order."""

    header = next((f for f in received if f.get("type") == "replay_begin"), None)
    events = [f for f in received if "seq" in f]
    return header, events


# --------------------------------------------------------------------------
# a stateless model checker for the hub's preemption points
# --------------------------------------------------------------------------


class _Interleaver:
    """Run named threads one at a time; ``pause()`` hands the turn back."""

    def __init__(self, prefix: list[int]) -> None:
        self.prefix = prefix
        self.decisions: list[tuple[int, int]] = []
        self.errors: list[BaseException] = []
        self._cv = threading.Condition()
        self._running: str | None = None
        self._parked: set[str] = set()
        self._done: set[str] = set()
        self._local = threading.local()
        self._bodies: dict[str, Callable[[], None]] = {}

    def add(self, name: str, body: Callable[[], None]) -> None:
        self._bodies[name] = body

    def pause(self) -> None:
        name = getattr(self._local, "name", None)
        if name is None:
            return
        with self._cv:
            self._running = None
            self._parked.add(name)
            self._cv.notify_all()
            while self._running != name:
                self._cv.wait()
            self._parked.discard(name)

    def _thread(self, name: str) -> None:
        self._local.name = name
        try:
            self.pause()
            self._bodies[name]()
        except BaseException as error:  # noqa: BLE001 - reported by run()
            self.errors.append(error)
        finally:
            with self._cv:
                self._done.add(name)
                self._running = None
                self._cv.notify_all()

    def run(self) -> None:
        names = sorted(self._bodies)
        threads = [
            threading.Thread(target=self._thread, args=(name,), daemon=True)
            for name in names
        ]
        for thread in threads:
            thread.start()
        step = 0
        with self._cv:
            while True:
                settled = self._cv.wait_for(
                    lambda: self._running is None
                    and all(n in self._parked or n in self._done for n in names),
                    timeout=10,
                )
                assert settled, "a managed thread blocked outside a pause point"
                ready = [n for n in names if n in self._parked]
                if not ready:
                    break
                pick = self.prefix[step] if step < len(self.prefix) else 0
                self.decisions.append((len(ready), pick))
                self._running = ready[pick]
                self._cv.notify_all()
                step += 1
        for thread in threads:
            thread.join(timeout=10)
        if self.errors:
            raise self.errors[0]


def _explore(setup: Callable[[_Interleaver], Callable[[], None]]) -> int:
    """Execute every schedule once; ``setup`` returns the per-schedule check."""

    pending: list[list[int]] = [[]]
    schedules = 0
    while pending:
        prefix = pending.pop()
        interleaver = _Interleaver(prefix)
        check = setup(interleaver)
        interleaver.run()
        check()
        schedules += 1
        chosen = [pick for _options, pick in interleaver.decisions]
        for depth in range(len(prefix), len(interleaver.decisions)):
            options, pick = interleaver.decisions[depth]
            for alternative in range(pick + 1, options):
                pending.append(chosen[:depth] + [alternative])
    return schedules


# --------------------------------------------------------------------------
# EVT-SEQ-MONOTONE (+ EVT-REPLAY-EXACT under concurrency)
# --------------------------------------------------------------------------

_P1 = (
    {"type": "frame_update", "status": "processing", "execution_id": "e1"},
    {"type": "text_chunk", "chunk": "a"},
)
_P2 = (
    {"type": "kernel_status", "status": "busy"},
    {"type": "text_chunk", "chunk": "b"},
)


def _concurrent_schedules(since: int) -> tuple[int, int]:
    placed = [0]

    def setup(interleaver: _Interleaver) -> Callable[[], None]:
        hub = gateway.WSHub()
        watcher = _Client(check=lambda _root: (interleaver.pause(), True)[1])
        _subscribe(hub, watcher)
        late = _Client()
        sent: list[dict] = []

        def producer(events):
            def body():
                for index, event in enumerate(events):
                    if index:
                        interleaver.pause()
                    obj = dict(event)
                    sent.append(obj)
                    hub.broadcast(ROOT, obj)

            return body

        interleaver.add("p1", producer(_P1))
        interleaver.add("p2", producer(_P2))
        interleaver.add(
            "q", lambda: _subscribe(hub, late, since, hub.epoch if since else None)
        )

        def check() -> None:
            total = len(_P1) + len(_P2)
            assert sorted(obj["seq"] for obj in sent) == list(range(1, total + 1))
            _header, seen = _stream_view(watcher.received)
            assert [e["seq"] for e in seen] == list(range(1, total + 1))
            by_seq = {e["seq"]: e for e in seen}
            header, got = _stream_view(late.received)
            sequence = [e["seq"] for e in got]
            assert sequence == sorted(set(sequence)), sequence
            if since and not header["gap"]:
                assert sequence == list(range(since + 1, total + 1)), sequence
                assert all(e == by_seq[e["seq"]] for e in got)
                placed[0] += 1
            watcher.close()
            late.close()

        return check

    return _explore(setup), placed[0]


def test_evt_seq_is_one_two_three_in_delivery_order_under_every_schedule():
    """P: seq is 1..n, never reused, and every subscriber sees it increasing.

    Domain: every schedule of two producers broadcasting two events each
    (a turn's ``processing`` then a chunk; an idle kernel status then a
    chunk) and one subscriber joining at any point, against a subscriber
    present from the start, whose visibility check is where ``broadcast`` is
    preempted. Run once with the late subscriber fresh (since 0) and once
    holding the cursor 2 with this daemon's epoch. The early subscriber must
    receive exactly 1..4 in order; the late one a strictly increasing
    sequence, and with a cursor and no gap exactly cursor+1..4 with the same
    payloads the early one saw.
    """

    schedules, _placed = _concurrent_schedules(since=0)
    assert schedules == 1078
    schedules, placed = _concurrent_schedules(since=2)
    assert schedules == 1078 and placed > 0


# --------------------------------------------------------------------------
# EVT-REPLAY-EXACT
# --------------------------------------------------------------------------

_KINDS: dict[str, dict[str, Any]] = {
    "start": {"type": "frame_update", "status": "processing", "execution_id": "e1"},
    "reset": {"type": "text_reset"},
    "chunk": {"type": "text_chunk", "chunk": "t"},
    "kstatus": {"type": "kernel_status", "status": "busy"},
    "cell": {"type": "notebook_cell_chunk", "producing_cell_id": "c1", "chunk": "o"},
    "echo": {
        "type": "text_chunk",
        "block_type": "tool",
        "producing_cell_id": "c1",
        "chunk": "o",
    },
    "stale": {"type": "text_chunk", "chunk": "late", "execution_id": "e0"},
    "done": {"type": "frame_update", "status": "completed", "execution_id": "e1"},
    "draft": {"type": "notebook_cell_draft", "draft_id": "d1", "source": "x"},
}


def _replay_cases(length: int, cap: int | None) -> tuple[int, int]:
    cases = 0
    placed = 0
    for word in itertools.product(_KINDS, repeat=length):
        for position in range(length + 1):
            reference = gateway.WSHub()
            if cap is not None:
                reference._BUFFER_CAP = cap
            for kind in word[:position]:
                reference.broadcast(ROOT, dict(_KINDS[kind]))
            reached = reference._seq.get(ROOT, 0)
            for cursor in range(1, reached + 1):
                hub = gateway.WSHub()
                if cap is not None:
                    hub._BUFFER_CAP = cap
                watcher = _Client()
                _subscribe(hub, watcher)
                for kind in word[:position]:
                    hub.broadcast(ROOT, dict(_KINDS[kind]))
                late = _Client()
                _subscribe(hub, late, cursor, hub.epoch)
                for kind in word[position:]:
                    hub.broadcast(ROOT, dict(_KINDS[kind]))
                _h, truth = _stream_view(watcher.received)
                header, got = _stream_view(late.received)
                assert header is not None
                if not header["gap"]:
                    final = hub._seq.get(ROOT, 0)
                    label = (word, position, cursor, cap)
                    assert [e["seq"] for e in got] == list(
                        range(cursor + 1, final + 1)
                    ), label
                    by_seq = {e["seq"]: e for e in truth}
                    assert all(e == by_seq[e["seq"]] for e in got), label
                    placed += 1
                watcher.close()
                late.close()
                cases += 1
    return cases, placed


def test_evt_replay_is_exactly_the_events_after_the_cursor_or_a_gap():
    """P: a placed cursor receives exactly seq c+1.. with the original payloads.

    Domain: every stream of 3 events over the 9 kinds in ``_KINDS`` (a turn
    start, a reset, a chunk, an idle kernel status, a Cell chunk and its tool
    echo, which coalesce, a stale execution's chunk, which is refused, the
    turn's end, and a draft, which replaces itself), x every point at which a
    second client subscribes x every cursor c in 1..(events numbered so far),
    with this daemon's epoch; once with the resume window at its real size
    and once cut to 2 events so trimming happens. With
    ``OPENAI4S_INV_DEPTH>=1`` streams of 4 events. Unless the replay header
    says ``gap``, the second client must receive exactly c+1..n, each equal
    to what a client subscribed from the start received.
    """

    length = 4 if _DEPTH >= 1 else 3
    total_cases = 0
    total_placed = 0
    for cap in (None, 2):
        cases, placed = _replay_cases(length, cap)
        total_cases += cases
        total_placed += placed
    assert total_placed > 100, "the domain must place some cursors"
    assert total_placed < total_cases, "and declare some gaps"


# --------------------------------------------------------------------------
# EVT-STALE-CURSOR
# --------------------------------------------------------------------------


def test_evt_stale_cursor_is_never_placed_and_zero_always_is():
    """P: another epoch or none is a gap; cursor 0 never is.

    Domain: hub counter 0..3 (advanced by idle kernel status deltas or, for
    a running window, by a turn start and chunks) x cursor in {-1, 0, 1, 2,
    3, 4, 5} x epoch in {none, "", this daemon's, another, this one
    upper-cased, this one with a trailing space} x window {idle, running}
    (336 subscriptions). A cursor from another epoch or none replays nothing;
    a negative cursor or one beyond the counter is a gap as well.
    """

    subscriptions = 0
    for counter, cursor, epoch_kind, running in itertools.product(
        range(4), range(-1, 6), range(6), (False, True)
    ):
        hub = gateway.WSHub()
        if running and counter:
            hub.broadcast(ROOT, dict(_KINDS["start"]))
            for _ in range(counter - 1):
                hub.broadcast(ROOT, dict(_KINDS["chunk"]))
        else:
            for _ in range(counter):
                hub.broadcast(ROOT, dict(_KINDS["kstatus"]))
        assert hub._seq.get(ROOT, 0) == counter
        epoch = (
            None,
            "",
            hub.epoch,
            "0" * len(hub.epoch),
            hub.epoch.upper(),
            hub.epoch + " ",
        )[epoch_kind]
        if epoch_kind in (3, 4) and epoch == hub.epoch:
            epoch = hub.epoch + "X"
        client = _Client()
        _subscribe(hub, client, cursor, epoch)
        header, replayed = _stream_view(client.received)
        label = (counter, cursor, epoch_kind, running)
        assert header is not None and header["epoch"] == hub.epoch, label
        if cursor == 0:
            assert header["gap"] is False, label
        elif epoch != hub.epoch:
            # Not placed at all: the gap is declared and nothing replayed.
            assert header["gap"] is True and replayed == [], label
        elif cursor < 0 or cursor > counter:
            # A cursor this stream never issued cannot be placed either.
            assert header["gap"] is True, label
        client.close()
        subscriptions += 1
    assert subscriptions == 4 * 7 * 6 * 2


# --------------------------------------------------------------------------
# EVT-REFUSED-NO-SEQ
# --------------------------------------------------------------------------

_TYPES = sorted(gateway.WSHub._TURN_SCOPED_TYPES) + [
    "kernel_status",
    "await_permission",
]


def _window(hub: gateway.WSHub, state: str) -> None:
    if state == "running-e1":
        hub.broadcast(ROOT, dict(_KINDS["start"]))
    elif state == "finished-e1":
        hub.broadcast(ROOT, dict(_KINDS["start"]))
        hub.broadcast(ROOT, dict(_KINDS["done"]))
    elif state == "running-anonymous":
        hub.broadcast(ROOT, {"type": "frame_update", "status": "processing"})


def test_evt_a_refused_event_takes_no_number_and_reaches_no_one():
    """P: no sequence number, no delivery, no buffer change -- or all three.

    Domain: window {none, running e1, finished e1, running without an id} x
    the 11 turn-scoped types plus ``kernel_status`` and ``await_permission``
    x execution id {none, e1, e2} x status {none, processing} (312
    broadcasts). Each broadcast either advances the counter by one, is
    delivered once and carries that number, or does none of these and leaves
    the window and the observers untouched. A turn-scoped event naming
    another execution than a running window's, other than a ``processing``
    boundary, is refused.
    """

    refused = accepted = 0
    for state, kind, execution, status in itertools.product(
        ("none", "running-e1", "finished-e1", "running-anonymous"),
        _TYPES,
        (None, "e1", "e2"),
        (None, "processing"),
    ):
        hub = gateway.WSHub()
        _window(hub, state)
        client = _Client()
        _subscribe(hub, client)
        observed: list[dict] = []
        hub.add_event_observer(lambda _root, obj: observed.append(obj))
        before_counter = hub._seq.get(ROOT, 0)
        before_window = json.dumps(hub._live.get(ROOT), sort_keys=True, default=str)
        before_frames = len(client.received)
        obj: dict[str, Any] = {"type": kind}
        if execution is not None:
            obj["execution_id"] = execution
        if status is not None:
            obj["status"] = status
        hub.broadcast(ROOT, obj)
        delta = hub._seq.get(ROOT, 0) - before_counter
        delivered = client.received[before_frames:]
        label = (state, kind, execution, status)
        assert delta in (0, 1), label
        if delta == 0:
            assert delivered == [] and observed == [] and "seq" not in obj, label
            after_window = json.dumps(hub._live.get(ROOT), sort_keys=True, default=str)
            assert after_window == before_window, label
            refused += 1
        else:
            assert [f.get("seq") for f in delivered] == [obj["seq"]], label
            assert obj["seq"] == before_counter + 1 and observed == [obj], label
            accepted += 1
        must_refuse = (
            state == "running-e1"
            and kind in gateway.WSHub._TURN_SCOPED_TYPES
            and execution == "e2"
            and not (kind == "frame_update" and status == "processing")
        )
        if must_refuse:
            assert delta == 0, label
        client.close()
    assert refused and accepted
    assert refused + accepted == 4 * len(_TYPES) * 3 * 2
