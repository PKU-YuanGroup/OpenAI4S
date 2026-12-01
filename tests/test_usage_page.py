"""G-128: the personal Usage page, from the model calls already recorded.

There was no cross-session usage view except the team admin's ledger. The
page sums the Action Ledger's per-call usage by day, session and model, with
new input, cached input and output apart; calls whose usage the provider did
not report are counted but add no tokens; imported sessions are left out;
in team mode a person sees only the sessions they own.
"""

from __future__ import annotations

import io
import json
import time

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, usage_routes
from openai4s.store import get_store

DAY = 86_400_000


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _store(tmp_path):
    return get_store(tmp_path / "openai4s.db")


def _call(store, root, model, usage, *, at, kind="native_tools"):
    return store.append_action_group(
        root_frame_id=root,
        turn_id="t-" + str(at),
        kind=kind,
        model=model,
        provider="chatgpt",
        usage=usage,
        created_at=at,
    )


def _seed(store, now):
    a = store.new_frame(kind="turn", project_id="default", status="done")
    store.update_frame(a, name="Titration fit")
    b = store.new_frame(kind="turn", project_id="default", status="done")
    child = store.new_frame(
        kind="delegate", project_id="default", parent_id=b, status="done"
    )
    imported = store.new_frame(kind="turn", project_id="default", status="done")
    _call(
        store,
        a,
        "model-a",
        {"input_tokens": 1000, "cache_read": 600, "output_tokens": 50},
        at=now - 1000,
    )
    _call(
        store,
        a,
        "model-a",
        {"input_tokens": 2000, "output_tokens": 100, "reasoning_tokens": 40},
        at=now - DAY - 1000,
    )
    # No usage reported: a call, not zero tokens.
    _call(store, b, "model-b", None, at=now - 2000)
    _call(
        store,
        child,
        "model-b",
        {"input_tokens": 300, "output_tokens": 30},
        at=now - 3000,
    )
    # Not a model call, and an imported session's calls: neither counts.
    _call(
        store,
        a,
        "model-a",
        {"input_tokens": 9, "output_tokens": 9},
        at=now,
        kind="trust",
    )
    _call(store, imported, "model-z", None, at=now - 10, kind="session_import")
    _call(
        store,
        imported,
        "model-z",
        {"input_tokens": 99999, "output_tokens": 9999},
        at=now - 20,
    )
    # Older than the range.
    _call(
        store, a, "model-a", {"input_tokens": 5, "output_tokens": 5}, at=now - 40 * DAY
    )
    return a, b, child


def test_usage_is_summed_by_day_session_and_model(tmp_path):
    store = _store(tmp_path)
    now = int(time.time() * 1000)
    a, b, child = _seed(store, now)
    data = store.governance.personal_usage(since_ms=now - 6 * DAY, until_ms=now)

    assert data["total"] == {
        "calls": 4,
        "fresh_input": 400 + 2000 + 300,
        "cached_input": 600,
        "output": 50 + 100 + 30,
        "reasoning": 40,
        "unknown_calls": 1,
    }
    # Every day of the range is listed, with or without calls.
    assert len(data["days"]) >= 7
    assert sum(day["calls"] for day in data["days"]) == 4
    sessions = {row["session_id"]: row for row in data["sessions"]}
    # The delegated child's call belongs to its session.
    assert set(sessions) == {a, b}
    assert sessions[a]["name"] == "Titration fit"
    assert sessions[a]["calls"] == 2 and sessions[a]["cached_input"] == 600
    assert sessions[b]["calls"] == 2 and sessions[b]["unknown_calls"] == 1
    assert sessions[b]["fresh_input"] == 300
    assert data["sessions"][0]["session_id"] == a  # most tokens first
    models = {row["model"]: row for row in data["models"]}
    assert set(models) == {"model-a", "model-b"}
    assert models["model-a"]["output"] == 150


def test_a_team_member_sees_only_their_own_sessions(tmp_path):
    store = _store(tmp_path)
    now = int(time.time() * 1000)
    a, b, _child = _seed(store, now)
    store.team.set_session_owner(a, "u-alice")
    store.team.set_session_owner(b, "u-bob")
    alice = store.governance.personal_usage(
        since_ms=now - 6 * DAY, until_ms=now, user_id="u-alice"
    )
    assert [row["session_id"] for row in alice["sessions"]] == [a]
    assert alice["total"]["calls"] == 2
    bob = store.governance.personal_usage(
        since_ms=now - 6 * DAY, until_ms=now, user_id="u-bob"
    )
    assert [row["session_id"] for row in bob["sessions"]] == [b]
    nobody = store.governance.personal_usage(
        since_ms=now - 6 * DAY, until_ms=now, user_id="u-carol"
    )
    assert nobody["total"]["calls"] == 0 and nobody["sessions"] == []


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(path):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = "GET"
        handler.path = f"/api/v1{path}"
        handler.headers = {"Content-Length": "0", local_auth.TOKEN_HEADER: token}
        handler.rfile = io.BytesIO(b"")
        handler._route("GET")
        return sent

    return runner, call


def test_the_route_offers_seven_and_thirty_days(tmp_path):
    runner, call = _api(tmp_path)
    try:
        now = int(time.time() * 1000)
        _seed(runner.store, now)
        week = call("/usage?days=7&tz=480")
        assert week["code"] == 200
        assert week["body"]["days_range"] == 7
        assert len(week["body"]["days"]) == 7
        assert week["body"]["scope"] == "all_sessions"
        assert week["body"]["total"]["calls"] == 4
        month = call("/usage?days=30")
        assert len(month["body"]["days"]) == 30
        # The 40-day-old call is outside both ranges.
        assert month["body"]["total"]["calls"] == 4
        assert call("/usage?days=3")["code"] == 400
        assert call("/usage?days=7&tz=abc")["code"] == 400
        assert usage_routes.RANGES_DAYS == (7, 30)
    finally:
        runner.close()
