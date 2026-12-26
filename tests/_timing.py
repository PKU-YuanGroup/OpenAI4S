"""What a test may claim about time on a machine that is busy with other work.

A limit on the wall clock turns red there although nothing became slower. So a
test that guards how a reading grows compares processor time with processor
time, and a test that guards an order of events waits for the event.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable

#: Seconds a test waits for an event that has to come, such as a turn reaching
#: its loop on another thread. It claims nothing about speed; it only ends a
#: wait that would never end. The first turn of a process reads every Skill,
#: which takes 1 to 3 s of processor time. With every process held sixteen times
#: slower, which other test runs on the same machine have done too, the longest
#: of these waits took 53 s.
RENDEZVOUS_TIMEOUT = 120

_PIECES = 16


def _processor_seconds(read: Callable[[str], object], texts: Iterable[str]) -> float:
    started = time.thread_time()
    for text in texts:
        read(text)
    return time.thread_time() - started


def assert_reading_time_is_linear(read: Callable[[str], object], text: str) -> None:
    """Reading ``text`` at once costs about what reading it in 16 pieces costs.

    The two cost the same when the time grows with the length, and the first
    costs 16 times the second when it grows with the square of it; the limit
    is halfway, at 4 times. Both are processor time of this thread, taken one
    after the other: a busy machine makes a test wait, which is not counted,
    and a slow one makes both take longer. What only adds to one of them, such
    as a garbage collection (0.1 s in a large process, where the shortest
    reading takes 0.04 s), does not come back every time: each is the least of
    up to three tries.
    """

    size = len(text) // _PIECES + 1
    pieces = [text[at : at + size] for at in range(0, len(text), size)]
    whole = in_pieces = math.inf
    for _ in range(3):
        whole = min(whole, _processor_seconds(read, [text]))
        in_pieces = min(in_pieces, _processor_seconds(read, pieces))
        if whole < 4 * in_pieces:
            return
    raise AssertionError(
        f"{len(text):,} characters took {whole:.2f} s of processor time at once"
        f" and {in_pieces:.2f} s in {_PIECES} pieces"
    )
