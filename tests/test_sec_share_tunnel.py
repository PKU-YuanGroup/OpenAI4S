"""Security regressions in the daemon's share tunnel client (B5, B15).

The relay is untrusted. A 44-byte ``credit`` frame with ``add: 10**12``
drove a 10**12-iteration loop on the read thread; ``id: "x"`` or
``id: 1e400`` raised ValueError / OverflowError out of the read loop; and a
``ping`` whose ``ts`` held a lone surrogate raised UnicodeEncodeError from
the pong. Now the work a frame causes is bounded by a constant, every
malformed control frame is a ``ProtocolError`` that ends the session the
way a frame of garbage does (the read loop returns), and an unencodable
``ts`` costs only its pong.
"""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.share import protocol as p
from openai4s.share.tunnel import TunnelClient, _Req

#: How many releases a single frame may cause before the test calls it
#: unbounded (the cap is p.MAX_CREDIT_GRANT; the old loop ran 10**12).
_WORK_LIMIT = 100_000


class _TooMuchWork(Exception):
    pass


class _CountingCredit:
    """Stands in for a request's semaphore and counts the work done on it."""

    def __init__(self) -> None:
        self.released = 0

    def release(self, n: int = 1) -> None:
        self.released += n
        if self.released > _WORK_LIMIT:
            raise _TooMuchWork(self.released)

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        return True


class _WS:
    def __init__(self, frames: list[bytes]) -> None:
        self.frames = [(0x1, frame) for frame in frames]
        self.sent: list[bytes] = []

    def recv(self, max_len: int):
        return self.frames.pop(0) if self.frames else None

    def send_text(self, payload: bytes) -> None:
        self.sent.append(payload)

    def send_pong(self, payload: bytes) -> None:
        self.sent.append(payload)


def _client(frames: list[bytes]) -> tuple[TunnelClient, _WS, _Req]:
    client = TunnelClient("wss://relay.invalid", "t", handler=lambda r: {})
    ws = _WS(frames)
    client._ws = ws  # type: ignore[assignment]
    req = _Req(8)
    req.credit = _CountingCredit()  # type: ignore[assignment]
    client._pending[7] = req
    return client, ws, req


def _frame(text: str) -> bytes:
    return text.encode("utf-8")


#: A frame after the one under test; consumed only if the session went on.
_MARKER = _frame('{"type":"credit","id":7,"add":1}')


def test_a_huge_credit_grant_is_refused_without_the_loop():
    """The repro: 44 bytes asking for 10**12 releases."""
    frame = _frame('{"type":"credit","id":7,"add":1000000000000}')
    client, ws, req = _client([frame, _MARKER])
    client._read_loop(ws)  # type: ignore[arg-type]
    assert req.credit.released == 0
    assert ws.frames == [(0x1, _MARKER)], "a malformed frame did not end the session"


@pytest.mark.parametrize("add", [0, 1, 2, p.MAX_CREDIT_GRANT])
def test_a_credit_grant_in_contract_releases_exactly_that(add):
    frame = _frame(json.dumps({"type": "credit", "id": 7, "add": add}))
    client, ws, req = _client([frame])
    client._read_loop(ws)  # type: ignore[arg-type]
    assert req.credit.released == add


_BAD_INTS = [
    '"x"',
    '"7"',
    "1e400",
    "-1e400",
    "7.0",
    "-1",
    str(p.MAX_REQUEST_ID + 1),
    "10" * 200,
    "true",
    "null",
    "[7]",
    '{"id":7}',
]


@pytest.mark.parametrize(
    ("kind", "field"),
    [
        ("credit", "id"),
        ("credit", "add"),
        ("http_cancel", "id"),
        ("http_request", "id"),
    ],
)
@pytest.mark.parametrize("raw", _BAD_INTS)
def test_every_malformed_number_ends_the_session_as_garbage_does(kind, field, raw):
    """12 malformed values x the id of every frame that carries one and the
    credit's add: the read loop returns (the documented close for a
    malformed frame) and raises nothing."""
    fields = {"id": "7", "add": "1"}
    fields[field] = raw
    body = ",".join(f'"{k}":{v}' for k, v in fields.items())
    frame = _frame(f'{{"type":"{kind}",{body}}}')
    client, ws, req = _client([frame, _MARKER])
    submitted: list[Any] = []
    client._pool = type("_Pool", (), {"submit": lambda self, *a: submitted.append(a)})()  # type: ignore[assignment]
    client._read_loop(ws)  # type: ignore[arg-type]
    assert ws.frames == [(0x1, _MARKER)], (kind, field, raw)
    assert req.credit.released == 0
    assert not submitted and not req.cancelled.is_set()


