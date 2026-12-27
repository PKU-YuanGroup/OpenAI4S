"""Implicit invariants of the kernel protocol, settled as tests.

P = proven by exhaustive enumeration of the real code over the stated finite
domain; S = searched with Hypothesis (a search, not a proof); C = false, with
the minimal counterexample pinned as a strict xfail. ``OPENAI4S_INV_DEPTH``
raises the bound of the depth-bounded proofs for a longer run.

| id  | class | domain, or the counterexample |
|-----|-------|-------------------------------|
| K01 | P | `execute(A)` left early (its `on_chunk` raised, or one non-JSON line on the wire), then `execute(B)`: B gets its own response and A's is dropped, once; a response to a request never sent, or already dropped, is a `KernelProtocolError`; a Cell left while it still calls the host does not swallow the next request (the call is answered between Cells, under no Cell id and under the origin the host bound for the Cell that made it, not the next Cell's; a dispatcher that knows abandoned Cells is told the call is one's) |
| K02 | S+P | JSON objects round-trip through `_readline` (S); 12 lines that are JSON of another type or not JSON at all (`1`, `x`, ...) each raise `KernelProtocolError` (P) |
| K03 | S | `_write_frame` writes one decodable line for any surrogate-free text, weighted towards JSON escapes and line ends (S); for text holding lone surrogates the line is valid UTF-8 and decodes to the frame with each one as U+FFFD (S); a cell printing `'\\udcff'`, or raising with it, keeps its worker |
| K04 | P | stream and capture agree, marker included, for every write sequence with caps 1..4 and totals 0..2*cap+1, the cap itself included; the marker appears exactly when the total passed the cap |
| K05 | P+C | JSON costs at most 6 bytes for every one of the 1,112,064 scalar values (P); a response at its documented field limits (256 x 1,024-char control-character paths in `files_read` and in `files_written`) is dropped (C) |
| K06 | P | the C locale with UTF-8 mode off: the transport writes and reads UTF-8 like the worker, so a frame holding a CJK character round-trips, and a real kernel runs a cell that sends and prints one |
| K07 | P+S | two threads in one Cell, both increments landing before either id is formatted (the schedule that sent `hc-T-2` twice), send two ids (P); 8 threads x 40 calls send 320 distinct ids and each gets its own answer (S) |
| K08 | P+C | a call preceded by k stale responses, k = 0..8, gets its own answer (P); k = 9 raises "protocol desync" (C) |
| K09 | P | model of the frame readers (watchdog cell, direct cell, lifecycle restart, inspector), every interleaving; conformance tests tie each model step to the code |
| K10 | P | 4 ids x 3 methods x 3 arg shapes x 7 dispatcher outcomes, plus the too-deep frame: exactly one response; a dispatcher raising `KeyboardInterrupt`, `SystemExit` or `GeneratorExit`, x the 4 ids: one error response, and the exception still propagates |
| K11 | P+C | 14 dispatcher results: soft failure at the manager iff the Cell raises (P); `{"error": None}` is a soft failure the Cell reads as `None` (C) |
| K12 | P | every sequence of 9 supervisor operations up to depth 4 (7,380; the env var raises the depth): a matching lease always names the current worker incarnation |
| K13 | C | a slot restart that blocks holds the supervisor lock, so `interrupt_if_current` for another language waits for it |
| K14 | P | budgets 0..4 x every feed sequence of chunk sizes {0,1,2,3,5,7} up to depth 4 |
| K15 | P | one or two SIGINTs at each of the 11 arrival points across two Cells (the five handler states), the real handler code |
| K16 | P | every sequence of up to 4 Cells over 7 labels (2,800; the env var raises the depth), plus a run past the 128-tag eviction |
| K17 | P | every sequence of {none, recycle, close} fd events before each of 3 reads |
| K18 | P+S+C | ids over an 8-character alphabet up to length 3, the empty id included, both `ensure_ascii` (P); any text whose frame head fits 4,096 characters (S); 400 astral characters under `ensure_ascii=True`, which no worker writes (C, left open) |
| K19 | P | every byte stream over {a, newline, 0xc3, 0xa9, 0xff} up to length 5, caps 1..4 |

Not settled: K20 (no host call restarts its own kernel) -- see the note at
the end of this file.
"""

from __future__ import annotations

import builtins
import itertools
import json
import linecache
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.kernel import Kernel, KernelBusyError
from openai4s.kernel import manager as manager_mod
from openai4s.kernel import protocol as protocol_mod
from openai4s.kernel import transport as transport_mod
from openai4s.kernel import worker as worker_mod
from openai4s.kernel.errors import (
    KernelProtocolError,
    KernelRestartFailed,
    KernelWorkerExited,
)
from openai4s.kernel.supervisor import KernelSupervisor

#: How far the depth-bounded proofs go. The gate uses the default; set the
#: variable for a longer run.
_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0)


def _depth(default: int) -> int:
    return max(default, _DEPTH)


# ---------------------------------------------------------------------------
# shared fixtures
# ---------------------------------------------------------------------------


class _FrameSink:
    """The worker's protocol stdout as the host would read it.

    ``write`` buffers and ``flush`` emits complete lines, like a TextIOWrapper
    over a pipe, so a frame cut by an exception halfway through its ``write``
    reaches ``lines`` as the corrupt line the host would see. ``during_write``
    runs between the two halves of every write.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self.lines: list[str] = []
        self.during_write = None

    def write(self, text: str) -> int:
        half = len(text) // 2
        self._buffer += text[:half]
        if self.during_write is not None:
            self.during_write(text)
        self._buffer += text[half:]
        return len(text)

    def flush(self) -> None:
        *complete, self._buffer = self._buffer.split("\n")
        self.lines.extend(complete)

    def frames(self) -> list[dict]:
        return [json.loads(line) for line in self.lines]


@pytest.fixture
def wire(monkeypatch):
    """Publish the worker's protocol globals in this process."""

    sink = _FrameSink()
    monkeypatch.setattr(sys, "_openai4s_protocol_stdout", sink, raising=False)
    monkeypatch.setattr(
        sys, "_openai4s_protocol_lock", threading.RLock(), raising=False
    )
    monkeypatch.setattr(
        sys, "_openai4s_host_call_lock", threading.RLock(), raising=False
    )
    return sink


class _LineTransport:
    """A transport that serves fixed lines and records what is written."""

    def __init__(self, lines=()) -> None:
        self.lines = deque(lines)
        self.written: list[str] = []

    def read_line(self) -> str:
        return self.lines.popleft() if self.lines else ""

    def write_line(self, line: str) -> None:
        self.written.append(line)

    def alive(self) -> bool:
        return True


def _bare_kernel(lines=(), dispatcher=None) -> Kernel:
    """A Kernel with only the state its frame reader and host-call servicing use."""

    kernel = Kernel.__new__(Kernel)
    kernel._transport = _LineTransport(lines)
    kernel.dispatcher = dispatcher
    kernel.transport_factory = None
    kernel._sandbox = SimpleNamespace(status=SimpleNamespace(to_dict=dict))
    kernel._inflight_execute_cell_id = None
    kernel.authorization_generation = "kernel:test"
    return kernel


def _no_host(method, args):  # noqa: ARG001 - a dispatcher that answers nothing
    return None


# ---------------------------------------------------------------------------
# K01 -- the response execute returns belongs to the cell it sent
# ---------------------------------------------------------------------------


class _StopReading(Exception):
    pass


def _leave_on_first_chunk(text):  # noqa: ARG001
    raise _StopReading("the caller stopped reading")


@pytest.mark.parametrize("early_exit", ["on_chunk raises", "non-JSON line"])
def test_k01_execute_returns_the_response_of_the_cell_it_sent(tmp_path, early_exit):
    """A cell that left before its response (its ``on_chunk`` raised, or a
    line on the wire could not be read) still gets answered by the worker;
    the next cell discards that answer and returns its own."""

    with Kernel(dispatcher=_no_host, cwd=str(tmp_path)) as kernel:
        if early_exit == "on_chunk raises":
            with pytest.raises(_StopReading):
                kernel.execute(
                    "print('from A')", cell_id="A", on_chunk=_leave_on_first_chunk
                )
        else:
            with pytest.raises(KernelProtocolError):
                kernel.execute(
                    "import sys\n"
                    "sys._openai4s_protocol_stdout.write('not a frame\\n')\n"
                    "sys._openai4s_protocol_stdout.flush()\n"
                    "print('from A')",
                    cell_id="A",
                )
        result = kernel.execute("print('from B')", cell_id="B")
        assert result["id"] == "B"
        assert result["stdout"] == "from B\n"
        assert kernel._stale_responses == 1
        # Discarded once: the next cell is answered directly.
        assert kernel.execute("print('from C')", cell_id="C")["stdout"] == "from C\n"
        assert kernel._stale_responses == 1


_K01_CELL_THAT_CALLS_THE_HOST_LATE = """
import sys, time
worker = next(m for m in list(sys.modules.values())
              if hasattr(m, "_HOST_CALL_WIRE_CAP") and hasattr(m, "host_call"))
print("from A", flush=True)
time.sleep(0.3)
worker.host_call("ping", [])
"""


