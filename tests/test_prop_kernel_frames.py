"""Property tests for the kernel protocol's edges, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
frame reader, the id-routed `host_response` and the host-call lock are used
as they are -- nothing here stubs them; a bare `Kernel` gets only a fake
transport.

| bug class | property | fixes |
|-----------|----------|-------|
| a value nested too deep for a reader escapes as RecursionError | `test_every_reader_turns_a_value_too_deep_into_its_refusal` | e22cd488d, a1dbdbbab, fcfa0f172, c82c02d20, 0958c15ec |
| an outbound frame the host cannot take hangs or desynchronises it | `test_every_frame_the_worker_writes_is_one_bounded_line_that_keeps_its_answer` | 92501a47f, c6fb62468 |
| an exit status means different things per sandbox backend | `test_a_worker_killed_by_a_signal_reads_the_same_on_every_backend` | 54beb124c |
| a failed handshake does not say what came back | `test_a_failed_handshake_says_what_came_back` | ce5d2965e, b711f620b |
| a Cell forges the Cell a version is attributed to | `test_the_cell_a_version_names_is_the_one_the_host_was_running` | 45bcdd7ef, 9d3bb486d |
| answering a host call to a dead worker raises out of execute | `test_answering_a_host_call_to_a_worker_that_died_never_raises` | 88ece2dd9 |
"""

from __future__ import annotations

import json
import sys
import threading
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import code_evidence
from openai4s.kernel import Kernel
from openai4s.kernel import protocol as protocol_mod
from openai4s.kernel import recovery
from openai4s.kernel import worker as worker_mod
from openai4s.sdk import delegation as sdk_delegation
from openai4s.sdk.host import decode_args
from openai4s.security.sandbox import KernelSandbox

# ---------------------------------------------------------------------------
# a bare kernel over a scripted transport
# ---------------------------------------------------------------------------


class _Process:
    def __init__(self, returncode):
        self.pid = 4242
        self._returncode = returncode

    def wait(self, timeout=None):  # noqa: ARG002 - Popen's signature
        if isinstance(self._returncode, BaseException):
            raise self._returncode
        return self._returncode


class _ScriptedTransport:
    """Serves fixed lines (or raises), records what the host writes."""

    def __init__(self, lines=(), *, read_error=None, write_error=None, code=None):
        self.lines = deque(lines)
        self.read_error = read_error
        self.write_error = write_error
        self.written: list[str] = []
        self.process = _Process(code)
        self.closed = False

    def read_line(self) -> str:
        if self.lines:
            return self.lines.popleft()
        if self.read_error is not None:
            raise self.read_error
        return ""

    def write_line(self, line: str) -> None:
        if self.write_error is not None:
            raise self.write_error
        self.written.append(line)

    def alive(self) -> bool:
        return not self.closed

    def kill(self) -> None:
        self.closed = True

    def close(self, graceful=True) -> None:  # noqa: ARG002
        self.closed = True


def _bare_kernel(transport, *, dispatcher=None, sandbox=None) -> Kernel:
    kernel = Kernel.__new__(Kernel)
    kernel._transport = transport
    kernel.dispatcher = dispatcher
    kernel.transport_factory = None
    kernel.argv = None
    kernel._sandbox = sandbox or SimpleNamespace(status=SimpleNamespace(to_dict=dict))
    kernel._inflight_execute_cell_id = None
    kernel.authorization_generation = "kernel:test"
    kernel._skill_sidecar_attestation_key = b"k" * 16
    kernel._stderr_tail = []
    return kernel


# ---------------------------------------------------------------------------
# a value too deep for a reader gets the reader's refusal
# ---------------------------------------------------------------------------

_DEPTHS = st.sampled_from([0, 1, 40, 3_000, 30_000, 250_000])


def _nested_list(depth: int):
    value: list = []
    for _ in range(depth):
        value = [value]
    return value


