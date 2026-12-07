"""Property tests for releasing an execution ticket whose worker never started.

A turn, plan or REPL call submits its ticket before it starts its worker
thread, and ``Thread.start`` can raise. ``abort_unstarted`` is the release for
that ticket: the property submits tickets of any owners into one session,
aborts one of them -- queued or already admitted -- with any error, and reads
the coordinator's own snapshot.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A ticket whose worker never started held the session, or its release died formatting the error | ``test_an_unstarted_ticket_is_released_and_no_other_is_touched`` | 7e3d2f15a, 104088f60 |
"""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.server.execution_coordinator import WebExecutionCoordinator


class _Unprintable(RuntimeError):
    """An error whose ``__str__`` raises, as a broken third-party one can."""

    def __str__(self) -> str:
        raise ValueError("this exception cannot be formatted")


def _error(kind: str) -> BaseException | str:
    if kind == "text":
        return "Thread.start failed"
    if kind == "unprintable":
        return _Unprintable()
    return RuntimeError("can't start new thread")


@given(
    owners=st.lists(
        st.sampled_from(("agent", "user_repl", "recovery", "lifecycle")),
        min_size=1,
        max_size=4,
    ),
    data=st.data(),
    error=st.sampled_from(("text", "exception", "unprintable")),
)
@example(owners=["agent"], data=None, error="exception")
@example(owners=["agent", "user_repl"], data=None, error="unprintable")
def test_an_unstarted_ticket_is_released_and_no_other_is_touched(owners, data, error):
    """Aborting a ticket whose worker never started takes exactly that ticket
    out of the session -- queued or already running, whatever error it is
    given, one whose text cannot be formatted included -- and leaves every
    other ticket where it was.

    Generalises: 7e3d2f15a, 104088f60
    """

    coordinator = WebExecutionCoordinator(lambda session_id: (lambda event: None))
    tickets = [
        coordinator.submit("s", owner=kind, owner_id=f"job-{index}")
        for index, kind in enumerate(owners)
    ]
    which = 0 if data is None else data.draw(st.integers(0, len(tickets) - 1))
    if data is None and len(tickets) > 1:
        which = len(tickets) - 1
    aborted = tickets[which]

    coordinator.abort_unstarted(aborted, _error(error))

    snapshot = coordinator.snapshot("s")
    active = [snapshot["owner"]] if snapshot["owner"] else []
    left = [row["execution_id"] for row in active + snapshot["queue"]]
    assert aborted.execution_id not in left, snapshot
    assert sorted(left) == sorted(
        ticket.execution_id for ticket in tickets if ticket is not aborted
    ), snapshot