def test_k01_a_cell_left_while_it_calls_the_host_does_not_swallow_the_next(tmp_path):
    """The caller leaves on the first chunk; the Cell then calls the host
    and waits. A worker in that wait drops every other frame, so the next
    request is sent only after the abandoned Cell was answered and has
    answered: the next Cell runs, and the late call is not counted as its."""

    pings: list[str | None] = []
    running: list[Kernel] = []

    def dispatcher(method, args):  # noqa: ARG001
        if method == "ping":
            pings.append(running[0].executing_cell_id)
        return None

    with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
        running.append(kernel)
        with pytest.raises(_StopReading):
            kernel.execute(
                _K01_CELL_THAT_CALLS_THE_HOST_LATE,
                cell_id="A",
                on_chunk=_leave_on_first_chunk,
            )
        answered: list[dict] = []
        runner = threading.Thread(
            target=lambda: answered.append(
                kernel.execute("print('from B')", cell_id="B")
            ),
            daemon=True,
        )
        runner.start()
        runner.join(30)
        assert not runner.is_alive(), "the next Cell was never answered"
        assert answered[0]["id"] == "B"
        assert answered[0]["stdout"] == "from B\n"
        # Answered once, between Cells: no Cell was running on the host.
        assert pings == [None]
        assert kernel._stale_responses == 1


class _OriginBindingDispatcher:
    """Binds a Cell's origin per thread, as ``HostDispatcher.bind_cell_origin``
    and ``bound_cell_origin`` do, and records the origin each ``ping`` was
    served under."""

    def __init__(self) -> None:
        self._local = threading.local()
        self.served: list[str | None] = []

    @contextmanager
    def bind_cell_origin(self, origin):
        marker = object()
        previous = getattr(self._local, "value", marker)
        self._local.value = origin
        try:
            yield
        finally:
            if previous is marker:
                del self._local.value
            else:
                self._local.value = previous

    def bound_cell_origin(self):
        return getattr(self._local, "value", None)

    def __call__(self, method, args):  # noqa: ARG002
        if method == "ping":
            self.served.append(self.bound_cell_origin())
        return None


class _AbandonedAwareDispatcher(_OriginBindingDispatcher):
    """Also offers ``serving_abandoned_cell``, as ``HostDispatcher`` does."""

    def __init__(self) -> None:
        super().__init__()
        self.abandoned: list[str | None] = []
        self.pings_through_it: list[bool] = []

    @contextmanager
    def serving_abandoned_cell(self, origin):
        self.abandoned.append(origin)
        self._local.abandoned = True
        try:
            with self.bind_cell_origin(origin):
                yield
        finally:
            # Also keeps a bare `yield` from ending this block: isort then
            # reads the Cell source in the string below as imports.
            self._local.abandoned = False

    def __call__(self, method, args):
        if method == "ping":
            self.pings_through_it.append(getattr(self._local, "abandoned", False))
        return super().__call__(method, args)


_K01_CELL_THAT_CALLS_THE_HOST = """
import sys
worker = next(m for m in list(sys.modules.values())
              if hasattr(m, "_HOST_CALL_WIRE_CAP") and hasattr(m, "host_call"))
worker.host_call("ping", [])
print("from B")
"""


@pytest.mark.parametrize(
    "dispatcher_type", [_OriginBindingDispatcher, _AbandonedAwareDispatcher]
)
@pytest.mark.parametrize(
    ("left_origin", "next_origin"),
    [("agent", "user"), ("user", "agent"), (None, "user")],
)
def test_k01_a_late_host_call_is_served_under_its_own_cells_origin(
    tmp_path, left_origin, next_origin, dispatcher_type
):
    """The host binds a Cell's origin around its ``execute`` on the thread
    that reads its frames. A Cell left on its first chunk calls the host
    later, and the frame is read while the next Cell starts, inside that
    Cell's binding. It is served under the origin of the Cell that made it
    (none, when its caller bound none): an agent Cell's
    ``host.exec_background`` does not become a Notebook launch because a
    Notebook Cell came next. The next Cell's own call is served under its
    own. A dispatcher that knows abandoned Cells is told so for the late
    call, and for whatever the worker itself asks of the host for that Cell
    (how much differs by platform), and not for the next Cell's call."""

    dispatcher = dispatcher_type()

    def bound(origin):
        return dispatcher.bind_cell_origin(origin) if origin else nullcontext()

    with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
        with pytest.raises(_StopReading), bound(left_origin):
            kernel.execute(
                _K01_CELL_THAT_CALLS_THE_HOST_LATE,
                origin=left_origin or "agent",
                cell_id="A",
                on_chunk=_leave_on_first_chunk,
            )
        answered: list[dict] = []

        def run_next():
            with bound(next_origin):
                answered.append(
                    kernel.execute(
                        _K01_CELL_THAT_CALLS_THE_HOST,
                        origin=next_origin,
                        cell_id="B",
                    )
                )

        runner = threading.Thread(target=run_next, daemon=True)
        runner.start()
        runner.join(30)
        assert not runner.is_alive(), "the next Cell was never answered"
        assert answered[0]["id"] == "B"
        assert dispatcher.served == [left_origin, next_origin]
        if isinstance(dispatcher, _AbandonedAwareDispatcher):
            assert dispatcher.abandoned
            assert set(dispatcher.abandoned) == {left_origin}
            assert dispatcher.pings_through_it == [True, False]
        # Nothing is kept for a request once it was answered.
        assert kernel._unanswered_origins == {}


_CELL_THAT_LEAVES_A_THREAD = (
    "import os, threading, time\n"
    + _K01_CELL_THAT_CALLS_THE_HOST.replace(
        'worker.host_call("ping", [])\nprint("from B")\n', ""
    )
    + "def until(there):\n"
    "    end = time.time() + 20\n"
    "    while not there() and time.time() < end:\n"
    "        time.sleep(0.01)\n"
    "def answered():\n"
    "    return os.path.exists('answered')\n"
    "def later():\n"
    "    until(lambda: os.path.exists('a-returned'))\n"
    "    open('calling', 'w').close()\n"
    "    worker.host_call('ping', ['thread'])\n"
    "    open('answered', 'w').close()\n"
    "threading.Thread(target=later, daemon=True).start()\n"
)


@pytest.mark.parametrize("reader_leaves", [False, True])
@pytest.mark.parametrize(
    "dispatcher_type", [_OriginBindingDispatcher, _AbandonedAwareDispatcher]
)
def test_k01_a_call_begun_between_cells_is_not_the_next_cells(
    tmp_path, dispatcher_type, reader_leaves
):
    """A thread of an agent's Cell calls the host after that Cell, and the person
    runs the next one. The worker keeps the call until then. Served as that Cell's,
    it would be the person's: ``host.exec_background`` would start what a Stop leaves
    alone. It is served under no origin and no action context, also when the reader
    of the person's Cell leaves before the call and the Cell after it finds it. A
    Cell's own calls are served under the Cell's."""

    class Dispatcher(dispatcher_type):
        def __init__(self) -> None:
            super().__init__()
            self.contexts = []

        @contextmanager
        def bind_action_context(self, context):
            self._local.context = context
            try:
                yield
            finally:
                self._local.context = None

        def __call__(self, method, args):
            if method == "ping":
                self.contexts.append(self._local.context)
            return super().__call__(method, args)

    dispatcher = Dispatcher()
    with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
        with dispatcher.bind_cell_origin("agent"):
            assert (
                kernel.execute(_CELL_THAT_LEAVES_A_THREAD, cell_id="A")["error"] is None
            )
        (tmp_path / "a-returned").touch()
        deadline = time.monotonic() + 20
        while not (tmp_path / "calling").exists():
            assert time.monotonic() < deadline, "the thread never got to its call"
            time.sleep(0.01)
        time.sleep(0.2)
        assert dispatcher.served == []  # Nobody reads between two Cells.
        if reader_leaves:
            read = kernel._readline

            def leave():
                kernel._readline = read
                raise _StopReading

            kernel._readline = leave
            with pytest.raises(_StopReading), dispatcher.bind_cell_origin("user"):
                kernel.execute(
                    "until(lambda: worker._ANSWER_DUE[0] or answered())\n",
                    origin="user",
                    cell_id="left",
                    action_context={"action_id": "left"},
                )
            assert dispatcher.served == []
        with dispatcher.bind_cell_origin("user"):
            cell = kernel.execute(
                "until(answered)\n" + _K01_CELL_THAT_CALLS_THE_HOST,
                origin="user",
                cell_id="B",
                action_context={"action_id": "b"},
            )
        assert cell["error"] is None and cell["stdout"] == "from B\n"
    assert dispatcher.served == [None, "user"]
    assert dispatcher.contexts == [{}, {"action_id": "b"}]
    if dispatcher_type is _AbandonedAwareDispatcher:
        assert dispatcher.pings_through_it == [True, False]


def _response(call_id: str) -> str:
    return json.dumps({"type": "response", "id": call_id, "stdout": call_id}) + "\n"


def test_k01_only_an_abandoned_requests_response_is_discarded():
    """The discard is bounded by what was abandoned: the response to an
    abandoned request is dropped once; a response to a request this kernel
    never sent (or one already dropped) is a protocol error, not the cell's
    result and not a reason to read on forever."""

    kernel = _bare_kernel([_response("A"), _response("B")])
    kernel._unanswered_requests = deque(["A"])
    kernel._protocol_transaction_lock = threading.Lock()
    kernel._action_context_local = threading.local()
    kernel._sinks = None
    kernel.cwd = "."
    with _patched_egress_off():
        assert kernel.execute("x", cell_id="B")["stdout"] == "B"
        assert list(kernel._unanswered_requests) == []
        kernel._transport.lines.extend([_response("A"), _response("C")])
        with pytest.raises(KernelProtocolError, match="'A'"):
            kernel.execute("x", cell_id="C")
    # C left without its answer: C is the one the next reader may drop.
    assert list(kernel._unanswered_requests) == ["C"]


@contextmanager
def _patched_egress_off():
    from openai4s import egress

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(egress, "egress_mode", lambda: "off")
        yield


# ---------------------------------------------------------------------------
# K02 -- every line the manager reads is a JSON object
# ---------------------------------------------------------------------------

