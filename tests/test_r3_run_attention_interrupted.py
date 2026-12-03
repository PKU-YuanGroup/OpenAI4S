"""R3-RUN-3: the home board does not call a restart-interrupted session "Failed".

R2-21 words a session whose turn a daemon restart ended "Interrupted" in the
session lists, apart from the red "Failed" of a real error. The home page's
"Needs attention" board did not learn it: H-88 lists every unseen ``failed``
session as a ``failed`` card, state ``failed``, severity ``high``. After a
restart each session that was mid-turn -- the case R2-21 is about -- sat at
the top of Home as a high-severity failure, and the Recent list, which leaves
out a session that has a card above, never showed its "Interrupted" tag.

The card of such a session now says ``state: "interrupted"`` with the
severity of a stop (``medium``): nothing failed, and the request can be sent
again. A session that really failed keeps ``failed`` / ``high``.
"""

from __future__ import annotations

from openai4s.server import attention
from openai4s.store import get_store
from tests.test_attention_view import _Client
from tests.test_r1_run_restart_settles_turn import _turn_left_running
from tests.test_review import _cfg


def _cards(client) -> dict[str, dict]:
    status, body = client.get("/attention")
    assert status == 200, body
    return {item["frame_id"]: item for item in body["items"]}


def test_an_interrupted_session_is_not_a_failure_card(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    cut = _turn_left_running(store)
    client = _Client(tmp_path)  # a daemon starting on that data dir
    try:
        assert client.store.get_frame(cut)["status"] == "failed"
        broken = client.session("Broken fit")
        client.store.add_message(root_frame_id=broken, role="user", content="Fit")
        client.store.add_message(
            root_frame_id=broken,
            role="assistant",
            content="The turn failed: the provider rejected the key.",
            metadata={"failure": {"request_id": "req-1"}},
        )
        client.store.update_frame(broken, status="processing")
        client.store.update_frame(broken, status="failed")

        cards = _cards(client)
        assert cards[cut]["source_kind"] == "failed"
        assert (cards[cut]["state"], cards[cut]["severity"]) == (
            "interrupted",
            "medium",
        )
        assert cards[cut]["target"]["dock"] in attention.DOCKS
        # A turn that really failed is as it was.
        assert (cards[broken]["state"], cards[broken]["severity"]) == (
            "failed",
            "high",
        )

        # Opened, it leaves the board like any other ending.
        status, body = client._call("POST", f"/frames/{cut}/seen", body={})
        assert status == 200, body
        assert cut not in _cards(client)
    finally:
        client.close()
