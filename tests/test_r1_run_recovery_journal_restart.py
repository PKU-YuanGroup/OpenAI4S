"""R1-RUN-12: a recovery the daemon died under is not "replaying" forever.

Reproduced on the scripted daemon (batch 2, journal_probe.py): ``kill -9``
while a recovery was replaying a Cell left its journal's newest event
``replay: completed``, which the projection reads as ``replaying``. At the
next start nothing was running it, yet ``GET /frames/{id}/recovery`` kept
saying ``replaying`` and every action was disabled with "recovery already
running" -- the session's kernel could never be recovered or restarted.

Start-up now ends every attempt left in a running phase with a terminal
``restore: failed`` event whose detail carries ``reason: daemon_restart``,
so the card reads ``failed`` and retry / restart fresh are offered again.
A workspace revert is left to its own barrier.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        return lambda event: self.events.append(event)

    def broadcast(self, root_frame_id, event):
        self.events.append(event)

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        pass


def _runner(data_dir):
    config = Config(
        data_dir=data_dir, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, hub, runner))
    return runner, handler


def _get(handler, path):
    replies = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api("GET", path)
    return replies[-1]


def _journal(store, frame_id, recovery_id, events):
    for phase, status in events:
        store.append_recovery_event(
            recovery_id=recovery_id,
            root_frame_id=frame_id,
            branch_id=frame_id,
            phase=phase,
            status=status,
            detail={},
        )


def _actions(handler, frame_id):
    code, projection = _get(handler, f"/frames/{frame_id}/recovery/actions")
    assert code == 200
    return {item["id"]: item for item in projection["actions"]}


RUNNING = [
    ("restore", "started"),
    ("build", "completed"),
    ("bootstrap", "completed"),
    ("replay", "completed"),
]


def test_a_recovery_left_replaying_ends_failed_at_the_next_start(tmp_path):
    first, handler = _runner(tmp_path)
    frame_id = first.store.new_frame(kind="turn", project_id="default", status="ready")
    _journal(first.store, frame_id, "recovery-dead", RUNNING)
    try:
        # What the killed daemon left: a running recovery, every action off.
        assert _get(handler, f"/frames/{frame_id}/recovery")[1]["state"] == "replaying"
        assert not _actions(handler, frame_id)["restart_fresh"]["enabled"]
    finally:
        first.close()

    second, handler = _runner(tmp_path)
    try:
        code, recovery = _get(handler, f"/frames/{frame_id}/recovery")
        actions = _actions(handler, frame_id)
        settled = list(getattr(second.recovery, "settled_recoveries", ["missing"]))
    finally:
        second.close()

    assert code == 200
    assert recovery["state"] == "failed"
    last = recovery["current"]["events"][-1]
    assert (last["phase"], last["status"]) == ("restore", "failed")
    assert last["detail"]["reason"] == "daemon_restart"
    assert "restarted" in last["detail"]["error"]
    # The person can act again: a fresh restart, and nothing says "running".
    assert actions["restart_fresh"]["enabled"] is True
    assert all(
        action["reason"] != "recovery already running" for action in actions.values()
    )
    assert settled == [
        {
            "recovery_id": "recovery-dead",
            "root_frame_id": frame_id,
            "branch_id": frame_id,
            "state": "replaying",
            "settled_as": "failed",
            "reason": "daemon_restart",
        }
    ]


@pytest.mark.parametrize(
    "events",
    [
        [("restore", "started"), ("build", "completed"), ("validate", "partial")],
        [("restore", "started"), ("restore", "failed")],
        [("revert_workspace", "started")],
    ],
    ids=["partial", "failed", "workspace-revert"],
)
def test_an_ended_attempt_or_a_revert_is_left_as_it_was(tmp_path, events):
    first, _handler = _runner(tmp_path)
    frame_id = first.store.new_frame(kind="turn", project_id="default", status="ready")
    _journal(first.store, frame_id, "recovery-x", events)
    first.close()

    second, _handler = _runner(tmp_path)
    try:
        rows = second.store.list_recovery_events(recovery_id="recovery-x")
        settled = list(getattr(second.recovery, "settled_recoveries", ["missing"]))
    finally:
        second.close()

    assert [(row["phase"], row["status"]) for row in rows] == events
    assert settled == []