_JSON_SCALARS = st.none() | st.booleans() | st.integers() | st.text(max_size=8)
_JSON_VALUES = st.recursive(
    _JSON_SCALARS,
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=8,
)


@given(st.dictionaries(st.text(max_size=6), _JSON_VALUES, max_size=4))
def test_k02_a_json_object_line_comes_back_as_that_object(frame):
    """S (a search, not a proof): any JSON object, written as the worker
    writes it (``ensure_ascii=False``), is what ``Kernel._readline`` returns;
    a blank line is ``{}`` and the end of the stream is ``None``."""

    line = json.dumps(frame, ensure_ascii=False) + "\n"
    kernel = _bare_kernel([line, "   \n"])
    assert kernel._readline() == frame
    assert kernel._readline() == {}
    assert kernel._readline() is None


#: JSON values that are not objects, and lines that are not JSON. The integer
#: and the bare word are the two the gate first found.
_K02_NOT_OBJECTS = [
    "1\n",
    "1.5\n",
    "NaN\n",
    '"text"\n',
    "[]\n",
    '[{"type": "response"}]\n',
    "null\n",
    "true\n",
    "x\n",
    "{\n",
    '{"type": "response"} trailing\n',
    '{"type": "response", "id": "c1"\n',
]


@pytest.mark.parametrize("line", _K02_NOT_OBJECTS)
def test_k02_a_line_that_is_not_an_object_is_never_returned(line):
    """P over 12 lines, JSON values of every other type and broken JSON: the
    reader raises ``KernelProtocolError`` (a protocol error, like a response
    to a request never sent), never a JSONDecodeError and never a value its
    callers would call ``.get`` on; nothing is written back."""

    kernel = _bare_kernel([line])
    with pytest.raises(KernelProtocolError, match="kernel protocol"):
        kernel._readline()
    assert kernel._transport.written == []


# ---------------------------------------------------------------------------
# K03 -- every frame _write_frame accepts can be encoded
# ---------------------------------------------------------------------------


def _strict_utf8_wire(monkeypatch):
    """The worker's protocol stdout exactly: strict UTF-8, line buffered."""

    import io

    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="utf-8", newline="\n", line_buffering=True)
    monkeypatch.setattr(sys, "_openai4s_protocol_stdout", out, raising=False)
    monkeypatch.setattr(
        sys, "_openai4s_protocol_lock", threading.RLock(), raising=False
    )
    return raw


#: Characters JSON must escape or that end a line somewhere, weighted in: the
#: default text strategy drew no newline in the gate's 100 examples, so a
#: writer that let one through raw went unnoticed by this search.
_K03_SPECIAL = st.sampled_from(list('\n\r\t"\\\x00\x1f\x7f\x85  \U0001f600'))


@given(
    text=st.text(st.characters(codec="utf-8") | _K03_SPECIAL, max_size=64),
    kind=st.sampled_from(["stdout_chunk", "log"]),
)
def test_k03_a_frame_of_any_surrogate_free_text_is_one_decodable_line(text, kind):
    """S (a search, not a proof): the UTF-8 codec excludes lone surrogates,
    the one class the strict wire cannot carry (see the tests below), and
    the alphabet is weighted towards characters JSON escapes or that end a
    line. For everything else ``_write_frame`` puts exactly one line on the
    wire and that line decodes to the frame."""

    mp = pytest.MonkeyPatch()
    try:
        raw = _strict_utf8_wire(mp)
        frame = {"type": kind, "id": "c1", "text": text}
        worker_mod._write_frame(frame)
        data = raw.getvalue()
        assert data.endswith(b"\n") and data.count(b"\n") == 1
        assert json.loads(data.decode("utf-8")) == frame
    finally:
        mp.undo()


def test_k03_a_lone_surrogate_frame_is_written(monkeypatch):
    raw = _strict_utf8_wire(monkeypatch)
    worker_mod._write_frame({"type": "stdout_chunk", "id": "c1", "text": "\udcff"})
    assert raw.getvalue().endswith(b"\n")
    assert json.loads(raw.getvalue().decode("utf-8"))["text"] == "\ufffd"


_K03_SURROGATE = st.integers(0xD800, 0xDFFF).map(chr)
_K03_TEXT = st.characters(codec="utf-8") | _K03_SPECIAL


@given(
    text=st.tuples(
        st.text(_K03_TEXT, max_size=24),
        _K03_SURROGATE,
        st.text(_K03_TEXT | _K03_SURROGATE, max_size=24),
    ).map("".join),
    kind=st.sampled_from(["stdout_chunk", "log", "response"]),
)
def test_k03_a_frame_of_text_with_lone_surrogates_is_one_line_of_valid_utf8(text, kind):
    """S (a search, not a proof) over text holding at least one lone
    surrogate (pairs of them included), the class the test above leaves
    out: ``_write_frame`` puts exactly one line of valid UTF-8 on the strict
    wire, and that line decodes to the frame with each surrogate read as
    U+FFFD -- in a value, in the id, or in a key."""

    mp = pytest.MonkeyPatch()
    try:
        raw = _strict_utf8_wire(mp)
        frame = {"type": kind, "id": "c" + text[:3], "text": text, text[:2]: 1}
        worker_mod._write_frame(frame)
        data = raw.getvalue()
        assert data.endswith(b"\n") and data.count(b"\n") == 1
        expected = json.loads(
            worker_mod._LONE_SURROGATE.sub(
                "\ufffd", json.dumps(frame, ensure_ascii=False)
            )
        )
        assert json.loads(data.decode("utf-8")) == expected
    finally:
        mp.undo()


def test_k03_a_cell_printing_a_lone_surrogate_keeps_its_worker(tmp_path):
    """The cell's output, error and the worker all survive an undecodable
    file name: the host reads U+FFFD where the byte was."""

    with Kernel(dispatcher=_no_host, cwd=str(tmp_path)) as kernel:
        printed = kernel.execute("print('\\udcff')")
        assert printed["stdout"] == "\ufffd\n" and printed["error"] is None
        raised = kernel.execute("raise ValueError('bad name \\udcff')")
        assert "bad name \ufffd" in raised["error"]
        assert kernel.execute("print(1)")["stdout"] == "1\n"


# ---------------------------------------------------------------------------
# K04 -- the live stream and the captured stdout agree about truncation
# ---------------------------------------------------------------------------


def _compositions(total: int):
    """Every way to split ``total`` characters into non-empty writes."""

    if total == 0:
        yield ()
        return
    for cuts in itertools.product((False, True), repeat=total - 1):
        sizes, run = [], 1
        for cut in cuts:
            if cut:
                sizes.append(run)
                run = 1
            else:
                run += 1
        sizes.append(run)
        yield tuple(sizes)


def _stream_and_capture(sizes, monkeypatch, cap):
    monkeypatch.setattr(worker_mod, "MAX_OUTPUT", cap)
    chunks: list[str] = []
    monkeypatch.setattr(
        worker_mod._StreamingStdout, "_emit", lambda self, text: chunks.append(text)
    )
    buffer = worker_mod._StreamingStdout("c1")
    # Distinct neighbouring characters, so a misplaced cut would show.
    text = "abcdefghijklmnopqrstuvwxyz" * (sum(sizes) // 26 + 1)
    written = 0
    for size in sizes:
        buffer.write(text[written : written + size])
        written += size
    assert written == sum(sizes)
    return "".join(chunks), buffer.captured()


def test_k04_stream_and_capture_agree_for_every_write_sequence(monkeypatch):
    """P: for caps 1..4 and every split into writes of every total length
    0..2*cap+1, the cap itself included (680 write sequences), the streamed
    text equals the captured text, marker included, and the marker is there
    exactly when the total passed the cap."""

    checked = 0
    for cap in range(1, 5):
        for total in range(0, 2 * cap + 2):
            for sizes in _compositions(total):
                streamed, captured = _stream_and_capture(sizes, monkeypatch, cap)
                assert streamed == captured, (cap, sizes, streamed, captured)
                marked = captured.endswith(worker_mod._TRUNCATION_MARKER)
                assert marked == (total > cap), (cap, sizes, captured)
                checked += 1
    assert checked == 680


@pytest.mark.parametrize("over", [0, 1])
def test_k04_stream_and_capture_agree_at_the_real_cap(monkeypatch, over):
    """At ``MAX_OUTPUT`` characters nothing is dropped, so neither says so;
    one more and both do."""

    streamed, captured = _stream_and_capture(
        (worker_mod.MAX_OUTPUT + over,), monkeypatch, worker_mod.MAX_OUTPUT
    )
    assert streamed == captured
    assert captured.endswith(worker_mod._TRUNCATION_MARKER) == bool(over)


# ---------------------------------------------------------------------------
# K05 -- the frame cap covers every response that obeys its field bounds
# ---------------------------------------------------------------------------


def test_k05_json_costs_at_most_six_bytes_per_character():
    """P over all 1,112,064 Unicode scalar values: ``json.dumps`` with
    ``ensure_ascii=False`` (the worker's call) spends at most
    ``JSON_WORST_BYTES_PER_CHAR`` UTF-8 bytes on one character, and the
    control characters reach it. (worker.py:111-117 says an astral character
    costs twelve; with ``ensure_ascii=False`` it costs four.)"""

    worst = 0
    reached_by = []
    for code_point in range(0x110000):
        if 0xD800 <= code_point <= 0xDFFF:
            continue
        cost = len(json.dumps(chr(code_point), ensure_ascii=False).encode()) - 2
        if cost > worst:
            worst, reached_by = cost, [code_point]
        elif cost == worst:
            reached_by.append(code_point)
    assert worst == protocol_mod.JSON_WORST_BYTES_PER_CHAR
    assert reached_by and all(code_point < 0x20 for code_point in reached_by)
    assert (
        max(
            len(json.dumps(chr(c), ensure_ascii=False).encode()) - 2
            for c in (0x1F600, 0x10FFFF)
        )
        == 4
    )


def _response_at_limits(*, with_files: bool) -> dict:
    text = "\x01" * worker_mod.MAX_OUTPUT
    paths = (
        [
            f"{index:04d}" + "\x01" * (worker_mod._MAX_FILE_READ_PATH_CHARS - 4)
            for index in range(worker_mod._MAX_FILES_READ)
        ]
        if with_files
        else []
    )
    return {
        "type": "response",
        "id": "c1",
        "stdout": text,
        "stderr": text,
        "error": text,
        "interrupted": False,
        "trace": {"error_lineno": 1, "error_call": None},
        "guards": {},
        "files_read": paths,
        "files_written": list(paths),
        "usage": {"wall_s": 0.0, "cpu_s": 0.0, "peak_rss_kb": 0},
    }


def test_k05_text_fields_at_their_caps_fit_the_frame(wire):
    """Control for the C test below: the three text fields at their caps,
    each in the costliest characters, fit; only the 2 MB metadata reserve is
    in question."""

    worker_mod._write_frame(_response_at_limits(with_files=False))
    assert wire.frames()[-1]["stdout"] == "\x01" * worker_mod.MAX_OUTPUT


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="K05: files_read and files_written may each carry 256 x 1,024 "
    "characters (6 bytes apiece in JSON), 3.1 MB together, past the 2 MB "
    "reserve in MAX_FRAME_BYTES (protocol.py:23)",
)
def test_k05_a_response_within_every_field_bound_reaches_the_host(wire):
    response = _response_at_limits(with_files=True)
    worker_mod._write_frame(response)
    delivered = wire.frames()[-1]
    assert delivered["stdout"] == response["stdout"]
    assert delivered["files_read"] == response["files_read"]


