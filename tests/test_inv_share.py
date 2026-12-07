"""Web-share frames, ranges, paths and lifecycle, settled.

P rows are exhaustive over the domain stated in the test's docstring, through
the real code; S rows are Hypothesis searches (the derandomized gate profile
in ``conftest.py``), which find counterexamples but prove nothing; C rows pin
a minimal counterexample as a strict xfail and leave the product code alone.
``OPENAI4S_INV_DEPTH`` raises the depth bounds for a longer run.

| invariant | class | domain |
|---|---|---|
| WS-FRAME-ROUNDTRIP | P | 8 boundary lengths x 16 opcodes x FIN x mask x 3 reader modes x 2 ``max_len``, valid and invalid text bodies: 3,240 frames; every 2-byte header in lenient mode, and every first byte x 10 boundary second bytes x 8 tails x 3 modes: 126,976 reads |
| WS-FRAME-ROUNDTRIP (close reason UTF-8) | C | strict-mode close frame ``03 e8 ff`` |
| TUN-DATA-ROUNDTRIP (data) | P | 6 request ids x 5 chunk sizes x end x abort (120 encodes); every category x flags byte at 3 ids (196,608 decodes); every short payload |
| TUN-DATA-ROUNDTRIP (control) | S | Hypothesis JSON objects with a whitelisted ``type`` |
| SHARE-RANGE-BOUNDS | P | file sizes 0..11 x 8 header shapes x 16 start x 16 end spellings: 24,576 |
| SHARE-SAFE-JOIN | P | names of <= 3 tokens over 9 tokens: 819 |
| SHARE-SAFE-JOIN (artifact name guard) | C | ``<64 hex>\\n`` |
| SHARE-ACTIVE-UNIQUE | P | all 21 reachable states of 2 shares on one frame x 10 repository operations |
| SHARE-LEASE-BALANCE | P | every sequence of <= 3 router operations from 9: 819, each body driven the way the tunnel drives it |
"""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import os
import sqlite3
import struct
from collections import deque
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import ws_frames
from openai4s.server.share_router import ShareRouter
from openai4s.server.share_service import ShareService
from openai4s.server.ws_frames import ws_encode, ws_read_frame
from openai4s.share import protocol as p
from openai4s.store import Store


def _depth(default: int) -> int:
    return max(default, int(os.environ.get("OPENAI4S_INV_DEPTH") or 0))


# --------------------------------------------------------------------------- #
#  WS-FRAME-ROUNDTRIP
# --------------------------------------------------------------------------- #


class _Counting(io.BytesIO):
    """A stream that remembers how many bytes the reader took."""

    consumed = 0

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        self.consumed += len(chunk)
        return chunk


