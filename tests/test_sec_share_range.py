"""Security regression in the share viewer's Range parser (B3).

A visitor's ``Range`` reaches ``ShareRouter._parse_range`` through the relay.
``int`` refuses a string of more than 4,300 digits with ValueError, so
``bytes=<4,301 digits>-`` escaped the router and the tunnel answered 500.
Now a number of any length means what it means: the oracle below is the
same arithmetic on Python integers with the digit limit lifted.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.server.share_router import ShareRouter


@contextlib.contextmanager
def _unlimited_digits():
    old = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(0)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(old)


def _oracle(a: str, b: str, size: int) -> tuple[int, int] | None:
    """What ``bytes=a-b`` names in a ``size``-byte body, on unbounded ints."""
    if (a == "" and b == "") or size == 0:
        return None
    with _unlimited_digits():
        if a == "":
            n = int(b)
            return None if n == 0 else (max(0, size - n), size - 1)
        start = int(a)
        end = int(b) if b else size - 1
    if start > end or start >= size:
        return None
    return start, min(end, size - 1)


def _parse(a: str, b: str, size: int):
    return ShareRouter._parse_range({"headers": {"range": f"bytes={a}-{b}"}}, size)


def test_the_repro_digit_counts():
    for digits in (4300, 4301, 5000, 100_000):
        assert _parse("1" * digits, "", 10) is None
        assert _parse("0", "9" * digits, 10) == (0, 9)
        assert _parse("", "9" * digits, 10) == (0, 9)
        assert _parse("0" * digits + "3", "", 10) == (3, 9)


_COUNTS = [0, 1, 2, 9, 10, 18, 19, 20, 21, 4299, 4300, 4301, 4302, 9000]


def _numbers() -> list[str]:
    out = [""]
    for n in _COUNTS:
        if n:
            out += ["9" * n, "1" + "0" * (n - 1), "0" * n, "0" * n + "7"]
    return sorted(set(out))


def test_every_digit_count_around_the_limit_means_what_it_says():
    """Sweep: start and end each from 53 spellings (digit counts 1..9,000
    around int's 4,300-digit limit; all nines, a power of ten, zeros, zeros
    then 7, and empty) x sizes {0, 1, 7, 10, 4096}: 14,045 headers, each
    equal to the unbounded-integer oracle."""
    numbers = _numbers()
    assert len(numbers) == 53
    for size, a, b in itertools.product((0, 1, 7, 10, 4096), numbers, numbers):
        assert _parse(a, b, size) == _oracle(a, b, size), (len(a), len(b), size)


@given(
    a=st.text(alphabet="0123456789", max_size=6000),
    b=st.text(alphabet="0123456789", max_size=6000),
    size=st.integers(min_value=0, max_value=2**40),
)
def test_any_digit_strings_mean_what_they_say(a, b, size):
    assert _parse(a, b, size) == _oracle(a, b, size)


class _OneShare:
    """Hands ShareRouter one ready snapshot directory."""

    def __init__(self, snap_dir: Path) -> None:
        self.snap_dir = snap_dir
        self.released = 0

    def acquire(self, share_id: str):
        return ("snap-1", self.snap_dir) if share_id == "s1" else None

    def release(self, share_id: str, snapshot_id: str) -> None:
        self.released += 1


@pytest.mark.stubbed_backend
def test_the_router_answers_416_or_206_never_raises(tmp_path):
    snap = tmp_path / "snap"
    (snap / "artifacts").mkdir(parents=True)
    data = bytes(range(256)) * 4
    sha = hashlib.sha256(data).hexdigest()
    (snap / "artifacts" / sha).write_bytes(data)
    service = _OneShare(snap)
    router = ShareRouter(service, {})  # type: ignore[arg-type]
    for header, status in (
        ("bytes=" + "1" * 4301 + "-", 416),
        ("bytes=-" + "9" * 5000, 206),
        ("bytes=0-" + "9" * 5000, 206),
        ("bytes=" + "0" * 5000 + "5-6", 206),
    ):
        response = router.handle(
            {
                "share_id": "s1",
                "method": "GET",
                "path": f"/api/artifacts/{sha}",
                "headers": {"range": header},
            }
        )
        assert response["status"] == status, header[:40]
        body = response.get("body")
        if body is not None and not isinstance(body, bytes):
            b"".join(body)
    assert service.released == 4
