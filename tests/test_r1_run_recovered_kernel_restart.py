"""R1-RUN-13: a recovered kernel that is gone is not "active".

Reproduced on the scripted daemon (batch 2): a restore finished (`publish`
then `session: completed`, read as ``active``), then the daemon restarted.
The kernel that recovery rebuilt went with the old process, but
``GET /frames/{id}/recovery`` still read ``active`` and restore was
disabled with "kernel is already active", so the session's state could not
be restored from its checkpoint again. Stopping the recovered kernel did
the same inside one process.

The truthful state with no live generation is ``ended``: restore (from the
checkpoint) and a fresh restart are offered, and the next Cell starts a
fresh kernel. Start-up records it in the journal with a ``release:
completed`` event, ``reason: daemon_restart``; the projection reads an
attempt that published a kernel no longer running as ``ended`` in any case.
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


def _call(handler, method, path, body=None):
    replies = []
    handler._query = lambda: {}
    handler._body = lambda: body or {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def _actions(handler, frame_id):
    code, projection = _call(handler, "GET", f"/frames/{frame_id}/recovery/actions")
    assert code == 200
    return {item["id"]: item for item in projection["actions"]}


def _recovered(tmp_path):
    """A session whose kernel was restored from its checkpoint, through the route."""
    runner, handler = _runner(tmp_path)
    frame_id = runner.store.new_frame(
        kind="turn", project_id="project-domain", status="ready"
    )
    (runner.workspace_for(frame_id) / "analysis.txt").write_text("bytes\n", "utf-8")
    runner.start_kernel(frame_id, "project-domain")
    code, _checkpoint = _call(
        handler, "POST", f"/frames/{frame_id}/checkpoints", {"reason": "r1-run-13"}
    )
    assert code == 200
    runner.stop_kernel(frame_id, "project-domain")
    code, restored = _call(
        handler, "POST", f"/frames/{frame_id}/recovery/actions/restore"
    )
    assert code == 200 and restored["status"] == "active"
    assert _call(handler, "GET", f"/frames/{frame_id}/recovery")[1]["state"] == "active"
    return runner, handler, frame_id


def test_after_a_restart_the_recovered_kernel_reads_ended(tmp_path):
    first, _handler, frame_id = _recovered(tmp_path)
    first.close()

    second, handler = _runner(tmp_path)
    try:
        code, recovery = _call(handler, "GET", f"/frames/{frame_id}/recovery")
        actions = _actions(handler, frame_id)
        settled = list(second.recovery.settled_recoveries)
    finally:
        second.close()

    assert code == 200
    assert recovery["state"] == "ended"
    last = recovery["current"]["events"][-1]
    assert (last["phase"], last["status"]) == ("release", "completed")
    assert last["detail"] == {"reason": "daemon_restart"}
    assert actions["restore"]["enabled"] is True
    assert actions["restart_fresh"]["enabled"] is True
    assert [(item["state"], item["settled_as"]) for item in settled] == [
        ("active", "ended")
    ]


def test_a_kernel_started_after_the_restart_reads_active(tmp_path):
    first, _handler, frame_id = _recovered(tmp_path)
    first.close()

    second, handler = _runner(tmp_path)
    try:
        second.start_kernel(frame_id, "project-domain")
        code, recovery = _call(handler, "GET", f"/frames/{frame_id}/recovery")
        actions = _actions(handler, frame_id)
    finally:
        second.close()

    assert code == 200
    assert recovery["state"] == "active"
    assert actions["restore"]["reason"] == "kernel is already active"


def test_a_stopped_recovered_kernel_reads_ended(tmp_path):
    runner, handler, frame_id = _recovered(tmp_path)
    try:
        runner.stop_kernel(frame_id, "project-domain")
        code, recovery = _call(handler, "GET", f"/frames/{frame_id}/recovery")
        actions = _actions(handler, frame_id)
    finally:
        runner.close()

    assert code == 200
    assert recovery["state"] == "ended"
    assert recovery["current"]["state"] == "active"  # the attempt itself succeeded
    assert actions["restore"]["enabled"] is True
