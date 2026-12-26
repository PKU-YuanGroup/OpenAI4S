"""The growth check in ``tests/_timing.py``, on readers whose cost is given.

The tests that use it pass as long as the reading stays linear, so none of them
would notice a check that lets everything through.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests import _timing

_TEXT = "x" * 48_000


class _Reader:
    """Reads on a clock of its own, which ``cost(size, call)`` moves on."""

    def __init__(self, monkeypatch, cost):
        self.now, self.calls, self._cost = 0.0, 0, cost
        clock = SimpleNamespace(thread_time=lambda: self.now)
        monkeypatch.setattr(_timing, "time", clock)

    def __call__(self, text):
        self.calls += 1
        self.now += self._cost(len(text), self.calls)


def test_a_reading_that_grows_with_the_length_passes_at_the_first_try(monkeypatch):
    read = _Reader(monkeypatch, lambda size, call: size)
    _timing.assert_reading_time_is_linear(read, _TEXT)
    assert read.calls == 1 + 16


def test_a_reading_that_grows_with_the_square_of_the_length_fails(monkeypatch):
    read = _Reader(monkeypatch, lambda size, call: size**2)
    with pytest.raises(AssertionError, match="48,000 characters took"):
        _timing.assert_reading_time_is_linear(read, _TEXT)


def test_a_pause_in_one_reading_does_not_fail_a_linear_one(monkeypatch):
    pause = 10 * len(_TEXT)
    read = _Reader(monkeypatch, lambda size, call: size + pause * (call == 1))
    _timing.assert_reading_time_is_linear(read, _TEXT)
    assert read.calls == 2 * (1 + 16)
