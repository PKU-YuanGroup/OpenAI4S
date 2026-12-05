"""G-69: a delegation brief has a fixed structure.

A child was handed one free-text ``request``. ``host.delegate`` and the native
``delegate_task`` now accept ``context`` / ``task`` / ``output_format`` /
``constraints`` and compose them into the child's first message under fixed
headings; a free-text ``request`` keeps working, and both prompts tell the
parent how to brief.
"""

from __future__ import annotations

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import get_config
from openai4s.host.delegation import DelegationService
from openai4s.sdk.host import build_host
from openai4s.storage.delegation_attempts import request_sha256
from openai4s.tools.delegation import DelegateTaskTool

pytestmark = pytest.mark.stubbed_backend

_BRIEF = {
    "context": "The frozen spec is spec.json; sim/common.py holds the generator.",
    "task": "Run `python sim/run.py --rho 0.5 --reps 500` once.",
    "output_format": "sim_positive_rho0p5.csv with exactly 1500 rows; print the count.",
    "constraints": ["Do not make figures or reports.", "Do not change the seed."],
}


def _submitted():
    return {
        "stop_reason": "submitted",
        "submitted_output": {
            "output": {"ok": True},
            "completion_bullets": ["Ran the simulation"],
        },
        "final_message": None,
    }


@pytest.fixture
def first_messages(monkeypatch):
    seen: list[str] = []

    def fake_run(self, task):
        seen.append(task)
        return _submitted()

    monkeypatch.setattr(loop_mod.Agent, "run", fake_run)
    return seen


def _run(spec):
    runner = DelegationRunner(get_config())
    try:
        return runner(spec)
    finally:
        runner.close()


def test_a_structured_brief_reaches_the_child_under_fixed_headings(first_messages):
    result = _run(dict(_BRIEF))

    assert result["stop_reason"] == "submitted"
    message = first_messages[0]
    headings = [
        "## Prior context",
        "## Current task",
        "## Output format",
        "## Constraints",
    ]
    positions = [message.index(heading) for heading in headings]
    assert positions == sorted(positions), message
    assert "spec.json" in message.split("## Current task")[0]
    assert (
        "--rho 0.5" in message.split("## Current task")[1].split("## Output format")[0]
    )
    assert "1500 rows" in message
    assert "- Do not make figures or reports." in message
    # Named by its task.
    assert result["title"].startswith("Run `python sim/run.py")


def test_a_fanout_shares_the_brief_and_each_item_keeps_its_task(first_messages):
    spec = {
        "context": _BRIEF["context"],
        "output_format": _BRIEF["output_format"],
        "constraints": _BRIEF["constraints"],
        "request": [
            {"task": "Run rho=0.0.", "title": "Independent"},
            {"task": "Run rho=0.5.", "title": "Positive corr"},
        ],
    }
    results = _run(spec)

    assert [r["title"] for r in results] == ["Independent", "Positive corr"]
    assert len(first_messages) == 2
    for message in first_messages:
        assert "## Prior context" in message and "## Constraints" in message
    tasks = sorted(
        m.split("## Current task\n")[1].split("\n")[0] for m in first_messages
    )
    assert tasks == ["Run rho=0.0.", "Run rho=0.5."]


def test_a_free_text_request_is_unchanged(first_messages):
    _run({"request": "Count the reads in reads.fq.", "context_summary": "QC passed."})
    assert first_messages == [
        "Count the reads in reads.fq.\n\nContext from the parent agent:\nQC passed."
    ]


def test_a_named_specialist_persona_opens_a_task_only_brief(first_messages):
    runner = DelegationRunner(get_config())
    service = DelegationService(delegate=runner, steering={}, store=lambda: _NoAgents())
    try:
        result = service.delegate({"name": "GENERAL", **_BRIEF})
    finally:
        runner.close()
    message = first_messages[0]
    assert message.startswith("You are acting as the specialist **GENERAL**.")
    assert message.index("You are GENERAL") < message.index("## Prior context")
    current = message.split("## Current task\n")[1]
    assert current.startswith("Run `python sim/run.py")
    assert result["role"] == "GENERAL"
    assert not result["title"].startswith("You are")


class _NoAgents:
    def get_agent(self, name, **kwargs):
        del name, kwargs
        return None


def test_the_native_tool_accepts_a_brief_without_request():
    tool = DelegateTaskTool()
    assert tool.validation_error(dict(_BRIEF)) is None
    assert tool.validation_error({"request": "x"}) is None
    assert "request or task" in (tool.validation_error({"context": "only"}) or "")
    properties = tool.input_schema()["properties"]
    for key in ("context", "task", "output_format", "constraints", "title"):
        assert key in properties


def test_the_sdk_sends_the_brief_fields():
    calls = []

    def host_call(method, args):
        calls.append((method, args))
        return {"child_id": "c-1", "task_status": "completed"}

    build_host(host_call).delegate(title="Positive corr", **_BRIEF)
    method, args = calls[0]
    assert method == "delegate"
    sent = args[0]
    flattened = str(sent)
    for value in ("frozen spec", "--rho 0.5", "1500 rows", "Do not change the seed."):
        assert value in flattened, sent


def test_the_request_digest_covers_the_brief():
    base = request_sha256({"task": "t", "constraints": ["a"]})
    assert base != request_sha256({"task": "t", "constraints": ["b"]})
    assert request_sha256({"request": "x"}) == request_sha256({"request": "x"})


def test_both_prompts_tell_the_parent_how_to_brief():
    from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA

    for prompt in (loop_mod.SYSTEM_PROMPT, _GATEWAY_PROMPT_EXTRA):
        for word in ("context", "output_format", "constraints", "title"):
            assert word in prompt.split("host.delegate", 1)[1], word
