"""H-73: a typed "plan first, run after I confirm" reaches the plan card.

Plan mode was only the request's `plan` flag, and the web prompt told the
model never to open with a plan, so "先给计划，确认后再执行" got an eight-section
Markdown plan as an ordinary answer: no plan card, no Approve button, and the
user had to type "go". A non-plan turn now offers `enter_plan_mode`; calling
it makes the rest of the turn the same plan turn the Plan-first switch
starts, and the draft lands as a plan the card approves.
"""

from __future__ import annotations

from types import SimpleNamespace

import openai4s.server.gateway as gateway_mod
from openai4s.permissions import broker
from openai4s.server.plans import (
    ENTER_PLAN_MODE_NAME,
    enter_plan_turn,
    plan_entry_tools,
)
from tests.test_gateway_engine import (
    _native_call,
    _native_reply,
    _prepare_message_runner,
)

_PLAN = (
    "Here is the plan.\n```json\n"
    '{"title":"FDR study","rationale":"r","confidence":"high",'
    '"scope_and_risks":"Simulated data only.",'
    '"steps":[{"id":"s1","title":"Simulate","deliverables":["sim.csv"]}]}\n```'
)


class _NoToolsDispatcher:
    last_output = None

    def __call__(self, method, args):  # pragma: no cover - must not run
        raise AssertionError(f"no tool may run in a plan turn: {method}")


def test_a_typed_plan_first_request_drafts_a_plan_for_the_card(monkeypatch, tmp_path):
    runner, hub, frame_id = _prepare_message_runner(
        monkeypatch, tmp_path, _NoToolsDispatcher()
    )
    enter, _ = _native_reply(
        "I'll draft the plan first.", [_native_call("p1", ENTER_PLAN_MODE_NAME, {})]
    )
    replies = [enter, {"content": _PLAN, "usage": {}}]
    offered: list[list[str]] = []
    seen: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta
        offered.append([tool.name for tool in kwargs["tools"]])
        seen.append([dict(message) for message in messages])
        return replies.pop(0)

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    broker().register_channel(frame_id, lambda _event: None, store=runner.store)
    try:
        result = runner.run_message(
            frame_id, "default", "先给计划，确认后再执行：模拟一个 FDR 研究"
        )
    finally:
        broker().unregister_channel(frame_id)

    assert result["status"] == "completed"
    # The ordinary turn offered the switch; after it, only a plan turn's tool.
    assert ENTER_PLAN_MODE_NAME in offered[0]
    assert "finalize_response" in offered[0]
    assert offered[1] == ["ask_user"]
    # The call's result carried the draft instruction, in the request's language.
    tool_rows = [m for m in seen[1] if m.get("role") == "tool"]
    assert tool_rows and "[计划模式]" in tool_rows[-1]["content"]
    assert "计划卡" in tool_rows[-1]["content"]
    # The draft is a plan the card approves, not prose.
    plan = runner.store.get_plan_by_frame(frame_id)
    assert plan is not None and plan["status"] == "draft"
    assert plan["steps"][0]["title"] == "Simulate"
    ready = [e for e in hub.events if e.get("type") == "plan_ready"]
    assert ready and ready[-1]["status"] == "draft"
    assert not [e for e in hub.events if e.get("type") == "plan_not_captured"]


def test_nobody_to_approve_refuses_the_switch(monkeypatch, tmp_path):
    runner, hub, frame_id = _prepare_message_runner(
        monkeypatch, tmp_path, _NoToolsDispatcher()
    )
    enter, _ = _native_reply("", [_native_call("p1", ENTER_PLAN_MODE_NAME, {})])
    replies = [enter, {"content": "The answer is 42.", "usage": {}}]
    seen: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta, kwargs
        seen.append([dict(message) for message in messages])
        return replies.pop(0)

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    # No UI channel registered: nobody could approve a draft.
    runner.run_message(frame_id, "default", "Give me the plan first, then run it")
    tool_rows = [m for m in seen[1] if m.get("role") == "tool"]
    assert "no one can approve a plan" in tool_rows[-1]["content"]
    assert runner.store.get_plan_by_frame(frame_id) is None


def test_the_switch_is_offered_only_where_it_can_mean_something():
    plain = SimpleNamespace(plan=False, explore=False, plan_captured=False)
    base = (SimpleNamespace(name="web_search"),)
    plan_tools = (SimpleNamespace(name="ask_user"),)
    offer = plan_entry_tools(plain, base, plan_tools)
    assert [t.name for t in offer([])] == ["web_search", ENTER_PLAN_MODE_NAME]
    assert enter_plan_turn(plain, "Plan it first", lambda: True) is not None
    assert plain.plan is True
    assert [t.name for t in offer([])] == ["ask_user"]
    # A plan turn already is one; an explore turn has nobody to approve.
    assert plan_entry_tools(plain, base, plan_tools) is base
    explore = SimpleNamespace(plan=False, explore=True, plan_captured=False)
    assert plan_entry_tools(explore, base, plan_tools) is base
    assert enter_plan_turn(explore, "x", lambda: True) is None


def test_the_prompt_no_longer_forbids_what_the_user_asked_for():
    prompt = gateway_mod._gateway_prompt_extra()
    assert "`enter_plan_mode`" in prompt
    assert "先给计划，确认后再执行" in prompt