# ---------------------------------------------------------------------------
# K06 -- manager and worker use one codec on the protocol pipes
# ---------------------------------------------------------------------------

_K06_CHILD = r"""
import json, sys
from openai4s.kernel.transport import PipeTransport
echo = ("import sys; line = sys.stdin.buffer.readline(); "
        "sys.stdout.buffer.write(line); sys.stdout.buffer.flush()")
transport = PipeTransport([sys.executable, "-c", echo], cwd=None,
                          env={"PATH": "/usr/bin:/bin"})
frame = json.dumps({"type": "execute", "code": "x = '\u4e2d'"},
                   ensure_ascii=False) + "\n"
try:
    transport.write_line(frame)
    print("ok" if transport.read_line() == frame else "garbled")
except Exception as error:
    print(type(error).__name__)
finally:
    transport.close(graceful=False)
"""


#: The whole path: a real Kernel and worker, a cell sending and printing CJK.
_K06_KERNEL_CHILD = r"""
import sys, tempfile
from openai4s.kernel import Kernel
with tempfile.TemporaryDirectory() as cwd:
    try:
        with Kernel(dispatcher=None, cwd=cwd) as kernel:
            result = kernel.execute("print('\u4e2d' * 2)")
        print("ok" if result["stdout"] == "\u4e2d\u4e2d\n" else ascii(result))
    except Exception as error:
        print(type(error).__name__, ascii(str(error))[:200])
"""