@pytest.fixture
def _cycled_mask_keys(monkeypatch):
    """Deterministic mask keys, cycling through four shapes of key."""
    keys = itertools.cycle(
        [
            b"\x00\x00\x00\x00",
            b"\xff\xff\xff\xff",
            b"\x01\x02\x03\x04",
            b"\x80\x7f\x00\xa5",
        ]
    )

    def urandom(n: int) -> bytes:
        return (next(keys) * (n // 4 + 1))[:n]

    monkeypatch.setattr(ws_frames.os, "urandom", urandom)


_WS_LENGTHS = [0, 1, 125, 126, 127, 65535, 65536, 65537]
_CONTROL = {0x8, 0x9, 0xA}
_VALID = {0x1, 0x2} | _CONTROL


_PATTERN = bytes(range(256)) * 1100  # longer than the largest payload


def _payloads(op: int, n: int) -> list[tuple[bytes, bool]]:
    """``(payload, is_utf8)``: text frames get a valid and an invalid body."""
    binary = _PATTERN[:n]
    if op != 0x1:
        return [(binary, False)]
    text = ("é" * (n // 2) + "a" * (n % 2)).encode("utf-8")
    bad = (b"\xff" + b"a" * (n - 1)) if n else None
    return [(text, True)] + ([(bad, False)] if bad is not None else [])


def test_ws_frames_round_trip_exactly_or_are_refused(_cycled_mask_keys):
    """WS-FRAME-ROUNDTRIP, proven on a finite domain.

    Domain: payload length in {0, 1, 125, 126, 127, 65535, 65536, 65537}
    (every header-size boundary) x all 16 opcodes x FIN set/clear x masked
    /unmasked (mask keys cycling 00000000, ffffffff, 01020304, 807f00a5) x
    reader mode ``expect_mask`` in {None, True, False} x ``max_len`` in
    {n - 1, n}, with a valid and an invalid UTF-8 body for text frames.

    A frame is accepted iff RFC 6455 and the reader's contract allow it --
    known opcode, FIN set, control payload <= 125, length <= ``max_len``,
    mask direction as demanded, text valid UTF-8 outside lenient mode -- and
    an accepted frame returns ``(opcode, payload)`` exactly, having consumed
    exactly the frame's bytes; a refused one returns None after reading at
    most ``max_len + 14`` bytes.
    """
    checked = 0
    for n, op, fin, mask, expect, slack in itertools.product(
        _WS_LENGTHS,
        range(16),
        (True, False),
        (True, False),
        (None, True, False),
        (-1, 0),
    ):
        max_len = n + slack
        for payload, is_utf8 in _payloads(op, n):
            frame = ws_encode(payload, op, mask=mask, fin=fin)
            stream = _Counting(frame + b"\x81\x00")  # a following frame
            got = ws_read_frame(stream, expect_mask=expect, max_len=max_len)
            accept = (
                op in _VALID
                and fin
                and not (op in _CONTROL and n > 125)
                and n <= max_len
                and not (expect is True and not mask)
                and not (expect is False and mask)
                and not (expect is not None and op == 0x1 and not is_utf8)
            )
            if accept:
                assert got == (op, payload), (n, op, fin, mask, expect, slack)
                assert stream.consumed == len(frame), (n, op, mask)
            else:
                assert got is None, (n, op, fin, mask, expect, slack)
                assert stream.consumed <= max(max_len, 0) + 14
            checked += 1
    # 8 x 16 x 2 x 2 x 3 x 2, plus the invalid body of each non-empty text frame
    assert checked == 3072 + 7 * 2 * 2 * 3 * 2


_TAILS = [
    b"",
    b"\x00" * 300,
    b"\xff" * 300,
    struct.pack(">H", 126) + b"\x00" * 300,
    struct.pack(">H", 125) + b"\x00" * 300,
    struct.pack(">Q", 150) + b"\x00" * 300,
    struct.pack(">Q", 0x10000) + b"\x00" * 300,
    struct.pack(">Q", 1 << 63) + b"\x00" * 300,
]


def test_ws_reader_never_raises_or_overreads_on_any_header():
    """WS-FRAME-ROUNDTRIP, the reader's totality, proven on a finite domain.

    Domain: every first two bytes (65,536) in lenient mode with a 300-byte
    zero tail; and every first byte x every second byte whose length field is
    a boundary (0, 1, 125, 126, 127, masked and not) x 8 tails (empty, zeros,
    ones, a 16-bit 126 and a non-canonical 16-bit 125, a non-canonical 64-bit
    150, a 64-bit 65536, a 64-bit with the high bit) x 3 reader modes, with
    ``max_len`` 200: 126,976 reads.

    The reader never raises, never takes more than ``max_len + 14`` bytes,
    and anything it returns is a final, known-opcode frame within the limits
    whose length was written in its shortest form.
    """
    max_len = 200
    cases = [(b0, b1, _TAILS[1], None) for b0 in range(256) for b1 in range(256)]
    boundary_b1 = [m | n for m in (0x00, 0x80) for n in (0, 1, 125, 126, 127)]
    cases += [
        (b0, b1, tail, expect)
        for b0 in range(256)
        for b1 in boundary_b1
        for tail in _TAILS
        for expect in (None, True, False)
    ]
    for b0, b1, tail, expect in cases:
        stream = _Counting(bytes((b0, b1)) + tail)
        got = ws_read_frame(stream, expect_mask=expect, max_len=max_len)
        assert stream.consumed <= max_len + 14, (b0, b1, expect)
        if got is not None:
            op, data = got
            assert b0 & 0x80 and not b0 & 0x70 and op == b0 & 0x0F and op in _VALID
            assert len(data) <= (125 if op in _CONTROL else max_len), (b0, b1)
            if b1 & 0x7F == 126:
                assert int.from_bytes(tail[:2], "big") >= 126, (b0, b1, tail[:8])
            elif b1 & 0x7F == 127:
                assert int.from_bytes(tail[:8], "big") >= 0x10000, (b0, b1, tail[:8])
    assert len(cases) == 65536 + 256 * 10 * len(_TAILS) * 3


@pytest.mark.xfail(
    strict=True,
    reason="ws_frames' docstring says strict mode enforces UTF-8 for text and "
    "close frames; the reader checks only opcode 0x1",
)
def test_strict_reader_refuses_a_close_reason_that_is_not_utf8(_cycled_mask_keys):
    """WS-FRAME-ROUNDTRIP counterexample (non-security): close code 1000
    with the one-byte reason ``ff`` is accepted in strict mode."""
    frame = ws_encode(b"\x03\xe8\xff", 0x8, mask=True)
    assert ws_read_frame(io.BytesIO(frame), expect_mask=True, max_len=125) is None


# --------------------------------------------------------------------------- #
#  TUN-DATA-ROUNDTRIP
# --------------------------------------------------------------------------- #


def test_data_frames_round_trip_and_refuse_out_of_contract():
    """TUN-DATA-ROUNDTRIP for data frames, proven on a finite domain.

    Domain: request id in {-1, 0, 1, 2^31, 2^32 - 1, 2^32} x chunk length in
    {0, 1, MAX - 1, MAX, MAX + 1} x end x abort (120 encodes); then every
    (category, flags) byte pair at three request ids (196,608 decodes) and
    every payload shorter than the header.

    In-contract frames decode to ``(id, flags, chunk)`` with the two flag
    bits exactly ``end``/``abort``; out-of-contract ones raise
    ``ProtocolError`` -- never another exception.
    """
    for rid, size, end, abort in itertools.product(
        (-1, 0, 1, 1 << 31, (1 << 32) - 1, 1 << 32),
        (0, 1, p.MAX_DATA_CHUNK - 1, p.MAX_DATA_CHUNK, p.MAX_DATA_CHUNK + 1),
        (False, True),
        (False, True),
    ):
        chunk = _PATTERN[:size]
        in_contract = 0 <= rid < (1 << 32) and size <= p.MAX_DATA_CHUNK
        try:
            frame = p.encode_data(rid, chunk, end=end, abort=abort)
        except p.ProtocolError:
            assert not in_contract, (rid, size)
            continue
        assert in_contract, (rid, size)
        got_id, flags, got_chunk = p.decode_data(frame)
        assert (got_id, got_chunk) == (rid, chunk)
        assert (bool(flags & p.FLAG_END), bool(flags & p.FLAG_ABORT)) == (end, abort)
        assert flags & ~(p.FLAG_END | p.FLAG_ABORT) == 0
    for category, flags, rid in itertools.product(
        range(256), range(256), (0, 7, 0xFFFFFFFF)
    ):
        payload = bytes((category,)) + rid.to_bytes(4, "big") + bytes((flags,)) + b"xy"
        try:
            got = p.decode_data(payload)
        except p.ProtocolError:
            assert category != p.DATA_CATEGORY_BODY
            continue
        assert category == p.DATA_CATEGORY_BODY and got == (rid, flags, b"xy")
    for n in range(6):
        with pytest.raises(p.ProtocolError):
            p.decode_data(b"\x01" * n)


_json_leaf = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**63), max_value=2**63)
    | st.floats(allow_nan=False)
    | st.text(max_size=20)
)
_json_value = st.recursive(
    _json_leaf,
    lambda inner: st.lists(inner, max_size=4)
    | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=16,
)
_control_object = st.builds(
    lambda kind, rest: {**rest, "type": kind},
    st.sampled_from(sorted(p.CONTROL_TYPES)),
    st.dictionaries(st.text(max_size=8), _json_value, max_size=5),
)


@given(_control_object)
def test_control_frames_round_trip(obj):
    """TUN-DATA-ROUNDTRIP for control frames -- a Hypothesis SEARCH, not a
    proof: JSON objects (null, booleans, 64-bit integers, finite and
    infinite floats, text, nested lists and objects) carrying a whitelisted
    ``type``. ``decode_control(encode_control(o)) == o`` and the encoded
    frame respects ``MAX_CONTROL_JSON``.
    """
    frame = p.encode_control(obj)
    assert len(frame) <= p.MAX_CONTROL_JSON
    assert p.decode_control(frame) == obj


# --------------------------------------------------------------------------- #
#  SHARE-RANGE-BOUNDS
# --------------------------------------------------------------------------- #


_RANGE_NUMBERS = [""] + [str(i) for i in range(14)] + ["007"]
_RANGE_SHAPES = [
    "bytes={a}-{b}",
    " bytes={a}-{b} ",
    "Bytes={a}-{b}",
    "bytes= {a}-{b}",
    "bytes={a}-{b},0-1",
    "bytes={a}",
    "items={a}-{b}",
    "bytes={a}--{b}",
]


def _wanted_bytes(shape: str, a: str, b: str, data: bytes) -> bytes | None:
    """The bytes a single ``bytes=a-b`` range names, as Python slices -- or
    None when the range is unsatisfiable or not one the router speaks."""
    if shape.strip() != "bytes={a}-{b}" or (a == "" and b == ""):
        return None
    if a == "":
        return data[-int(b) :] if int(b) and data else None
    start, end = int(a), (int(b) if b else None)
    if start >= len(data) or (end is not None and end < start):
        return None
    return data[start : None if end is None else end + 1]


def test_range_parse_is_bounded_and_names_the_right_bytes():
    """SHARE-RANGE-BOUNDS, proven on a finite domain.

    Domain: file size 0..11 x 8 header shapes (canonical, padded, wrong
    case, space after ``=``, multi-range, no dash, wrong unit, double dash)
    x start and end each in {"", 0..13, "007"}: 12 x 8 x 16 x 16 = 24,576
    calls; plus the empty header, ``bytes=`` and ``bytes=-`` at each size.

    Every answer is None or ``(s, e)`` with ``0 <= s <= e < size``; and the
    bytes ``s..e`` it serves are exactly the slice the header names (suffix
    ``-n`` is the last n bytes, ``a-`` runs to the end, an end past the file
    is clamped), with None for an unsatisfiable range.
    """
    checked = 0
    for size in range(12):
        data = bytes(range(100, 100 + size))
        for header in ("", "bytes=", "bytes=-"):
            got = ShareRouter._parse_range({"headers": {"range": header}}, size)
            assert got is None, (header, size)
        for shape, a, b in itertools.product(
            _RANGE_SHAPES, _RANGE_NUMBERS, _RANGE_NUMBERS
        ):
            header = shape.format(a=a, b=b)
            got = ShareRouter._parse_range({"headers": {"range": header}}, size)
            served = None
            if got is not None:
                start, end = got
                assert 0 <= start <= end < size, (header, size, got)
                served = data[start : end + 1]
            assert served == _wanted_bytes(shape, a, b, data), (header, size, got)
            checked += 1
    assert checked == 12 * 8 * 16 * 16


# --------------------------------------------------------------------------- #
#  SHARE-SAFE-JOIN
# --------------------------------------------------------------------------- #


_HEX = "ab" * 32


def test_safe_join_stays_inside_the_snapshot(tmp_path):
    """SHARE-SAFE-JOIN, proven on a finite domain.

    Domain: every '/'-join of 1..3 tokens from {artifacts, <64 hex>,
    meta.json, link_out, link_in, ., .., "", /tmp} (9 tokens, 819 names)
    against a snapshot directory holding an artifact, a link to inside and a
    link to outside. ``_safe_join(base, name)`` is None or a path whose real
    path is the base's real path or inside it -- and it is None exactly when
    the real path leaves the base.
    """
    outer = tmp_path.resolve()
    base = outer / "snap"
    (base / "artifacts").mkdir(parents=True)
    (base / "artifacts" / _HEX).write_bytes(b"artifact")
    (base / "meta.json").write_text("{}")
    (outer / "secret").write_text("secret")
    (base / "link_out").symlink_to("../secret")
    (base / "link_in").symlink_to("artifacts")
    tokens = [
        "artifacts",
        _HEX,
        "meta.json",
        "link_out",
        "link_in",
        ".",
        "..",
        "",
        "/tmp",
    ]
    names = [
        "/".join(combo)
        for n in range(1, _depth(3) + 1)
        for combo in itertools.product(tokens, repeat=n)
    ]
    real_base = os.path.realpath(base)
    for name in names:
        got = ShareRouter._safe_join(base, name)
        real = os.path.realpath(base / name)
        inside = real == real_base or real.startswith(real_base + os.sep)
        if got is None:
            assert not inside, name
        else:
            assert inside and str(got) == real, (name, got)


def _ready_share(tmp_path: Path):
    """A real Store row and snapshot directory for one ready share."""
    store = Store(tmp_path / "openai4s.db")
    shares = tmp_path / "shares"
    snapshot = "snap-1"
    snap_dir = shares / "s1" / "snapshots" / snapshot
    (snap_dir / "artifacts").mkdir(parents=True)
    artifact = bytes(range(256)) * 40
    sha = hashlib.sha256(artifact).hexdigest()
    (snap_dir / "artifacts" / sha).write_bytes(artifact)
    bundle = b"PK\x05\x06" + b"\x00" * 18
    (snap_dir / "bundle.zip").write_bytes(bundle)
    (snap_dir / "view.json").write_text(json.dumps({"artifacts": []}))
    (snap_dir / "meta.json").write_text(json.dumps({"bundle": {}}))
    (shares / "s1" / "current.json").write_text(json.dumps({"snapshot_id": snapshot}))
    store.begin_share_publish(
        share_id="s1", root_frame_id="f1", title=None, pending_snapshot_id=snapshot
    )
    store.mark_share_ready(
        "s1",
        snapshot_id=snapshot,
        bundle_sha256=hashlib.sha256(bundle).hexdigest(),
        bundle_size=len(bundle),
        projection_id="proj-1",
        counts={},
    )
    service = ShareService(
        store,
        builder=None,  # type: ignore[arg-type]  # never publishes here
        shares_dir=shares,
        public_url=str,
        active_branch=str,
    )
    router = ShareRouter(service, {"share.html": b"<!doctype html>"})
    return store, service, router, snap_dir, sha


@pytest.fixture
def ready_share(tmp_path):
    env = _ready_share(tmp_path)
    yield env
    env[0].close()


@pytest.mark.xfail(
    strict=True,
    reason="_SHA256 is '^[a-f0-9]{64}$' with .match, and '$' also matches before "
    "a trailing newline, so the artifact-name guard admits a 65-character name",
)
def test_artifact_route_serves_only_64_hex_names(ready_share):
    """SHARE-SAFE-JOIN counterexample (non-security: a snapshot never holds
    such a file, so nothing unintended is reachable): with a file named
    ``<64 hex>\\n`` present, ``/api/artifacts/<64 hex>%0A`` is served."""
    _, _, router, snap_dir, sha = ready_share
    (snap_dir / "artifacts" / (sha + "\n")).write_bytes(b"not an artifact")
    response = router.handle(
        {"share_id": "s1", "method": "GET", "path": f"/api/artifacts/{sha}\n"}
    )
    body = response.get("body")
    if body is not None and not isinstance(body, bytes):
        b"".join(body)
    assert response["status"] == 404


# --------------------------------------------------------------------------- #
#  SHARE-ACTIVE-UNIQUE
# --------------------------------------------------------------------------- #


_SHARE_FRAMES = {"s1": "f", "s2": "f"}


def _apply(store: Store, op: str, sid: str) -> None:
    if op == "begin":
        store.begin_share_publish(
            share_id=sid,
            root_frame_id=_SHARE_FRAMES[sid],
            title=None,
            pending_snapshot_id=f"p-{sid}",
        )
    elif op == "ready":
        store.mark_share_ready(
            sid,
            snapshot_id=f"snap-{sid}",
            bundle_sha256="0" * 64,
            bundle_size=1,
            projection_id="proj",
            counts={},
        )
    elif op == "failed":
        store.mark_share_failed(sid)
    elif op == "revoked":
        store.mark_share_revoked(sid)
    else:
        store.delete_share(sid)


def _state(store: Store) -> tuple[str, ...]:
    return tuple(
        (store.get_share(sid) or {}).get("status", "absent")
        for sid in sorted(_SHARE_FRAMES)
    )


def test_at_most_one_active_share_per_frame(tmp_path):
    """SHARE-ACTIVE-UNIQUE, proven by explicit-state model checking.

    Model: shares s1 and s2 on one frame; operations begin_publish /
    mark_ready / mark_failed / mark_revoked / delete on each (10), through
    the real ``Store`` and SQLite schema. Breadth-first from the empty table,
    every reachable status pair is rebuilt by replaying its path and every
    operation is applied to it. A refused operation (``IntegrityError``) must
    leave the state unchanged; in every reachable state the frame has at most
    one share in publishing/ready. (One frame suffices: the rule is per
    frame, and a second frame only multiplies the state space.)
    """
    store = Store(tmp_path / "openai4s.db")
    ops = [
        (op, sid)
        for op in ("begin", "ready", "failed", "revoked", "delete")
        for sid in sorted(_SHARE_FRAMES)
    ]
    start = _state(store)
    seen = {start: ()}
    queue = deque([start])
    current = start
    while queue:
        state = queue.popleft()
        for op in ops:
            if current != state:  # rebuild `state` from its path
                for sid in _SHARE_FRAMES:
                    store.delete_share(sid)
                for step in seen[state]:
                    _apply(store, *step)
                current = _state(store)
                assert current == state
            try:
                _apply(store, *op)
            except sqlite3.IntegrityError:
                assert _state(store) == state, (state, op)
                continue
            after = current = _state(store)
            for frame in set(_SHARE_FRAMES.values()):
                active = [
                    row
                    for row in store.list_shares_for_frame(frame)
                    if row["status"] in ("publishing", "ready")
                ]
                assert len(active) <= 1, (seen[state], op, after)
            if after not in seen:
                seen[after] = seen[state] + (op,)
                queue.append(after)
    store.close()
    # 5 x 5 status pairs less the 4 with both shares active
    assert len(seen) == 21


# --------------------------------------------------------------------------- #
#  SHARE-LEASE-BALANCE
# --------------------------------------------------------------------------- #


def _requests(sha: str) -> dict[str, dict]:
    return {
        "artifact": {"method": "GET", "path": f"/api/artifacts/{sha}"},
        "range": {
            "method": "GET",
            "path": f"/api/artifacts/{sha}",
            "headers": {"range": "bytes=10-"},
        },
        "head": {"method": "HEAD", "path": f"/api/artifacts/{sha}"},
        "bad_range": {
            "method": "GET",
            "path": f"/api/artifacts/{sha}",
            "headers": {"range": "bytes=99999-"},
        },
        "meta": {"method": "GET", "path": "/api/meta"},
        "bundle": {"method": "GET", "path": "/bundle"},
        "missing": {"method": "GET", "path": "/api/artifacts/" + "0" * 64},
    }


def test_every_acquire_is_released_once(ready_share, monkeypatch):
    """SHARE-LEASE-BALANCE, proven on a finite domain.

    Domain: every sequence of 1..3 operations from 9 -- seven requests
    (artifact, ranged artifact, HEAD, unsatisfiable range, meta, bundle,
    missing artifact) and two ways to finish the oldest open body (read to
    the end, or close after the first chunk, as a visitor cancel does) --
    with the router's stream chunk shrunk to 1 KiB so a body spans chunks.
    Bodies are driven the way ``share.tunnel`` drives them: a streamed body
    is started as soon as the response is sent. After each step the
    snapshot's lease count equals the number of bodies still open, and once
    every body is finished it is zero.
    """
    from openai4s.server import share_router

    monkeypatch.setattr(share_router, "_STREAM_CHUNK", 1024)
    _, service, router, snap_dir, sha = ready_share
    requests = _requests(sha)
    alphabet = list(requests) + ["drain", "cancel"]
    snapshot = snap_dir.name
    for length in range(1, _depth(3) + 1):
        for sequence in itertools.product(alphabet, repeat=length):
            open_bodies: deque = deque()
            for step in sequence:
                if step == "drain" and open_bodies:
                    for _ in open_bodies.popleft():
                        pass
                elif step == "cancel" and open_bodies:
                    open_bodies.popleft().close()
                elif step in requests:
                    response = router.handle({"share_id": "s1", **requests[step]})
                    body = response.get("body")
                    if body is not None and not isinstance(body, bytes):
                        iterator = iter(body)
                        next(iterator)
                        open_bodies.append(iterator)
                assert service._lease_count("s1", snapshot) == len(
                    open_bodies
                ), sequence
            while open_bodies:
                open_bodies.popleft().close()
            assert service._lease_count("s1", snapshot) == 0, sequence
