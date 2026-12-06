"""Property test for a WebSocket client resuming a session's event stream.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A reconnecting client was answered as caught up on a stream whose events it never received: a cursor from a daemon that has since restarted, or one sent with no epoch | ``test_a_resuming_client_sees_the_whole_stream_or_is_told_of_the_gap`` | 37c90869a, 5dd77b4cb |
"""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from openai4s.server.gateway import WSHub

_FRAME = "f1"


class _Conn:
    """The parts of a WebSocket connection the hub uses, recording each frame."""

    def __init__(self) -> None:
        self.subs: set[str] = set()
        self.alive = True
        self.sent: list[dict[str, Any]] = []

    def send_json(self, obj: dict[str, Any]) -> None:
        self.sent.append(dict(obj))

    def refresh_visibility(self, root_frame_id: str) -> None:
        return None

    def may_receive(self, root_frame_id: str) -> bool:
        return True


#: A turn's stream events and the idle deltas between turns: the first opens
#: a resume window, the second and third are buffered inside one, and the last
#: is numbered without being buffered.
_KINDS = (
    {"type": "text_reset"},
    {"type": "text_chunk", "d": "x"},
    {"type": "frame_update", "status": "processing"},
    {"type": "frame_meta", "title": "t"},
)


def _events(max_size: int) -> st.SearchStrategy[list[dict[str, Any]]]:
    return st.lists(st.sampled_from(_KINDS), max_size=max_size)


def _emit(hub: WSHub, kinds: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    """Broadcast each event, tagged so the copy a client holds can be traced to
    the one broadcast. Returns the ones the hub numbered: its stream."""
    numbered = []
    for index, kind in enumerate(kinds):
        event = {**kind, "eid": f"{label}-{index}"}
        hub.broadcast(_FRAME, event)
        if "seq" in event:
            numbered.append(event)
    return numbered


@given(
    before=_events(6),
    away=_events(6),
    restarted=st.booleans(),
    after=_events(6),
    legacy=st.booleans(),
    ahead=st.sampled_from([0, 0, 0, 1, 3]),
)
def test_a_resuming_client_sees_the_whole_stream_or_is_told_of_the_gap(
    before: list[dict[str, Any]],
    away: list[dict[str, Any]],
    restarted: bool,
    after: list[dict[str, Any]],
    legacy: bool,
    ahead: int,
) -> None:
    """A client that resubscribes with a cursor is either told `gap` or ends
    up holding exactly the stream the hub it reached has numbered -- never a
    cursor from a daemon that has since restarted, an epoch-less cursor it
    cannot place, or a position that stream has not reached taken as caught
    up; a current client that missed nothing is not sent a gap.

    Generalises: 37c90869a, 5dd77b4cb
    """
    first = WSHub()
    client = _Conn()
    first.add(client)
    first.subscribe(_FRAME, client)
    epoch = next(
        (e.get("epoch") for e in client.sent if e["type"] == "replay_begin"), None
    )
    _emit(first, before, "first")
    held = [e for e in client.sent if "seq" in e]
    cursor = max((int(e["seq"]) for e in held), default=0)

    client.alive = False
    first.remove(client)
    stream = list(held)
    stream += _emit(first, away, "first-away")
    hub = first
    if restarted:
        hub = WSHub()
        stream = _emit(hub, after, "second")
    if ahead:
        # A position past the end of the stream the client is about to reach.
        cursor = len(stream) + ahead

    resumed = _Conn()
    hub.add(resumed)
    hub.subscribe(_FRAME, resumed, since_seq=cursor, epoch=None if legacy else epoch)
    # Silence says "nothing to catch up on" as plainly as `gap: false`.
    begin = next(
        (e for e in resumed.sent if e["type"] == "replay_begin"), {"gap": False}
    )
    replayed = [e for e in resumed.sent if "seq" in e]

    if cursor and not begin["gap"]:
        assert cursor <= len(stream)
        view = [e["eid"] for e in held if int(e["seq"]) <= cursor]
        view += [e["eid"] for e in replayed if int(e["seq"]) > cursor]
        assert view == [e["eid"] for e in stream]
    if cursor and not restarted and not legacy and not ahead and not away:
        assert not begin["gap"] and not replayed