def _k06_round_trip(child: str = _K06_CHILD, **env_overrides) -> str:
    env = dict(os.environ, PYTHONCOERCECLOCALE="0", **env_overrides)
    done = subprocess.run(
        [sys.executable, "-c", child],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    return done.stdout.strip() or done.stderr.strip()[-300:]


def test_k06_control_a_utf8_daemon_round_trips_a_cjk_frame():
    """Control for the tests below: under UTF-8 mode the manager's pipe and
    the worker agree, so the harness can see agreement."""

    assert _k06_round_trip(LC_ALL="C", PYTHONUTF8="1") == "ok"


def test_k06_a_daemon_under_the_c_locale_can_send_a_cjk_frame():
    """The C locale with UTF-8 mode off (a minimal container, a service
    unit): the transport's pipes are UTF-8 whatever the locale's codec."""

    assert _k06_round_trip(LC_ALL="C", PYTHONUTF8="0") == "ok"


def test_k06_a_kernel_under_the_c_locale_runs_a_cjk_cell():
    assert _k06_round_trip(_K06_KERNEL_CHILD, LC_ALL="C", PYTHONUTF8="0") == "ok"


# ---------------------------------------------------------------------------
# K07 -- host_call ids are unique within a worker
# ---------------------------------------------------------------------------


def test_k07_two_threads_never_send_the_same_host_call_id(wire, monkeypatch):
    """The interleaving that sent one id twice: both threads increment before
    either formats its id (the clock call sits between the two). The number
    is now read with the increment, so the ids differ."""

    monkeypatch.setattr(worker_mod, "_HOST_CALL_SEQ", 0)
    sent: list[str] = []

    def readline():
        # Inside the host-call lock: the last frame written is this call's.
        call = json.loads(wire.lines[-1])
        sent.append(call["id"])
        return json.dumps({"type": "host_response", "id": call["id"], "data": 1})

    monkeypatch.setattr(worker_mod, "_readline_protocol", readline)

    first_in_clock = threading.Event()
    second_in_clock = threading.Event()
    lock = threading.Lock()
    callers: list[str] = []

    def clock():
        with lock:
            callers.append(threading.current_thread().name)
            order = len(callers)
        if order == 1:
            # The first caller has incremented; hold it here until the second
            # has incremented too. The real clock call sits between the
            # increment and the read that formats the id.
            first_in_clock.set()
            assert second_in_clock.wait(5)
        else:
            second_in_clock.set()
        return 0.0

    monkeypatch.setattr(worker_mod, "time", SimpleNamespace(time=clock))
    first = threading.Thread(target=worker_mod.host_call, args=("m", []), name="a")
    second = threading.Thread(target=worker_mod.host_call, args=("m", []), name="b")
    first.start()
    assert first_in_clock.wait(5)
    second.start()
    first.join(5)
    second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert len(sent) == 2
    assert sent[0] != sent[1], sent


def test_k07_concurrent_callers_get_distinct_ids(wire, monkeypatch):
    """Eight threads, forty calls each, through the real transaction: every
    id sent is distinct, and each call gets the answer sent for its id."""

    monkeypatch.setattr(worker_mod, "_HOST_CALL_SEQ", 0)
    sent: list[str] = []

    def readline():
        call = json.loads(wire.lines[-1])
        sent.append(call["id"])
        return json.dumps(
            {"type": "host_response", "id": call["id"], "data": call["id"]}
        )

    monkeypatch.setattr(worker_mod, "_readline_protocol", readline)
    answers: list[object] = []
    start = threading.Barrier(8)

    def caller():
        start.wait(5)
        for _ in range(40):
            answers.append(worker_mod.host_call("m", []))

    threads = [threading.Thread(target=caller) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)
    assert len(sent) == 320 and len(set(sent)) == 320
    assert sorted(map(str, answers)) == sorted(sent)


# ---------------------------------------------------------------------------
# K08 -- stale host responses ahead of a call
# ---------------------------------------------------------------------------


def _call_after_abandoned(stale: int, wire, monkeypatch):
    """``stale`` calls abandoned while waiting, then one call that waits."""

    monkeypatch.setattr(worker_mod, "_HOST_CALL_SEQ", 0)
    abandoned: list[str] = []
    queue: deque[str] = deque()
    mode = {"abandon": True}

    def readline():
        call_id = json.loads(wire.lines[-1])["id"]
        if mode["abandon"]:
            abandoned.append(call_id)
            # What a Cell that swallows KeyboardInterrupt around a host call
            # leaves behind: the host still answers the call it read.
            raise KeyboardInterrupt
        if not queue:
            queue.extend(
                json.dumps({"type": "host_response", "id": old, "data": "stale"})
                for old in abandoned
            )
            queue.append(
                json.dumps({"type": "host_response", "id": call_id, "data": "mine"})
            )
        return queue.popleft()

    monkeypatch.setattr(worker_mod, "_readline_protocol", readline)
    for _ in range(stale):
        try:
            worker_mod.host_call("m", [])
        except KeyboardInterrupt:
            pass
    mode["abandon"] = False
    return worker_mod.host_call("m", [])


@pytest.mark.parametrize("stale", range(0, 9))
def test_k08_a_call_behind_up_to_eight_stale_answers_gets_its_own(
    stale, wire, monkeypatch
):
    """P over k = 0..8 stale answers queued ahead of the call."""

    assert _call_after_abandoned(stale, wire, monkeypatch) == "mine"


@pytest.mark.xfail(
    strict=True,
    raises=RuntimeError,
    reason="K08: nine abandoned calls leave nine stale answers; the tenth "
    "call discards past _DISCARD_BUDGET = 8 and raises 'protocol desync' on "
    "an intact stream (worker.py:676-689)",
)
def test_k08_a_call_behind_nine_stale_answers_gets_its_own(wire, monkeypatch):
    assert _call_after_abandoned(9, wire, monkeypatch) == "mine"


# ---------------------------------------------------------------------------
# K09 -- one frame reader per worker
# ---------------------------------------------------------------------------
#
# The model: each thread is a list of atomic steps over the session barrier
# B (the gateway's turn lock), the kernel's `_protocol_transaction_lock` K,
# the transport generation, and the set of threads inside a read. A thread
# binds the kernel the session holds when it starts; once the watchdog
# abandons a worker the session moves to a new Kernel object (`abandon` ->
# `slot.kernel = None` -> the next `ensure` builds a new one). A violation is
# two threads reading the same kernel's same transport at once.


def _k09_explore(programs: dict[str, list[tuple]]) -> tuple | None:
    """Every interleaving (BFS over states); the first violation, or None."""

    names = sorted(programs)
    index = {name: i for i, name in enumerate(names)}
    # state: pcs, started, B, K by kernel, gen by kernel, kernel bound by
    # thread, detached, reading
    start = (
        tuple(0 for _ in names),
        frozenset(n for n in names if programs[n][0] != ("await_spawn",)),
        None,
        (None, None),
        (0, 0),
        tuple(None for _ in names),
        False,
        frozenset(),
    )
    seen = {start}
    frontier = deque([start])
    while frontier:
        state = frontier.popleft()
        pcs, started, b, k, gen, bound, detached, reading = state
        for name in names:
            i = index[name]
            pc = pcs[i]
            program = programs[name]
            if pc >= len(program) or name not in started:
                continue
            op = program[pc]
            nxt_pc = pc + 1
            nb, nk, ngen, nbound = b, list(k), list(gen), list(bound)
            ndetached, nreading, nstarted = detached, set(reading), set(started)
            kind = op[0]
            kid = bound[i]
            if kind == "await_spawn":
                pass
            elif kind == "acqB":
                if b is not None:
                    continue
                nb = name
            elif kind == "tryB":
                if b is not None:
                    nxt_pc = op[1]
                else:
                    nb = name
            elif kind == "relB":
                nb = None
            elif kind == "bind":
                nbound[i] = 1 if detached else 0
            elif kind == "inherit":
                nbound[i] = bound[index[op[1]]]
            elif kind == "acqK":
                if k[kid] is not None:
                    continue
                nk[kid] = name
            elif kind == "tryK":
                if k[kid] is not None:
                    nxt_pc = op[1]
                else:
                    nk[kid] = name
            elif kind == "relK":
                nk[kid] = None
            elif kind == "swap":
                ngen[kid] += 1
            elif kind == "read":
                nreading.add((name, kid, gen[kid]))
            elif kind == "unread":
                nreading = {r for r in nreading if r[0] != name}
            elif kind == "spawn":
                nstarted.add(op[1])
            elif kind == "abandon_if_alive":
                child = op[1]
                if pcs[index[child]] < len(programs[child]):
                    ndetached = True
                    nxt_pc = op[2]
            else:  # pragma: no cover - a typo in a program
                raise AssertionError(op)
            readers = [(kid_, g) for _, kid_, g in nreading]
            if len(readers) != len(set(readers)):
                return (name, op, state)
            npcs = list(pcs)
            npcs[i] = nxt_pc
            successor = (
                tuple(npcs),
                frozenset(nstarted),
                nb,
                tuple(nk),
                tuple(ngen),
                tuple(nbound),
                ndetached,
                frozenset(nreading),
            )
            if successor not in seen:
                seen.add(successor)
                frontier.append(successor)
    return None


#: A watchdog Cell: the owner holds the barrier, runs `execute` on a worker
#: thread, and after the timeout restarts only once that thread is gone
#: (watchdog.py:180-184), else abandons the slot.
_K09_OWNER = [
    ("acqB",),
    ("bind",),
    ("spawn", "cell"),
    ("abandon_if_alive", "cell", 7),  # alive: detach, skip to relB
    ("swap",),
    ("read",),
    ("unread",),
    ("relB",),
]
_K09_CELL = [
    ("await_spawn",),
    ("inherit", "owner"),
    ("acqK",),
    ("read",),
    ("unread",),
    ("read",),
    ("unread",),
    ("relK",),
]
#: A lifecycle restart (supervisor.restart -> Kernel.restart): the barrier,
#: then a new transport and its attestation read, with no K.
_K09_RESTART = [("acqB",), ("bind",), ("swap",), ("read",), ("unread",), ("relB",)]
#: The variable inspector: try the barrier, then try K (variable_inspector.py,
#: manager.py:887).
_K09_INSPECT = [
    ("tryB", 7),  # busy: done
    ("bind",),
    ("tryK", 6),  # busy: release B
    ("read",),
    ("unread",),
    ("relK",),
    ("relB",),
]
#: A direct Cell (no watchdog): the barrier, then execute.
_K09_DIRECT = [
    ("acqB",),
    ("bind",),
    ("acqK",),
    ("read",),
    ("unread",),
    ("relK",),
    ("relB",),
]


def test_k09_model_no_two_readers_under_the_caller_discipline():
    """P over every interleaving of the model: a watchdog Cell (owner and
    cell thread), a direct Cell, a lifecycle restart and the inspector; no
    state has two readers on one transport."""

    programs = {
        "owner": _K09_OWNER,
        "cell": _K09_CELL,
        "restart": _K09_RESTART,
        "inspect": _K09_INSPECT,
        "direct": _K09_DIRECT,
    }
    assert _k09_explore(programs) is None


@pytest.mark.parametrize(
    "weakened",
    [
        "restart without the barrier",
        "watchdog restarts a live cell",
        "inspector without the barrier",
    ],
)
def test_k09_model_each_part_of_the_discipline_is_load_bearing(weakened):
    """The model is not vacuous: drop any one rule and it finds two readers."""

    programs = {
        "owner": _K09_OWNER,
        "cell": _K09_CELL,
        "restart": _K09_RESTART,
        "inspect": _K09_INSPECT,
    }
    if weakened == "restart without the barrier":
        programs["restart"] = [("bind",), ("swap",), ("read",), ("unread",)]
    elif weakened == "watchdog restarts a live cell":
        programs["owner"] = [
            ("acqB",),
            ("bind",),
            ("spawn", "cell"),
            ("swap",),
            ("read",),
            ("unread",),
            ("relB",),
        ]
    else:
        programs["inspect"] = [
            ("bind",),
            ("tryK", 5),
            ("read",),
            ("unread",),
            ("relK",),
        ]
    assert _k09_explore(programs) is not None


def test_k09_conformance_execute_holds_k_while_it_reads(tmp_path):
    """The model's cell thread: `acqK` before its first read, `relK` after
    its last. A host call is serviced between two reads, on the reader."""

    # Every host call is recorded with its method: with optional packages
    # installed the worker also asks the host to resolve the files a cell's
    # imports open, so the cell's own call is not the only one.
    observed: list[tuple[str, bool]] = []
    holder: dict[str, Kernel] = {}

    def dispatcher(method, args):  # noqa: ARG001
        held = holder["kernel"]._protocol_transaction_lock.locked()
        observed.append((method, held))
        return "pong"

    with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
        holder["kernel"] = kernel
        assert kernel._protocol_transaction_lock.locked() is False
        result = kernel.execute("print(host._call('ping', []))")
        assert result["error"] is None and result["stdout"] == "pong\n"
        assert kernel._protocol_transaction_lock.locked() is False
    assert [held for method, held in observed if method == "ping"] == [True]
    assert all(held for _method, held in observed)


def test_k09_conformance_inspect_tries_k_and_restart_takes_none(tmp_path):
    """The model's inspector `tryK` (busy at once) and restart's steps with
    no K: with K held elsewhere, inspection refuses and a restart completes."""

    with Kernel(dispatcher=_no_host, cwd=str(tmp_path)) as kernel:
        generation = kernel.generation
        lock = kernel._protocol_transaction_lock
        assert lock.acquire(timeout=5)
        try:
            started = time.monotonic()
            with pytest.raises(KernelBusyError):
                kernel.inspect_variables()
            assert time.monotonic() - started < 1.0
            restarter = threading.Thread(target=kernel.restart, daemon=True)
            restarter.start()
            restarter.join(60)
            assert not restarter.is_alive()
        finally:
            lock.release()
        assert kernel.generation == generation + 1
        assert kernel.is_alive()


def test_k09_conformance_inspector_only_tries_the_barrier():
    """The model's inspector `tryB`: with the session barrier held the
    inspector answers busy and never reaches the kernel."""

    from openai4s.server.variable_inspector import VariableInspectorService

    reached: list[str] = []
    kernel = SimpleNamespace(is_alive=lambda: True)
    state = SimpleNamespace(
        turn_lock=threading.Lock(),
        kernels=SimpleNamespace(
            lease=lambda language: SimpleNamespace(kernel=kernel, generation_id="g"),
            inspect_variables=lambda language, limit: reached.append(language),
        ),
        branch_id="root",
    )
    service = VariableInspectorService(
        state_for=lambda root: state,
        execution_snapshot=lambda root: {},
        recovering=lambda root: False,
        latest_generation=lambda *a, **k: None,
        latest_state_revision=lambda root: 0,
    )
    assert state.turn_lock.acquire(timeout=5)
    try:
        assert service.inspect("root", "python")["state"] == "busy"
    finally:
        state.turn_lock.release()
    assert reached == []


# ---------------------------------------------------------------------------
# K10 -- exactly one host_response per host_call
# ---------------------------------------------------------------------------


class _Refused(Exception):
    pass


def _k10_dispatcher(outcome):
    if outcome == "absent":
        return None

    def dispatcher(method, args):  # noqa: ARG001
        if outcome == "raises":
            raise _Refused("no")
        if outcome == "raises-value":
            raise ValueError("bad")
        if outcome == "interrupt":
            raise KeyboardInterrupt
        return {
            "value": 1,
            "soft": {"error": "soft"},
            "soft-none": {"error": None},
            "none": None,
        }[outcome]

    return dispatcher


_K10_IDS = ["hc-1-1", "", 7, None]
_K10_METHODS = ["ping", "save_artifact", None]
_K10_ARGS = [[], [{"executionCellId": "x", "name": "a"}], "not-a-list"]
_K10_OUTCOMES = [
    "absent",
    "value",
    "soft",
    "soft-none",
    "none",
    "raises",
    "raises-value",
]


def _k10_frame(call_id, method, args):
    frame = {"type": "host_call", "args": args}
    if call_id is not None:
        frame["id"] = call_id
    if method is not None:
        frame["method"] = method
    return frame


def test_k10_every_host_call_gets_exactly_one_response():
    """P over 4 ids (including none and a non-string) x 3 methods (including
    none and a stamped one) x 3 argument shapes x 7 dispatcher outcomes
    (absent, a value, two soft failures, None, two exceptions): one
    ``host_response`` frame, with the call's id (None when it had none)."""

    cases = 0
    for call_id, method, args, outcome in itertools.product(
        _K10_IDS, _K10_METHODS, _K10_ARGS, _K10_OUTCOMES
    ):
        kernel = _bare_kernel(dispatcher=_k10_dispatcher(outcome))
        kernel._service_host_call(_k10_frame(call_id, method, args))
        written = [json.loads(line) for line in kernel._transport.written]
        assert len(written) == 1, (call_id, method, args, outcome)
        assert written[0]["type"] == "host_response"
        assert written[0]["id"] == call_id
        cases += 1
    assert cases == 4 * 3 * 3 * 7


@pytest.mark.parametrize("call_id", ["hc-9-9", ""])
def test_k10_a_frame_too_deep_to_read_gets_exactly_one_response(call_id):
    """The R4-DEEP-1 path: ``_readline`` answers a host_call it cannot
    decode, once, with the call's id -- the empty one too (K18)."""

    depth = 200_000
    line = (
        '{"type": "host_call", "id": '
        + json.dumps(call_id)
        + ', "method": "m", "args": '
        + "[" * depth
        + "]" * depth
        + "}\n"
    )
    kernel = _bare_kernel([line])
    assert kernel._readline() == {}
    written = [json.loads(sent) for sent in kernel._transport.written]
    assert [(f["type"], f["id"]) for f in written] == [("host_response", call_id)]
    assert written[0]["error"] == protocol_mod.UNREADABLE_HOST_CALL


@pytest.mark.parametrize("raised", [KeyboardInterrupt, SystemExit, GeneratorExit])
@pytest.mark.parametrize("call_id", _K10_IDS)
def test_k10_a_dispatcher_raising_keyboard_interrupt_still_answers(raised, call_id):
    """P over the 3 BaseExceptions that are not Exceptions x the 4 ids: the
    worker gets exactly one error answer with the call's id, and the
    exception still reaches the host's caller."""

    def dispatcher(method, args):  # noqa: ARG001
        raise raised()

    kernel = _bare_kernel(dispatcher=dispatcher)
    with pytest.raises(raised):
        kernel._service_host_call(_k10_frame(call_id, "ping", []))
    written = [json.loads(line) for line in kernel._transport.written]
    assert len(written) == 1
    assert written[0]["type"] == "host_response" and written[0]["id"] == call_id
    assert raised.__name__ in written[0]["error"]


_K10_CELL = """
import sys
worker = next(m for m in list(sys.modules.values())
              if hasattr(m, "_HOST_CALL_WIRE_CAP") and hasattr(m, "host_call"))
try:
    worker.host_call("ping", [])
except RuntimeError as error:
    print("answered:", error)
"""


def test_k10_an_interrupted_host_call_leaves_the_kernel_serving(tmp_path):
    """End to end: the interrupt reaches the caller of ``execute``, the
    worker's call is answered (so its Cell ends instead of waiting), and the
    next Cell runs and gets its own result."""

    calls: list[str] = []

    def dispatcher(method, args):  # noqa: ARG001
        # Only the Cell's own call is interrupted: with optional packages
        # installed the worker also asks the host to resolve paths, and those
        # calls are answered as usual.
        calls.append(method)
        if method == "ping":
            raise KeyboardInterrupt
        return "pong"

    with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
        with pytest.raises(KeyboardInterrupt):
            kernel.execute(_K10_CELL, cell_id="A")
        # Unanswered, the worker would still be waiting inside A's host call
        # and B would never run: bounded, so that fails rather than hangs.
        out: dict = {}
        runner = threading.Thread(
            target=lambda: out.update(kernel.execute("print('next')", cell_id="B")),
            daemon=True,
        )
        runner.start()
        runner.join(30)
        wedged = runner.is_alive()
        if wedged:
            kernel.kill_worker()
        assert not wedged, "the next cell hung: the worker never got its answer"
        assert (out["id"], out["stdout"]) == ("B", "next\n")
    assert calls.count("ping") == 1


# ---------------------------------------------------------------------------
# K11 -- manager and worker agree on what a soft failure is
# ---------------------------------------------------------------------------

_K11_RESULTS = [
    1,
    None,
    "text",
    [],
    {},
    {"k": 1},
    {"error": ""},
    {"error": "boom"},
    {"error": 0},
    {"error": False},
    {"error": []},
    {"error": "boom", "k": 1},
    {"error": None, "k": 1},
    pytest.param(
        {"error": None},
        marks=pytest.mark.xfail(
            strict=True,
            raises=AssertionError,
            reason="K11: the manager sends {'error': None} as a soft failure "
            "(error=None); the worker raises only on a non-None error, so "
            "the Cell reads None and the record is lost (manager.py:1214 vs "
            "worker.py:692)",
        ),
    ),
]


@pytest.mark.parametrize("result", _K11_RESULTS)
def test_k11_a_soft_failure_at_the_manager_is_an_error_in_the_cell(
    result, wire, monkeypatch
):
    """P over 14 dispatcher results: the real manager services the real
    worker's call; the Cell raises iff the manager classified the result as
    a soft failure, and otherwise receives exactly the result."""

    kernel = _bare_kernel(dispatcher=lambda method, args: result)

    def readline():
        kernel._service_host_call(json.loads(wire.lines[-1]))
        return kernel._transport.written.pop()

    monkeypatch.setattr(worker_mod, "_readline_protocol", readline)
    manager_soft = isinstance(result, dict) and set(result) == {"error"}
    try:
        received = worker_mod.host_call("probe", [])
    except RuntimeError:
        assert manager_soft, result
    else:
        assert not manager_soft, result
        assert received == result


# ---------------------------------------------------------------------------
# K12 -- a lease matches only the worker incarnation it was issued for
# ---------------------------------------------------------------------------


class _Incarnated:
    """A worker double whose `restart` is a new incarnation."""

    made = 0

    def __init__(self) -> None:
        _Incarnated.made += 1
        self.serial = _Incarnated.made
        self.incarnation = 0
        self.alive = True
        self.restart_outcome = "ok"

    def is_alive(self) -> bool:
        return self.alive

    def restart(self) -> None:
        if self.restart_outcome == "raises":
            self.alive = False
            raise KernelRestartFailed("spawn failed")
        self.incarnation += 1
        self.alive = self.restart_outcome == "ok"

    def interrupt(self):
        return True

    def kill_worker(self) -> None:
        self.alive = False

    def shutdown(self) -> None:
        self.alive = False


def _k12_identity(kernel):
    return None if kernel is None else (kernel.serial, kernel.incarnation)


_K12_OPS = (
    "ensure-a",
    "ensure-b",
    "restart",
    "restart-raises",
    "restart-if-latest",
    "restart-if-oldest",
    "abandon-if-latest",
    "stop",
    "worker-dies",
)


def _k12_apply(supervisor, op, leases):
    factory = _Incarnated
    slot = supervisor._slots.get("python")
    current = slot.kernel if slot is not None else None
    try:
        if op == "ensure-a":
            return supervisor.ensure("python", "a", factory)
        if op == "ensure-b":
            return supervisor.ensure("python", "b", factory)
        if op in ("restart", "restart-raises"):
            if current is not None and op == "restart-raises":
                current.restart_outcome = "raises"
            return supervisor.restart("python")
        if op == "restart-if-latest" and leases:
            return supervisor.restart_if_current(leases[-1][0])
        if op == "restart-if-oldest" and leases:
            return supervisor.restart_if_current(leases[0][0])
        if op == "abandon-if-latest" and leases:
            supervisor.abandon_if_current(leases[-1][0])
        elif op == "stop":
            supervisor.stop("python")
        elif op == "worker-dies" and current is not None:
            current.alive = False
    except (KernelRestartFailed, RuntimeError):
        pass
    return None


def _k12_check(supervisor, leases, history):
    slot = supervisor._slots.get("python")
    generation = slot.generation if slot is not None else -1
    identity = _k12_identity(slot.kernel) if slot is not None else None
    previous_generation, previous_identity = history[-1]
    assert generation >= previous_generation
    if identity is not None and identity != previous_identity:
        assert generation > previous_generation
    history.append((generation, identity))
    for lease, issued_identity in leases:
        matches = KernelSupervisor._matches(slot, lease)
        if matches:
            # ABA safety: a matching lease names the current incarnation.
            assert issued_identity == identity
        if lease.generation == generation and lease.kernel is slot.kernel:
            assert matches


def test_k12_a_matching_lease_always_names_the_current_worker():
    """P over every sequence of the 9 supervisor operations (ensure under two
    keys, restart, a failing restart, restart_if_current for the newest and
    the oldest lease, abandon, stop, the worker dying) up to depth 4
    (9^4 = 6,561 sequences; ``OPENAI4S_INV_DEPTH`` raises it): the slot
    generation never decreases and rises whenever the worker incarnation
    changes, and a lease matches exactly while its incarnation is current."""

    depth = _depth(4)
    sequences = 0
    for length in range(1, depth + 1):
        for ops in itertools.product(_K12_OPS, repeat=length):
            supervisor = KernelSupervisor()
            leases: list = []
            history = [(-1, None)]
            for op in ops:
                lease = _k12_apply(supervisor, op, leases)
                if lease is not None:
                    leases.append((lease, _k12_identity(lease.kernel)))
                _k12_check(supervisor, leases, history)
            sequences += 1
    assert sequences == sum(len(_K12_OPS) ** n for n in range(1, depth + 1))


# ---------------------------------------------------------------------------
# K13 -- the supervisor lock is not held across a blocking restart
# ---------------------------------------------------------------------------


class _SlowRestart(_Incarnated):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def restart(self) -> None:
        self.entered.set()
        self.release.wait(10)
        super().restart()


@pytest.mark.stubbed_backend
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="K13: restart_if_current calls Kernel.restart (close 3+2+2 s, spawn, "
    "15 s handshake) under the supervisor RLock, so a Stop for the R slot "
    "waits for the Python restart (supervisor.py:424-497)",
)
def test_k13_a_stop_is_not_held_up_by_another_slots_restart():
    supervisor = KernelSupervisor()
    python = _SlowRestart()
    python_lease = supervisor.ensure("python", None, lambda: python)
    r_lease = supervisor.ensure("r", None, _Incarnated)
    restarter = threading.Thread(
        target=supervisor.restart_if_current, args=(python_lease,), daemon=True
    )
    restarter.start()
    try:
        assert python.entered.wait(5)
        stopper = threading.Thread(
            target=supervisor.interrupt_if_current, args=(r_lease,), daemon=True
        )
        stopper.start()
        stopper.join(0.2)
        assert not stopper.is_alive()
    finally:
        python.release.set()
        restarter.join(5)


