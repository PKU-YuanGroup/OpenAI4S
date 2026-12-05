"""G-67/G-68: a delegated child is named by its task, its role is a badge.

A recorded fan-out of three children was titled by the raw head of its spec
(``Sub-agent · [{"name": "GENERAL", "request": "…``) and each child was named
``GENERAL``, so the three were told apart only by their ids. These pin what
replaced that: the step card's begin input names every child, the runtime
gives each child the same distinct title plus its role, and a child's relayed
steps carry that title so the card can group them per child.
"""

from __future__ import annotations

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import get_config
from openai4s.host.delegation_view import role_of, step_input, title_of, titles_for
from openai4s.host_dispatch import _short, _step_begin

pytestmark = pytest.mark.stubbed_backend

_PREAMBLE = "你是模拟研究的子任务执行者。"
_FANOUT = [
    {
        "name": "GENERAL",
        "request": _PREAMBLE + "请运行 rho=0.0 的独立情形，500 次重复。",
    },
    {
        "name": "GENERAL",
        "request": _PREAMBLE + "请运行 rho=0.5 的正相关情形，500 次重复。",
    },
    {
        "name": "GENERAL",
        "request": _PREAMBLE + "请运行 rho=-0.1 的负相关情形，500 次重复。",
    },
]


def _submitted():
    return {
        "stop_reason": "submitted",
        "submitted_output": {
            "output": {"ok": True},
            "completion_bullets": ["Completed child work"],
        },
        "final_message": None,
    }


def test_the_begin_view_names_each_child_and_never_shows_the_raw_spec():
    kind, _title, view = _step_begin("delegate", [{"request": _FANOUT}])

    assert kind == "delegate"
    # The raw head (`[{"name": "GENERAL", ...`) was the card's title.
    assert view["request"] == ""
    assert [child["role"] for child in view["children"]] == ["GENERAL"] * 3
    titles = [child["title"] for child in view["children"]]
    assert len(set(titles)) == 3, titles
    assert all("GENERAL" not in title for title in titles), titles
    assert not any(title.startswith("你是") for title in titles), titles
    assert "rho=0.5" in titles[1]
    # The whole spec stays available, pretty-printed, for the details block.
    assert view["spec"].startswith("{\n")
    assert '"request": [' in view["spec"]


def test_a_single_text_request_keeps_its_request_and_gains_a_title():
    view = step_input(
        {"request": "Fit the dose-response curve. Then plot it."}, short=_short
    )
    assert view["request"].startswith("Fit the dose-response curve.")
    assert view["children"] == [{"title": "Fit the dose-response curve", "role": None}]


def test_title_and_role_rules():
    # An explicit title wins; a role never becomes the title.
    assert title_of({"title": "Positive corr", "name": "GENERAL", "request": "x"}) == (
        "Positive corr"
    )
    assert role_of({"name": "GENERAL"}) == "GENERAL"
    assert role_of({"name": "EXPLORE"}) == "SCOUT"
    # A name that is not a specialist is a label, not a role.
    assert role_of({"name": "assay-reader"}) is None
    assert title_of({"name": "assay-reader", "request": "Read the plate."}) == (
        "assay-reader"
    )
    # A decimal point does not end the first clause.
    assert title_of(
        {"request": "Simulate rho=0.5 with 500 replicates. Then save."}
    ) == ("Simulate rho=0.5 with 500 replicates")
    # A persona prefix the Host service prepended is not the task.
    persona = "You are acting as the specialist **GENERAL**.\nBe careful.\n\n"
    assert title_of(
        {"request": persona + "Count the reads.", "_persona_chars": len(persona)}
    ) == ("Count the reads")
    # Identical openers are told apart within one call.
    assert titles_for([{"request": "Run it."}, {"request": "Run it."}]) == [
        "Run it · 1",
        "Run it · 2",
    ]


def test_the_runtime_names_children_like_the_card_and_relays_the_title(monkeypatch):
    forwarded: list[dict] = []

    def fake_run(self, task):
        del task
        self.dispatcher.on_step(
            {"phase": "begin", "step_id": f"s-{id(self)}", "kind": "skill", "input": {}}
        )
        self.dispatcher.on_step(
            {"phase": "end", "step_id": f"s-{id(self)}", "status": "done"}
        )
        return _submitted()

    monkeypatch.setattr(loop_mod.Agent, "run", fake_run)
    runner = DelegationRunner(get_config(), child_step_sink=forwarded.append)
    try:
        results = runner({"request": _FANOUT})
        snapshots = runner.children()
    finally:
        runner.close()

    card_titles = [
        child["title"]
        for child in step_input({"request": _FANOUT}, short=_short)["children"]
    ]
    assert [result["title"] for result in results] == card_titles
    assert [result["role"] for result in results] == ["GENERAL"] * 3
    assert sorted(snap["title"] for snap in snapshots) == sorted(card_titles)
    assert all(snap["role"] == "GENERAL" for snap in snapshots)

    begins = [ev for ev in forwarded if ev.get("phase") == "begin"]
    assert len(begins) == 3
    relayed = {ev["input"]["delegation"]["child_title"] for ev in begins}
    assert relayed == set(card_titles)
    assert {ev["input"]["delegation"]["child_role"] for ev in begins} == {"GENERAL"}


def test_the_step_card_projection_carries_title_and_role():
    from openai4s.host_dispatch import _delegate_step_projection

    output, _summary, _status = _delegate_step_projection(
        [
            {
                "child_id": "c-1",
                "name": "GENERAL",
                "title": "Independent",
                "role": "GENERAL",
                "task_status": "completed",
                "stop_reason": "submitted",
            }
        ],
        True,
    )
    child = output["children"][0]
    assert child["title"] == "Independent"
    assert child["role"] == "GENERAL"