def _read_host_call(depth: int) -> None:
    line = (
        '{"type": "host_call", "id": "hc-1-1", "method": "submit_output", "args": ['
        + "[" * depth
        + "]" * depth
        + "]}\n"
    )
    transport = _ScriptedTransport([line])
    frame = _bare_kernel(transport)._readline()
    written = [json.loads(sent) for sent in transport.written]
    if frame == {}:
        # Refused as too deep: answered once, by id, with the documented error.
        assert written == [
            {
                "type": "host_response",
                "id": "hc-1-1",
                "error": protocol_mod.UNREADABLE_HOST_CALL,
            }
        ]
    else:
        assert frame["id"] == "hc-1-1" and written == []


def _print_delegation(depth: int) -> None:
    child = {
        "child_id": "c1",
        "task_status": "completed",
        "output": _nested_list(depth),
    }
    text = repr(sdk_delegation.wrap([child]))
    assert text.startswith("1 sub-agent")


def _compile_sidecar(depth: int) -> None:
    source = b"x = " + b"1+" * depth + b"1\n"
    try:
        recovery.SidecarManifest(name="deep", source=source, order=0)
    except ValueError as error:
        assert "does not compile" in str(error)


def _check_entry_point(depth: int) -> None:
    data = b"total = " + b"1+" * depth + b"1\n"
    context = code_evidence.CodeEvidenceContext(
        source_reader=lambda claim: (Path("/ws/pipeline.py"), "pipeline.py", data)
    )
    problems: list[str] = []
    code_evidence._check_entry_points(["pipeline.py"], context, problems)
    assert problems == [] or (
        len(problems) == 1 and "does not compile" in problems[0]
    ), problems


def _mcp_reply(depth: int) -> bytes:
    return (
        '{"jsonrpc":"2.0","id":1,"result":{"content":[],"deep":['
        + "[" * depth
        + "]" * depth
        + "]}}"
    ).encode()


#: The depths `_DEPTHS` draws at or under which a whole MCP reply still nests
#: within the 100 levels a reply is held to; every deeper one is past it.
_MCP_SHALLOW = 40


def _read_mcp_stdio(depth: int) -> None:
    """The stdio connection's one reader thread, over a pipe holding one reply."""
    import io
    import queue

    from openai4s import mcp_client

    connection = mcp_client.MCPConnection.__new__(mcp_client.MCPConnection)
    waiter: queue.Queue = queue.Queue()
    connection._lock = threading.Lock()
    connection._pending = {1: waiter}
    connection._abandoned = {}
    connection._closed = threading.Event()
    connection._failure = None
    connection._oversized_frames = 0
    connection._oversized_at = 0.0
    connection._proc = SimpleNamespace(
        stdout=io.BytesIO(_mcp_reply(depth) + b"\n"), poll=lambda: 0
    )
    connection._read_loop()
    answer = waiter.get_nowait()
    assert "__closed__" not in answer, "the reply closed the connection"
    refused = getattr(mcp_client, "_TOO_DEEP", "__too_deep__") in answer
    assert refused is (depth > _MCP_SHALLOW), depth


def _read_mcp_http(depth: int) -> None:
    """The Streamable HTTP reply selector, for a JSON body and an event stream."""
    from openai4s import mcp_http
    from openai4s.mcp_protocol import MCPError

    body = _mcp_reply(depth)
    for content_type, payload in (
        ("application/json", body),
        ("text/event-stream", b"data: " + body + b"\n\n"),
    ):
        try:
            message = mcp_http._select_response(payload, content_type, 1)
        except MCPError as error:
            assert depth > _MCP_SHALLOW and "nested deeper" in str(error), error
        else:
            assert depth <= _MCP_SHALLOW and message["id"] == 1, depth


_READERS = {
    "kernel frame reader": _read_host_call,
    "delegation table": _print_delegation,
    "recorded sidecar": _compile_sidecar,
    "entry point check": _check_entry_point,
    "mcp stdio reader": _read_mcp_stdio,
    "mcp http reply": _read_mcp_http,
}