def test_a_ping_with_a_lone_surrogate_costs_only_its_pong():
    """B15's repro: 30 bytes from the relay; the session goes on."""
    ping = b'{"type":"ping","ts":"\\ud800"}'
    client, ws, req = _client([ping, _MARKER])
    client._read_loop(ws)  # type: ignore[arg-type]
    assert ws.frames == []
    assert req.credit.released == 1
    assert ws.sent == []


def test_a_ping_nested_to_any_depth_never_raises():
    """Sweep: a ``ts`` of 1..1,200 nested lists. On Python 3.11 a depth just
    under the decoder's limit decoded and then failed to re-encode with
    RecursionError (depths 991-992 on that interpreter in this test)."""
    for depth in range(1, 1201):
        ping = ('{"type":"ping","ts":' + "[" * depth + "]" * depth + "}").encode()
        client, ws, _ = _client([ping])
        client._read_loop(ws)  # type: ignore[arg-type]


def test_a_ping_with_an_ordinary_ts_is_answered():
    client, ws, _ = _client([b'{"type":"ping","ts":12.5}'])
    client._read_loop(ws)  # type: ignore[arg-type]
    assert [json.loads(s) for s in ws.sent] == [{"type": "pong", "ts": 12.5}]


def test_encode_control_refuses_what_utf8_cannot_carry():
    with pytest.raises(p.ProtocolError):
        p.encode_control({"type": "pong", "ts": "\ud800"})
    with pytest.raises(p.ProtocolError):
        p.encode_control({"type": "pong", "ts": ["a", {"b": "\udfff"}]})


_JSON = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**70), max_value=2**70)
    | st.floats(allow_nan=True, allow_infinity=True)
    | st.text(alphabet=st.characters(exclude_categories=()), max_size=8)
    | st.sampled_from(["\ud800", "a\udfffb", "\udbff\udbff"]),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=12,
)


@given(
    kind=st.sampled_from(sorted(p.CONTROL_TYPES)),
    fields=st.dictionaries(
        st.sampled_from(["id", "add", "ts", "share_id", "path", "headers"]),
        _JSON,
        max_size=4,
    ),
)
def test_no_control_frame_takes_the_read_loop_down(kind, fields):
    """Property: any control frame the relay can send (every type, any JSON
    values -- lone surrogates, huge and non-finite numbers, nesting) either
    ends the session through the read loop's return or is acted on; the
    loop never raises and no frame causes more than MAX_CREDIT_GRANT
    releases."""
    obj = {**fields, "type": kind}
    text = json.dumps(obj, ensure_ascii=True, allow_nan=True)
    frame = text.encode("ascii")
    if len(frame) > p.MAX_CONTROL_JSON:
        return
    client, ws, req = _client([frame])
    client._pool = type("_Pool", (), {"submit": lambda self, *a: None})()  # type: ignore[assignment]
    client._read_loop(ws)  # type: ignore[arg-type]
    assert req.credit.released <= p.MAX_CREDIT_GRANT + 1


def test_the_read_loop_thread_survives_the_old_inputs():
    """End to end on a thread: each old killer is followed by a frame that
    must still be read or the session must have ended by returning."""
    errors: list[BaseException] = []
    for frame in (
        _frame('{"type":"credit","id":"x","add":1}'),
        _frame('{"type":"http_cancel","id":1e400}'),
        b'{"type":"ping","ts":"\\ud800"}',
        _frame('{"type":"credit","id":7,"add":1000000000000}'),
    ):
        client, ws, _ = _client([frame, _MARKER])

        def run(client=client, ws=ws) -> None:
            try:
                client._read_loop(ws)  # type: ignore[arg-type]
            except BaseException as exc:  # noqa: BLE001 - the assertion target
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(5)
        assert not worker.is_alive(), repr(frame)
    assert [type(e).__name__ for e in errors] == []