# ---------------------------------------------------------------------------
# K14 -- the stderr tail conserves what it saw
# ---------------------------------------------------------------------------


def test_k14_the_stderr_tail_keeps_the_last_bytes_and_counts_the_rest():
    """P over budgets 0..4 and every sequence of chunk sizes {0,1,2,3,5,7} up
    to depth 4 (5 x 1,555 sequences): after every feed the tail holds exactly
    the last min(budget, seen) bytes, and seen = retained + dropped."""

    sizes = (0, 1, 2, 3, 5, 7)
    checked = 0
    for budget in range(0, 5):
        for length in range(0, 5):
            for chunks in itertools.product(sizes, repeat=length):
                tail = manager_mod._StderrTail(budget)
                fed = b""
                for size in chunks:
                    data = bytes((len(fed) + i) % 251 for i in range(size))
                    tail.feed(data)
                    fed += data
                    assert tail.retained_bytes == min(budget, len(fed))
                    assert tail.seen_bytes == tail.retained_bytes + tail.dropped_bytes
                    assert bytes(tail._buf) == fed[len(fed) - tail.retained_bytes :]
                    assert tail.truncated == (tail.dropped_bytes > 0)
                checked += 1
    assert checked == 5 * sum(len(sizes) ** n for n in range(0, 5))