@given(reader=st.sampled_from(sorted(_READERS)), depth=_DEPTHS)
@example(reader="kernel frame reader", depth=250_000)
@example(reader="delegation table", depth=30_000)
@example(reader="recorded sidecar", depth=250_000)
@example(reader="entry point check", depth=250_000)
@example(reader="mcp stdio reader", depth=250_000)
@example(reader="mcp stdio reader", depth=3_000)
@example(reader="mcp http reply", depth=250_000)
def test_every_reader_turns_a_value_too_deep_into_its_refusal(reader, depth):
    """A value nested deeper than the interpreter recurses -- a host call's
    arguments, a child's output, a recorded sidecar, an entry point's source,
    an MCP server's reply on either transport -- is answered by each reader
    with its own documented refusal (an error response by id, a one-line
    note, "does not compile", an MCP reply refused past 100 levels for that
    call alone), never a RecursionError out of the reader.

    Generalises: e22cd488d, a1dbdbbab, fcfa0f172, c82c02d20, 0958c15ec.
    """
    _READERS[reader](depth)


# ---------------------------------------------------------------------------
# what the worker writes is one bounded line that keeps its answer
# ---------------------------------------------------------------------------


class _Sink:
    def __init__(self) -> None:
        self.buffer = ""
        self.lines: list[str] = []

    def write(self, text: str) -> int:
        self.buffer += text
        return len(text)

    def flush(self) -> None:
        *complete, self.buffer = self.buffer.split("\n")
        self.lines.extend(complete)


@contextmanager
def _worker_wire(cap: int):
    sink = _Sink()
    with (
        mock.patch.object(sys, "_openai4s_protocol_stdout", sink, create=True),
        mock.patch.object(
            sys, "_openai4s_protocol_lock", threading.RLock(), create=True
        ),
        mock.patch.object(worker_mod, "_MAX_FRAME_BYTES", cap),
    ):
        yield sink


_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40
) | st.builds(
    lambda c, n: c * n,
    st.sampled_from(["x", "é", "中", "\n", '"', "\x00"]),
    st.integers(0, 900),
)

_frames = st.fixed_dictionaries(
    {
        "type": st.sampled_from(["response", "stdout_chunk", "log", "host_call", "x"]),
        "id": st.one_of(st.text(min_size=1, max_size=24), st.just("")),
    },
    optional={
        "stdout": _text,
        "stderr": _text,
        "error": st.one_of(st.none(), _text),
        "text": _text,
        "interrupted": st.booleans(),
    },
)


