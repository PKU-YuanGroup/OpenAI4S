"""A decision a caller cannot resolve answers one way, whether or not it exists.

``POST /frames/<id>/decision`` refuses a decision that belongs to another
conversation. If that refusal differs from the one for an id that never
existed, the route says which decision ids exist in other conversations.

| rule | where | cases |
|------|-------|-------|
| another conversation's decision and a made-up id get the same status and the same body, and the other conversation's request stays pending | the route, through the real handler and ``PermissionBroker`` | the other decision held durably (after a restart) and held live (a thread waiting on it) x allow and deny x 3 scopes |
| the same at the broker | ``PermissionBroker.resolve_result`` | as above |
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.permissions import broker
from openai4s.server import gateway as gateway_mod


class _Hub:
    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)

        return emit

    def broadcast(self, root_frame_id, event):
        self.emitter(root_frame_id)(event)

    def has_subscriber(self, root_frame_id):
        del root_frame_id
        return False

    def drop_frame(self, root_frame_id):
        del root_frame_id


def _call(handler, path, body):
    replies = []
    handler._query = lambda: {}
    handler._body = lambda: body
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api("POST", path)
    assert replies
    return replies[-1]


@pytest.fixture
def two_sessions(tmp_path):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    mine = runner.store.new_frame(kind="turn", project_id="p", status="ready")
    other = runner.store.new_frame(kind="turn", project_id="p", status="ready")
    handler = object.__new__(gateway_mod.make_handler(config, hub, runner))
    try:
        yield runner, handler, mine, other
    finally:
        runner.close()


def _durable_decision(runner, frame_id: str, decision_id: str) -> None:
    runner.store.create_permission_request(
        decision_id=decision_id,
        root_frame_id=frame_id,
        frame_id=frame_id,
        project_id="p",
        tool="save_artifact",
        target="x.csv",
        payload={"type": "await_permission", "frame_id": frame_id},
        canonical_arguments=[{"name": "x.csv"}],
    )


_ANSWERS = [
    (allow, scope) for allow in (True, False) for scope in ("once", "session", "always")
]


@pytest.mark.parametrize(("allow", "scope"), _ANSWERS)
def test_another_sessions_stored_decision_reads_as_one_that_never_existed(
    two_sessions, allow, scope
):
    runner, handler, mine, other = two_sessions
    _durable_decision(runner, other, "dec-of-the-other-session")
    body = {"allow": allow, "scope": scope}

    theirs = _call(
        handler,
        f"/frames/{mine}/decision",
        {**body, "decision_id": "dec-of-the-other-session"},
    )
    made_up = _call(
        handler,
        f"/frames/{mine}/decision",
        {**body, "decision_id": "dec-nobody-ever-made"},
    )

    assert theirs == made_up
    assert theirs[0] == 404 and theirs[1]["code"] == "decision_not_found"
    request = runner.store.get_permission_request("dec-of-the-other-session")
    assert request["state"] == "pending"
    # Its owner still resolves it.
    assert broker().resolve_result(
        "dec-of-the-other-session",
        allow=False,
        store=runner.store,
        root_frame_id=other,
    )["ok"]


@pytest.mark.parametrize(("allow", "scope"), _ANSWERS)
def test_another_sessions_live_decision_reads_as_one_that_never_existed(
    two_sessions, allow, scope
):
    runner, handler, mine, other = two_sessions
    events: list[dict] = []
    answered: dict = {}
    broker().register_channel(other, events.append, store=runner.store)
    waiter = threading.Thread(
        target=lambda: answered.update(
            result=broker().gate(
                store=runner.store,
                frame_id=other,
                method="mcp_call",
                target="lab/send",
                canonical_arguments=[{"server": "lab", "tool": "send"}],
                timeout=30,
            )
        ),
        daemon=True,
    )
    waiter.start()
    live_id = None
    try:
        for _ in range(1000):
            asks = [e for e in events if e.get("type") == "await_permission"]
            if asks:
                live_id = asks[0]["decision_id"]
                break
            time.sleep(0.01)
        assert live_id, "the other session's request never raised a card"
        body = {"allow": allow, "scope": scope}

        theirs = _call(
            handler, f"/frames/{mine}/decision", {**body, "decision_id": live_id}
        )
        made_up = _call(
            handler,
            f"/frames/{mine}/decision",
            {**body, "decision_id": "dec-nobody-ever-made"},
        )

        assert theirs == made_up
        assert theirs[0] == 404 and theirs[1]["code"] == "decision_not_found"
        assert "result" not in answered, "the other session's request was answered"
        at_broker = broker().resolve_result(
            live_id, allow=allow, scope=scope, store=runner.store, root_frame_id=mine
        )
        assert at_broker == broker().resolve_result(
            "dec-nobody-ever-made",
            allow=allow,
            scope=scope,
            store=runner.store,
            root_frame_id=mine,
        )
    finally:
        if live_id:
            broker().resolve_result(
                live_id, allow=False, store=runner.store, root_frame_id=other
            )
        waiter.join(10)
        broker().unregister_channel(other)
    assert not waiter.is_alive()
    assert answered["result"]["allow"] is False