# ---------------------------------------------------------------------------
# K15 -- one SIGINT ends exactly one cell and never the worker
# ---------------------------------------------------------------------------

#: Arrival points, in the order a Cell reaches them, and whether a signal
#: there is owed to the Cell. One per handler state: the swallow handler
#: (idle, after the finally), armed before user code, inside user code,
#: inside a protocol write from user code, armed after user code.
_K15_POINTS = {
    "idle-before": False,
    "armed": True,
    "guard-before": True,
    "compile": True,
    "user-write": True,
    "user": True,
    "finally": False,
    "guard-after": False,
    "attest": False,
    "response-write": False,
    "idle-after": False,
}
_K15_CELL = "print('before')\n__probe__('user')\nprint('after')\n"


@pytest.fixture
def worker_in_process(monkeypatch, wire):
    """Run `_run_cell` here, as the worker's main loop would."""

    from openai4s.kernel import guards, provenance

    previous = signal.getsignal(signal.SIGINT)
    monkeypatch.setattr(worker_mod, "_LIVE_TAGS", [])
    monkeypatch.setattr(worker_mod, "_CELL_SEQ", 0)
    monkeypatch.setattr(
        worker_mod, "_NS", {"__name__": "__openai4s__", "__builtins__": builtins}
    )
    for flag in ("_in_user_code", "_sigint_delivered", "_sigint_pending"):
        monkeypatch.setattr(worker_mod, flag, [False])
    state = {"plan": {}, "cell": 0}

    def deliver(point: str) -> None:
        for _ in range(state["plan"].pop((state["cell"], point), 0)):
            handler = signal.getsignal(signal.SIGINT)
            assert callable(handler) and handler is not signal.default_int_handler
            handler(signal.SIGINT, None)

    def wrap(owner, name, point):
        original = getattr(owner, name)

        def wrapped(*args, **kwargs):
            deliver(point)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapped)

    wrap(provenance, "set_cell_id", "armed")
    wrap(guards.GuardBundle, "before_cell", "guard-before")
    wrap(worker_mod, "_compile_cell", "compile")
    wrap(worker_mod, "_take_files_written", "finally")
    wrap(guards.GuardBundle, "after_cell", "guard-after")
    wrap(worker_mod, "_complete_skill_sidecar_attestations", "attest")

    def during_write(text: str) -> None:
        kind = json.loads(text)["type"]
        deliver("user-write" if kind == "stdout_chunk" else "response-write")

    wire.during_write = during_write

    def run(plan: dict) -> list[dict]:
        """Two Cells and their response writes; the worker must survive."""

        state["plan"] = dict(plan)
        worker_mod._disarm_sigint()
        results = []
        for cell in (1, 2):
            state["cell"] = cell
            worker_mod._NS["__probe__"] = deliver
            deliver("idle-before")
            response = worker_mod._run_cell(
                _K15_CELL, f"c{cell}", kernel_mode="jupyter"
            )
            worker_mod._write_frame(response)
            deliver("idle-after")
            results.append(response)
        assert not state["plan"], f"arrival points never reached: {state['plan']}"
        return results

    try:
        yield run
    finally:
        signal.signal(signal.SIGINT, previous)
        for tag in worker_mod._LIVE_TAGS:
            linecache.cache.pop(tag, None)


def _k15_check(results, plan, wire):
    # Every line on the wire is a whole frame.
    frames = wire.frames()
    for cell, response in enumerate(results, start=1):
        owed = any(
            _K15_POINTS[point] and n for (c, point), n in plan.items() if c == cell
        )
        assert response["interrupted"] is owed, (plan, cell, response)
        chunks = "".join(
            f["text"]
            for f in frames
            if f["type"] == "stdout_chunk" and f["id"] == f"c{cell}"
        )
        if owed:
            assert response["error"] == "Interrupted"
            assert "after" not in chunks
        else:
            assert response["error"] is None
            assert chunks == "before\nafter\n"
    wire.lines.clear()


def _k15_reachable(plan: dict) -> dict:
    """Drop the arrivals an earlier owed signal unwinds past.

    An owed signal ends the Cell's user code; the user-code points after it
    (`user-write`, then `user`) are never reached. Every other point is.
    """

    points = list(_K15_POINTS)
    reachable = {}
    for (cell, point), count in plan.items():
        if point in ("user-write", "user") and any(
            _K15_POINTS[other] and points.index(other) < points.index(point)
            for (c, other) in plan
            if c == cell and other != point
        ):
            continue
        reachable[(cell, point)] = count
    return reachable


def test_k15_one_signal_at_any_point_ends_at_most_its_own_cell(worker_in_process, wire):
    """P over one SIGINT at each of the 11 arrival points of either of two
    Cells (22 runs). The handler installed at that moment runs at that point,
    as CPython runs a Python-level handler between bytecodes; the points are
    one or more per handler state (swallowing, armed before user code, in
    user code, in a protocol write from user code, armed after user code),
    which is all the handler reads. Owed points end their Cell with
    interrupted=True before the next statement; the others end nothing,
    including the next Cell (a latch left at a Cell's end is discarded by the
    next arm, worker.py:833-834); no KeyboardInterrupt escapes; every frame
    on the wire is whole."""

    for cell in (1, 2):
        for point in _K15_POINTS:
            plan = {(cell, point): 1}
            _k15_check(worker_in_process(plan), plan, wire)


def test_k15_two_signals_still_end_at_most_one_cell(worker_in_process, wire):
    """P over every unordered pair of arrival points in the first Cell, the
    same point twice included (66 runs): a second signal while the first
    unwinds is swallowed and the next Cell is untouched."""

    points = list(_K15_POINTS)
    runs = 0
    for i, first in enumerate(points):
        for second in points[i:]:
            plan = {(1, first): 1}
            plan[(1, second)] = plan.get((1, second), 0) + 1
            reachable = _k15_reachable(plan)
            _k15_check(worker_in_process(reachable), reachable, wire)
            runs += 1
    assert runs == len(points) * (len(points) + 1) // 2


# ---------------------------------------------------------------------------
# K16 -- live cell tags are unique
# ---------------------------------------------------------------------------

_K16_LABELS = (None, "1", "12", "١٢", "x", "0", "1234567890")


def test_k16_every_live_cell_tag_is_unique(worker_in_process):
    """P over every sequence of up to 4 Cells (``OPENAI4S_INV_DEPTH`` raises
    it) over 7 labels (none, digits, Arabic-Indic digits, a non-digit, ten
    digits): after each Cell its tag is registered and every live tag is
    distinct."""

    depth = _depth(4)
    worker_mod._disarm_sigint()
    sequences = 0
    for length in range(1, depth + 1):
        for labels in itertools.product(_K16_LABELS, repeat=length):
            for tag in worker_mod._LIVE_TAGS:
                linecache.cache.pop(tag, None)
            worker_mod._LIVE_TAGS.clear()
            for n, label in enumerate(labels):
                response = worker_mod._run_cell(
                    "pass", f"c{n}", kernel_mode="jupyter", label=label
                )
                assert response["error"] is None
                assert len(set(worker_mod._LIVE_TAGS)) == len(worker_mod._LIVE_TAGS)
                assert len(worker_mod._LIVE_TAGS) == n + 1
            sequences += 1
    assert sequences == sum(len(_K16_LABELS) ** n for n in range(1, depth + 1))


