"""Properties of the tools a CLI or delegated Agent offers its model.

The provider ``tools=`` list and the ``search_capabilities`` result are two
places the model learns which tools it can call. Each has named a tool the run
could never execute: an approval-required tool with no approval path in this
posture, a tool that needs the Web gateway's native capture transaction, or a
tool the provider list had already hidden but the search still called
visible. Every such call cost a turn.

| Bug class | Property | Fixes |
| --- | --- | --- |
| The model is offered, or told it can see, a tool this run's posture could never execute | `test_the_model_is_offered_and_told_of_the_same_runnable_tools` | 0afb6371d, 234aed114, 892a9ef5d |
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig

_QUERIES = [
    "run python cell computation in the background",
    "define a dynamic tool",
    "import a science dataset",
    "list files in a directory",
    "download a file from the web",
]
#: (permission tool, decision) set for every target, or none.
_RULES = [
    None,
    ("dynamic_tool_define", "allow"),
    ("exec_background", "allow"),
    ("list_dir", "deny"),
]


@pytest.fixture(scope="module")
def catalog_base(tmp_path_factory):
    return tmp_path_factory.mktemp("prop-catalog")


#: One Agent for every example of the test that builds it. Built inside the
#: test, not in a module fixture: conftest closes every open Store as each
#: test starts, which would close a fixture-built Agent's store.
_AGENTS: dict[str, tuple[Any, Any]] = {}


def _cli_agent(base) -> tuple[Any, Any]:
    from openai4s.agent import loop as loop_mod

    key = str(base)
    if key not in _AGENTS:
        agent = loop_mod.Agent(
            cfg=Config(
                data_dir=base / "data",
                llm=LLMConfig(provider="deepseek", api_key="test-key"),
                max_turns=1,
            ),
            use_skills=False,
            allow_delegate=False,
            workspace=str(base),
        )
        catalog = agent.dispatcher.tool_catalog()
        catalog.activate_groups(
            *(str(group["id"]) for group in catalog.group_metadata())
        )
        _AGENTS.clear()
        _AGENTS[key] = (agent, catalog)
    return _AGENTS[key]


def _with_rule(store, rule):
    """Set ``rule`` for every target; return how to put the old one back."""

    if rule is None:
        return lambda: None
    tool, decision = rule
    previous = [
        row
        for row in store.get_permission_rules_for_tool(tool)
        if row.get("scope") == "global" and row.get("pattern", "*") == "*"
    ]
    rule_id = store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern="*", decision=decision
    )

    def restore() -> None:
        store.delete_permission_rule(rule_id)
        for row in previous:
            store.set_permission_rule(
                scope="global",
                scope_id="",
                tool=tool,
                pattern="*",
                decision=str(row["decision"]),
            )

    return restore


# max_examples lowered from 100: each example projects the real catalog (~90
# tools) and runs a capability search through the dispatcher, so 100 examples
# take about 3 s; 40 cover a third of the 120 postures and queries in 1.5 s.
@settings(max_examples=40)
@given(
    unattended=st.sampled_from([None, "deny", "allow"]),
    channel=st.booleans(),
    rule=st.sampled_from(_RULES),
    query=st.sampled_from(_QUERIES),
)
@example(unattended=None, channel=False, rule=None, query=_QUERIES[0]).via("234aed114")
@example(unattended=None, channel=False, rule=None, query=_QUERIES[1]).via("0afb6371d")
@example(unattended="allow", channel=False, rule=None, query=_QUERIES[2]).via(
    "892a9ef5d"
)
def test_the_model_is_offered_and_told_of_the_same_runnable_tools(
    catalog_base, unattended, channel, rule, query
):
    """Under any approval posture, the tools a CLI Agent declares to its
    provider and the tools ``search_capabilities`` calls visible are the same
    set: a matched group's tools are each either offered or named unavailable,
    never both; a tool that needs the Web gateway's native capture is never
    offered; and when a person or the unattended posture can approve, nothing
    else is hidden but a tool denied for every target.

    Generalises: 0afb6371d, 234aed114, 892a9ef5d
    """

    from openai4s.permissions import broker

    agent, catalog = _cli_agent(catalog_base)
    store = agent.dispatcher.store
    root = str(agent.frame_id)
    restore = _with_rule(store, rule)
    env = {} if unattended is None else {"OPENAI4S_UNATTENDED_APPROVAL": unattended}
    try:
        with patch.dict(os.environ, env):
            if unattended is None:
                os.environ.pop("OPENAI4S_UNATTENDED_APPROVAL", None)
            if channel:
                broker().register_channel(root, lambda _event: None)
            try:
                offered = {spec.name for spec in agent._model_tool_specs(catalog, [])}
                found = agent.dispatcher("search_capabilities", [{"query": query}])
            finally:
                if channel:
                    broker().unregister_channel(root)
    finally:
        restore()

    visible = set(found["visible_tools"])
    unavailable = {
        row["name"]: row["reason"] for row in found.get("unavailable_tools", [])
    }
    assert visible <= offered, sorted(visible - offered)
    assert not (set(unavailable) & offered), sorted(set(unavailable) & offered)
    for group in found["matched_groups"]:
        assert set(group["tools"]) <= offered, (group["id"], group["tools"])
    for name in offered - {"finalize_response"}:
        assert not getattr(catalog.get(name), "requires_native_capture", False), name
    if channel or unattended == "allow":
        # Someone can approve: only a deny for every target or the native
        # capture transaction can keep a tool from the model.
        hidden = {tool.name for tool in catalog.tools()} - offered
        for name in hidden:
            tool = catalog.get(name)
            assert getattr(tool, "requires_native_capture", False) or rule == (
                tool.host_method,
                "deny",
            ), name
    for name, reason in unavailable.items():
        if getattr(catalog.get(name), "requires_native_capture", False):
            assert reason == "native_capture_unavailable", (name, reason)