@given(frame=_frames, cap=st.integers(min_value=400, max_value=1_500))
@example(
    frame={
        "type": "response",
        "id": "cell-1",
        "error": "x" * 2_000,
        "interrupted": True,
    },
    cap=400,
)
def test_every_frame_the_worker_writes_is_one_bounded_line_that_keeps_its_answer(
    frame, cap
):
    """Whatever frame the worker hands its writer, exactly one line reaches the
    wire: a JSON object no larger than the frame cap, the frame itself when it
    fits, and -- when it does not -- still the response to the same cell id for
    a response, so the host is never left waiting for an answer.

    Generalises: 92501a47f, c6fb62468.
    """
    with _worker_wire(cap) as sink:
        worker_mod._write_frame(dict(frame))
    assert sink.buffer == "" and len(sink.lines) == 1, sink.lines
    line = sink.lines[0]
    assert len((line + "\n").encode("utf-8")) <= cap
    written = json.loads(line)
    fits = len((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8")) <= cap
    if fits:
        assert written == frame
    elif frame["type"] == "response" and frame["id"]:
        assert written["type"] == "response" and written["id"] == frame["id"]
        assert written["error"] and written["interrupted"] == bool(
            frame.get("interrupted")
        )


# ---------------------------------------------------------------------------
# a signal death reads the same on every backend
# ---------------------------------------------------------------------------


def _sandbox(backend: str | None, enforced: bool) -> KernelSandbox:
    sandbox = KernelSandbox.__new__(KernelSandbox)
    sandbox.status = SimpleNamespace(backend=backend, enforced=enforced)
    return sandbox


@given(
    signal_number=st.integers(min_value=1, max_value=64),
    exit_code=st.integers(min_value=0, max_value=128),
)
def test_a_worker_killed_by_a_signal_reads_the_same_on_every_backend(
    signal_number, exit_code
):
    """A worker killed by signal N reads exit status -N whether Popen's child is
    the worker itself (Seatbelt, no sandbox) or bubblewrap, which reports the
    same death as 128 + N; an ordinary exit status reads as itself everywhere.

    Generalises: 54beb124c.
    """
    backends = {
        "bubblewrap": (_sandbox("bubblewrap", True), 128 + signal_number),
        "seatbelt": (_sandbox("seatbelt", True), -signal_number),
        "unenforced": (_sandbox(None, False), -signal_number),
    }
    seen = {}
    for name, (sandbox, popen_code) in backends.items():
        kernel = _bare_kernel(_ScriptedTransport(code=popen_code), sandbox=sandbox)
        seen[name] = kernel._exit_code_after_eof()
    assert set(seen.values()) == {-signal_number}, seen
    for sandbox in (_sandbox("bubblewrap", True), _sandbox(None, False)):
        kernel = _bare_kernel(_ScriptedTransport(code=exit_code), sandbox=sandbox)
        assert kernel._exit_code_after_eof() == exit_code


# ---------------------------------------------------------------------------
# a failed handshake says what came back
# ---------------------------------------------------------------------------

_GENERIC = "kernel worker attestation initialization failed"

_endings = st.one_of(
    st.just(("eof", None)),
    st.tuples(
        st.just("frame"),
        st.sampled_from(["response", "initialized", "stdout_chunk", "host_call", ""]),
    ),
    st.tuples(
        st.just("raise"),
        st.sampled_from(
            [
                BrokenPipeError(32, "Broken pipe"),
                ConnectionResetError(54, "reset"),
                OSError(5, "I/O error"),
                ValueError("bad frame"),
            ]
        ),
    ),
)


@given(
    logs=st.integers(min_value=0, max_value=11),
    ending=_endings,
    code=st.sampled_from([None, 1, -9, 137, TimeoutError("still running")]),
    where=st.sampled_from(["read", "write"]),
)
@example(
    logs=0, ending=("raise", BrokenPipeError(32, "Broken pipe")), code=1, where="write"
)
@example(logs=0, ending=("eof", None), code=1, where="read")
def test_a_failed_handshake_says_what_came_back(logs, ending, code, where):
    """A worker handshake that fails other than by its deadline says what came
    back instead of the answer: the exit status of a worker that closed its
    pipe (on EOF and on a broken pipe alike), the type of another frame, how
    many log frames, or the exception -- never the bare generic message.

    Generalises: ce5d2965e, b711f620b.
    """
    kind, detail = ending
    lines = [json.dumps({"type": "log", "msg": f"l{i}"}) + "\n" for i in range(logs)]
    read_error = write_error = None
    if kind == "frame":
        # an answer with the wrong id is another frame, too
        lines.append(json.dumps({"type": detail, "id": "not-this-one"}) + "\n")
    elif kind == "raise":
        if where == "write":
            write_error = detail
        else:
            read_error = detail
    transport = _ScriptedTransport(
        lines, read_error=read_error, write_error=write_error, code=code
    )
    kernel = _bare_kernel(transport)
    with mock.patch("time.sleep"):
        with pytest.raises(RuntimeError) as raised:
            kernel._initialize_skill_sidecar_attestation()
    message = str(raised.value)
    assert message.startswith(_GENERIC) and message != _GENERIC
    pipe_closed = isinstance(detail, (BrokenPipeError, ConnectionResetError))
    if logs > 8 and not (kind == "raise" and where == "write"):
        assert "log frames" in message, message
    elif kind == "eof" or pipe_closed:
        expected = "unknown" if not isinstance(code, int) else str(code)
        assert f"the worker exited (exit code {expected})" in message, message
    elif kind == "frame":
        assert repr(detail) in message, message
    else:
        assert type(detail).__name__ in message, message


# ---------------------------------------------------------------------------
# the Cell a version names is the Cell the host was running
# ---------------------------------------------------------------------------

_STAMPED = sorted(Kernel._EXECUTION_CELL_STAMP_METHODS)


@st.composite
def _cell_id_spellings(draw):
    """Spellings of executionCellId a Cell can put on the wire."""
    words = ["execution", "cell", "id"]
    out = words[0]
    for word in words[1:]:
        out += draw(
            st.sampled_from(["_" + word, word.capitalize(), "_" + word.capitalize()])
        )
    return draw(st.sampled_from([out, out.upper(), out.lower(), out]))


@given(
    method=st.sampled_from(_STAMPED + ["read_file"]),
    inflight=st.sampled_from([None, "", "cell-7"]),
    claims=st.lists(
        st.tuples(
            _cell_id_spellings(),
            st.sampled_from([None, "", "cell-7", "cell-3", 7, "unattributed"]),
        ),
        max_size=3,
    ),
    others=st.dictionaries(
        st.sampled_from(["filename", "producingCellId", "path", "content_type"]),
        st.text(max_size=8),
        max_size=3,
    ),
)
@example(
    method="save_artifact",
    inflight="cell-7",
    claims=[("executionCellId", "cell-7"), ("execution_cell_id", "cell-3")],
    others={},
)
def test_the_cell_a_version_names_is_the_one_the_host_was_running(
    method, inflight, claims, others
):
    """After the host stamps a version-writing call and the dispatcher decodes
    its keys, the handler reads exactly one execution cell id, and it is never
    one the host was not running: a claim the dispatcher would read that
    disagrees with the execute in flight, or no execute in flight, records
    "unattributed"; with no claim at all it is the execute in flight --
    however the Cell spelled or repeated the key.

    Generalises: 45bcdd7ef, 9d3bb486d.
    """
    spec = dict(others)
    for key, value in claims:
        spec[key] = value
    sent = dict(spec)
    kernel = _bare_kernel(_ScriptedTransport())
    kernel._inflight_execute_cell_id = inflight
    args = [spec]
    kernel._stamp_inflight_execution_cell(method, args)
    if method not in Kernel._EXECUTION_CELL_STAMP_METHODS:
        assert args == [sent]
        return
    decoded = decode_args(args)[0]
    assert sum(1 for key in decoded if key == "execution_cell_id") == 1
    recorded = decoded["execution_cell_id"]
    readable_claims = {
        str(value)
        for key, value in sent.items()
        if value not in (None, "") and _read_as_execution_cell(key)
    }
    if not inflight or readable_claims - {inflight}:
        assert recorded == "unattributed", (sent, recorded)
    else:
        assert recorded in (inflight, "unattributed")
    if inflight and not any(_spelled_as_execution_cell(key) for key in sent):
        assert recorded == inflight


def _read_as_execution_cell(key: str) -> bool:
    """Whether the dispatcher's decode hands this wire key to a handler as
    ``execution_cell_id``."""
    return list(decode_args([{key: 1}])[0]) == ["execution_cell_id"]


def _spelled_as_execution_cell(key: str) -> bool:
    return key.replace("_", "").lower() == "executioncellid"


# ---------------------------------------------------------------------------
# answering a host call to a worker that died never raises
# ---------------------------------------------------------------------------


@given(
    outcome=st.sampled_from(["data", "soft-error", "raise", "no-dispatcher"]),
    closed=st.sampled_from(
        [BrokenPipeError(32, "pipe"), ConnectionResetError(54, "reset")]
    ),
    method=st.sampled_from(["ping", "save_artifact", ""]),
)
def test_answering_a_host_call_to_a_worker_that_died_never_raises(
    outcome, closed, method
):
    """A worker killed while the host served its call has closed its pipe; the
    answer that can no longer be written is dropped, so the death surfaces at
    the next read as a kernel death instead of a broken pipe out of execute.

    Generalises: 88ece2dd9.
    """

    def dispatcher(m, a):  # noqa: ARG001
        if outcome == "raise":
            raise RuntimeError("host failed")
        if outcome == "soft-error":
            return {"error": "refused"}
        return {"ok": True}

    transport = _ScriptedTransport(write_error=closed)
    kernel = _bare_kernel(
        transport, dispatcher=None if outcome == "no-dispatcher" else dispatcher
    )
    kernel._service_host_call(
        {"type": "host_call", "id": "hc-1-1", "method": method, "args": [{}]}
    )