def test_k16_tags_stay_unique_across_the_eviction(worker_in_process):
    """Past ``_MAX_CACHED_CELLS`` the oldest tags are evicted; a label reused
    300 times still never shares a live tag."""

    worker_mod._disarm_sigint()
    for n in range(300):
        worker_mod._run_cell("pass", f"c{n}", kernel_mode="jupyter", label="7")
        live = worker_mod._LIVE_TAGS
        assert len(set(live)) == len(live) <= worker_mod._MAX_CACHED_CELLS


# ---------------------------------------------------------------------------
# K17 -- the protocol IN stream is rebuilt at most once
# ---------------------------------------------------------------------------


@contextmanager
def _protocol_in():
    """A protocol pipe, its reserve dup and a foreign pipe, published as the
    worker publishes them. The first wrapper does not own its fd, so a parked
    wrapper can never close an fd number reused later; every fd is closed
    exactly once on the way out."""

    proto_r, proto_w = os.pipe()
    foreign_r, foreign_w = os.pipe()
    reserve = os.dup(proto_r)
    stream = os.fdopen(
        proto_r, "r", buffering=1, encoding="utf-8", newline="\n", closefd=False
    )
    patch = pytest.MonkeyPatch()
    patch.setattr(sys, "_openai4s_protocol_stdin", stream, raising=False)
    patch.setattr(
        sys, "_openai4s_protocol_ident", worker_mod._fd_ident(proto_r), raising=False
    )
    patch.setattr(sys, "_openai4s_proto_in_reserve", reserve, raising=False)
    patch.setattr(sys, "_openai4s_parked_wrappers", [], raising=False)
    try:
        yield SimpleNamespace(write=proto_w, foreign_r=foreign_r, foreign_w=foreign_w)
    finally:
        to_close = {proto_r, proto_w, foreign_r, foreign_w, reserve}
        current = sys._openai4s_protocol_stdin
        if current is not stream:  # a rebuilt wrapper owns its fd
            to_close.discard(current.fileno())
            try:
                current.close()
            except OSError:
                pass
        for fd in to_close:
            try:
                os.close(fd)
            except OSError:
                pass
        patch.undo()


def test_k17_the_protocol_in_stream_is_rebuilt_at_most_once():
    """P over every sequence of fd events in {none, recycle (another file
    dup2'd onto the protocol fd), close} before each of up to 3 reads (40
    sequences), one protocol line in flight per read as on the real pipe: a
    read returns the next protocol line or raises; it never returns a foreign
    line; the reserve is spent by the first rebuild and a later mismatch
    raises instead of rebuilding again."""

    events = ("none", "recycle", "close")
    sequences = 0
    for length in range(0, 4):
        for plan in itertools.product(events, repeat=length):
            with _protocol_in() as pipes:
                rebuilds = 0
                for n, event in enumerate(plan):
                    os.write(pipes.foreign_w, b"FOREIGN\n")
                    os.write(pipes.write, f"P{n}\n".encode())
                    fd = sys._openai4s_protocol_stdin.fileno()
                    if event == "recycle":
                        os.dup2(pipes.foreign_r, fd)
                    elif event == "close":
                        os.close(fd)
                    had_reserve = sys._openai4s_proto_in_reserve is not None
                    try:
                        line = worker_mod._readline_protocol()
                    except RuntimeError as error:
                        assert event != "none" and not had_reserve, (plan, n)
                        assert "no reserve fd" in str(error)
                        break
                    assert line == f"P{n}\n", (plan, n, line)
                    if event != "none":
                        rebuilds += 1
                        assert had_reserve
                        assert sys._openai4s_proto_in_reserve is None
                assert rebuilds <= 1
            sequences += 1
    assert sequences == sum(3**n for n in range(0, 4))


# ---------------------------------------------------------------------------
# K18 -- an unreadably deep host_call still yields its id
# ---------------------------------------------------------------------------

_K18_HEAD = len('{"type": "host_call", "id": ')


def _k18_line(call_id: str, ensure_ascii: bool) -> str:
    return json.dumps(
        {"type": "host_call", "id": call_id, "method": "m", "args": [[1]]},
        ensure_ascii=ensure_ascii,
    )


def test_k18_the_id_of_every_short_frame_is_recovered():
    """P over every id up to length 3, the empty one included, over the
    alphabet {a, quote, backslash, newline, NUL, e-acute, an emoji, slash}
    (585 ids) with ``ensure_ascii`` both ways: ``unreadable_host_call``
    returns the id -- the one ``_service_host_call`` would answer with."""

    alphabet = ["a", '"', "\\", "\n", "\x00", "é", "\U0001f600", "/"]
    ids = 0
    for length in range(0, 4):
        for chars in itertools.product(alphabet, repeat=length):
            call_id = "".join(chars)
            for ensure_ascii in (False, True):
                line = _k18_line(call_id, ensure_ascii)
                assert protocol_mod.unreadable_host_call(line) == call_id
            ids += 1
    assert ids == 1 + 8 + 64 + 512


@given(call_id=st.text(max_size=600), ensure_ascii=st.booleans())
def test_k18_any_id_whose_head_fits_the_window_is_recovered(call_id, ensure_ascii):
    """S (a search, not a proof): any id whose encoded frame head fits the
    4,096-character window."""

    encoded = json.dumps(call_id, ensure_ascii=ensure_ascii)
    if _K18_HEAD + len(encoded) > 4096:
        return
    line = _k18_line(call_id, ensure_ascii)
    assert protocol_mod.unreadable_host_call(line) == call_id


@pytest.mark.parametrize(
    ("call_id", "ensure_ascii"),
    [
        # Answered with its id like any readable call with that id.
        pytest.param("", False),
        pytest.param("", True),
        # Left open: no worker writes host-call frames with `ensure_ascii`
        # (the Python worker writes UTF-8, the R worker writes none), and the
        # window is a bound on the scan, so how long an escaped id it should
        # cover is not something the code says.
        pytest.param(
            "\U0001f600" * 400,
            True,
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="K18: the 4,096-character window counts encoded "
                "characters; 400 astral characters escape to 4,800 "
                "(protocol.py:48)",
            ),
        ),
    ],
)
def test_k18_the_statements_domain_includes_these_ids(call_id, ensure_ascii):
    assert (
        protocol_mod.unreadable_host_call(_k18_line(call_id, ensure_ascii)) == call_id
    )


# ---------------------------------------------------------------------------
# K19 -- a remote line is bounded, whole and exactly decoded
# ---------------------------------------------------------------------------


class _Socket:
    def __init__(self, data: bytes) -> None:
        import io

        self._data = data
        self._io = io

    def makefile(self, mode, **kwargs):  # noqa: ARG002
        if mode == "rb":
            return self._io.BufferedReader(self._io.BytesIO(self._data))
        return self._io.StringIO()


def test_k19_a_remote_line_is_bounded_whole_and_exact(monkeypatch):
    """P over every byte stream over {a, newline, 0xc3, 0xa9, 0xff} up to
    length 5 (3,906 streams) and caps 1..4: each line read is at most the cap
    in bytes and is exactly the next bytes of the stream, decoded strictly; a
    line that ends early is the last before EOF; a line over the cap or with
    invalid UTF-8 refuses the connection instead; with no refusal the lines
    are the whole stream."""

    alphabet = (b"a", b"\n", b"\xc3", b"\xa9", b"\xff")
    streams = 0
    for cap in range(1, 5):
        monkeypatch.setattr(transport_mod, "MAX_LINE_BYTES", cap)
        for length in range(0, 6):
            for parts in itertools.product(alphabet, repeat=length):
                data = b"".join(parts)
                transport = transport_mod.OutboundTcpTransport(_Socket(data))
                consumed = 0
                while True:
                    try:
                        line = transport.read_line()
                    except transport_mod.WorkerConnectionRefused:
                        # Refused only for a line with no newline inside the
                        # cap, or one that is not UTF-8.
                        assert not transport.alive()
                        rest = data[consumed:]
                        newline = rest.find(b"\n")
                        end = len(rest) if newline < 0 else newline + 1
                        segment = rest[: min(cap, end)]
                        over = len(segment) >= cap and not segment.endswith(b"\n")
                        try:
                            segment.decode("utf-8")
                            invalid = False
                        except UnicodeDecodeError:
                            invalid = True
                        assert over or invalid, (cap, data, consumed)
                        break
                    if line == "":
                        assert consumed == len(data)
                        break
                    raw = line.encode("utf-8")
                    assert len(raw) <= cap
                    assert data[consumed : consumed + len(raw)] == raw
                    consumed += len(raw)
                    assert raw.endswith(b"\n") or consumed == len(data)
                streams += 1
    assert streams == 4 * sum(5**n for n in range(0, 6))


# ---------------------------------------------------------------------------
# K20 -- not settled
# ---------------------------------------------------------------------------
#
# "No host call serviced on a kernel's reader thread restarts, shuts down or
# re-executes that same kernel synchronously." Holding it needs every Host
# method reachable from `HostDispatcher.__call__` (the control and dynamic
# tools at host_dispatch.py:2872, 2888 and 3923 among them) audited for a path
# to `Kernel.restart`, `Kernel.shutdown` or `Kernel.execute` on the calling
# kernel. A runtime test cannot stand in for that audit: the violating call
# re-enters a non-reentrant lock, so the test of a violation is a deadlock.
