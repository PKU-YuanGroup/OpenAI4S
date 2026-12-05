"""Item 12: a sub-agent is told the output fields its parent asked for.

``host.delegate(output_schema=...)`` names the fields a child's result must
carry, and the path stopped at the parent's last check: the system prompt did
not mention the parameter, the child's brief did not show it, the plain finish
action (``finalize_response``) had nowhere to put the fields, and a result
without them was recorded as the child failing. Now the brief lists the fields
and how to return them, ``finalize_response`` carries them in ``fields``
(checked as its top level is), a result short of them is sent back to the
child once with what is missing, and the next result is accepted or failed. A
child that stops before it sends another (the reminder came on its last turn)
is reported with the result that was sent back.

The child is a real ``Agent`` run by the real ``DelegationRunner``; only the
model is a mock provider, at ``openai4s.llm._post_json`` -- the seam every
provider request crosses -- answering on the OpenAI wire. Real-model behaviour
is not exercised here: no key is available offline.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

import openai4s.agent.loop as loop_mod
import openai4s.llm as llm_facade
from openai4s.agent.delegation import DelegationRunner, _spec_to_task
from openai4s.agent.finalize import (
    execute_finalize_action,
    reconcile_completion_claims,
    validate_finalize_arguments,
)
from openai4s.config import LLMConfig, get_config
from openai4s.host.completion import CompletionService
from openai4s.host.output_fields import (
    delegated_output,
    output_fields_brief,
    output_fields_reminder,
)
from openai4s.sdk.host import _Host
from openai4s.store import get_store
from openai4s.tools.delegation import DelegateTaskTool

pytestmark = pytest.mark.stubbed_backend

SCHEMA = {
    "type": "object",
    "required": ["n_rows", "path"],
    "properties": {
        "n_rows": {"type": "integer", "description": "rows in the table"},
        "path": {"type": "string"},
    },
}


class _Provider:
    """A mock OpenAI-wire provider that answers each request from a script."""

    def __init__(self, replies: list[dict]) -> None:
        self.replies = list(replies)
        self.sent: list[dict] = []

    def __call__(self, url, payload, headers, timeout, **_context):
        self.sent.append(json.loads(json.dumps(payload)))
        if not self.replies:
            raise AssertionError("the child asked the model more often than scripted")
        return self.replies.pop(0)


def _finalize(**arguments) -> dict:
    arguments.setdefault("summary", "The table is ready.")
    arguments.setdefault("completion_bullets", ["Reported the table"])
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{len(json.dumps(arguments))}",
                            "type": "function",
                            "function": {
                                "name": "finalize_response",
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _cell(code: str) -> dict:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": f"```python\n{code}\n```"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _delegate(monkeypatch, tmp_path, replies, spec):
    monkeypatch.setenv("OPENAI4S_LLM_STREAM", "0")
    provider = _Provider(replies)
    monkeypatch.setattr(llm_facade, "_post_json", provider)
    cfg = dataclasses.replace(
        get_config(), llm=LLMConfig(provider="chatgpt", api_key="test-key")
    )
    store = get_store(cfg.db_path)
    parent = store.new_frame(kind="turn", project_id="default")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runner = DelegationRunner(
        cfg, parent_frame_id=parent, store=store, workspace=workspace
    )
    try:
        result = runner(spec)
    finally:
        runner.close()
    return result, provider


def _user_text(payload: dict) -> str:
    return "\n".join(
        str(message.get("content") or "")
        for message in payload["messages"]
        if message.get("role") == "user"
    )


def _tool_results(payload: dict) -> list[str]:
    return [
        str(message.get("content") or "")
        for message in payload["messages"]
        if message.get("role") == "tool"
    ]


# --------------------------------------------------------------------------
# end to end, through the plain finish action
# --------------------------------------------------------------------------


def test_a_child_that_first_omits_a_field_is_told_once_and_then_supplies_it(
    monkeypatch, tmp_path
):
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [
            _finalize(fields={"path": "table.csv"}),
            _finalize(fields={"path": "table.csv", "n_rows": 1500}),
        ],
        {"task": "Write the row count of the table.", "output_schema": SCHEMA},
    )

    assert len(provider.sent) == 2
    first, second = provider.sent
    # The brief lists the fields and how to return them.
    brief = _user_text(first)
    assert "## Required output fields" in brief
    assert "- `n_rows` (integer): rows in the table" in brief
    assert "- `path` (string)" in brief
    assert "`fields` object of `finalize_response`" in brief
    assert "host.submit_output" in brief
    # The finish action the child is offered has somewhere to put them.
    finalize = next(
        tool["function"]
        for tool in first["tools"]
        if tool["function"]["name"] == "finalize_response"
    )
    assert finalize["parameters"]["properties"]["fields"]["type"] == "object"
    # The first result was sent back with what is missing and how to return it.
    reminder = _tool_results(second)[-1]
    assert "[Output fields]" in reminder
    assert "missing `n_rows`" in reminder
    assert "`fields` object of `finalize_response`" in reminder

    # Accepted, and the parent reads the fields where it asked for them.
    assert result["task_status"] == "completed"
    assert "error" not in result
    assert result["output"]["n_rows"] == 1500
    assert result["output"]["path"] == "table.csv"
    assert result["output"]["summary"] == "The table is ready."
    assert "fields" not in result["output"]


def test_a_child_that_never_supplies_the_field_is_told_once_then_failed(
    monkeypatch, tmp_path
):
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [
            _finalize(fields={"path": "table.csv"}),
            _finalize(fields={"path": "table.csv"}),
        ],
        {"task": "Write the row count of the table.", "output_schema": SCHEMA},
    )

    # One reminder, not two: the second result was accepted as it was.
    assert len(provider.sent) == 2
    assert "[Output fields]" in _tool_results(provider.sent[1])[-1]
    assert result["stop_reason"] == "submitted"
    assert result["task_status"] == "failed"
    assert "output_schema violation" in result["error"]
    assert "n_rows" in result["error"]


@pytest.mark.parametrize("door", ["finalize_response", "host.submit_output"])
def test_a_short_result_on_the_last_turn_is_reported_naming_the_missing_field(
    monkeypatch, tmp_path, door
):
    """The one reminder came on the child's last allowed turn, so it had no
    turn left to answer it. The parent reads the result that was sent back:
    failed, naming the missing field, with what the child did return."""
    if door == "finalize_response":
        reply, bullets = _finalize(fields={"path": "table.csv"}), ["Reported the table"]
    else:
        reply = _cell(
            "host.submit_output({'path': 'table.csv'}, ['Reported the path'])"
        )
        bullets = ["Reported the path"]
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [reply],
        {
            "task": "Write the row count of the table.",
            "output_schema": SCHEMA,
            "max_turns": 1,
        },
    )
    assert len(provider.sent) == 1
    assert result["stop_reason"] == "max_turns"
    assert result["task_status"] == "failed"
    assert result["error"] == (
        "output_schema violation: output missing required field 'n_rows'"
    )
    assert result["output"]["path"] == "table.csv"
    assert result["completion_bullets"] == bullets


def test_a_child_that_declares_it_could_not_finish_is_not_pressed(
    monkeypatch, tmp_path
):
    """No reminder for an honest partial or blocked result: a reminder there
    would ask for a value the child said it does not have."""
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [
            _finalize(
                fields={"path": "table.csv"},
                task_status="blocked",
                limitations=["The table could not be read."],
                summary="The table could not be read.",
                completion_bullets=["Reported the blocker"],
            )
        ],
        {"task": "Write the row count of the table.", "output_schema": SCHEMA},
    )
    assert len(provider.sent) == 1
    assert result["task_status"] == "failed"
    assert result["limitations"] == ["The table could not be read."]


def test_a_child_without_a_schema_is_finished_as_before(monkeypatch, tmp_path):
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [_finalize()],
        {"task": "Write the row count of the table."},
    )
    assert len(provider.sent) == 1
    assert "Required output" not in _user_text(provider.sent[0])
    assert result["task_status"] == "completed"
    assert result["output"]["summary"] == "The table is ready."


def test_a_child_that_ran_nothing_cannot_report_measurements_in_fields(
    monkeypatch, tmp_path
):
    """The parent reads ``fields`` at the top of the child's output, where a
    run that executed nothing may not report measured values or produced
    files. In ``fields`` it may not either: the claim is refused, and the
    child that then says it is blocked is failed with nothing invented."""
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [
            _finalize(
                fields={"metrics": {"auc": 0.91}, "artifacts": ["model.pkl"]},
                summary="The model scored 0.91.",
                completion_bullets=["Reported the score"],
            ),
            _finalize(
                task_status="blocked",
                summary="No model was trained.",
                completion_bullets=["Reported the blocker"],
                limitations=["Nothing was run, so there is no score."],
            ),
        ],
        {
            "task": "Train the model and report its score.",
            "output_schema": {"type": "object", "required": ["metrics", "artifacts"]},
        },
    )
    assert len(provider.sent) == 2
    refusal = _tool_results(provider.sent[1])[-1]
    assert "not backed by this run's ledger" in refusal
    assert "'fields.metrics' reports measured values" in refusal
    assert "'fields.artifacts' names produced files" in refusal
    assert result["task_status"] == "failed"
    assert "metrics" not in result["output"]
    assert "artifacts" not in result["output"]


# --------------------------------------------------------------------------
# end to end, through a Python cell
# --------------------------------------------------------------------------


def test_a_cell_submission_short_of_a_field_is_sent_back_once(monkeypatch, tmp_path):
    result, provider = _delegate(
        monkeypatch,
        tmp_path,
        [
            _cell("host.submit_output({'path': 'table.csv'}, ['Reported the path'])"),
            _cell(
                "host.submit_output({'path': 'table.csv', 'n_rows': 1500}, "
                "['Reported the row count'])"
            ),
        ],
        {"task": "Write the row count of the table.", "output_schema": SCHEMA},
    )
    assert len(provider.sent) == 2
    # The refused submission raised in the cell; its observation carries the
    # reminder to the child's next request.
    assert "[Output fields]" in json.dumps(provider.sent[1]["messages"])
    assert result["task_status"] == "completed"
    assert result["output"] == {"path": "table.csv", "n_rows": 1500}


# --------------------------------------------------------------------------
# the pieces
# --------------------------------------------------------------------------


def test_the_brief_names_a_value_of_another_kind_too():
    assert "needs your result to be a list" in (
        output_fields_brief({"type": "array"}) or ""
    )
    assert output_fields_brief({"type": "object"}) is None
    assert output_fields_brief(None) is None
    # A fan-out item and a free-text request get the same section.
    task = _spec_to_task({"request": "Count rows.", "output_schema": SCHEMA})
    assert task.startswith("Count rows.")
    assert "## Required output fields" in task


def test_the_fields_object_is_lifted_only_where_the_parent_asked_for_fields():
    finished = {"summary": "s", "fields": {"n_rows": 3, "path": "p"}}
    assert delegated_output(finished, SCHEMA) == {
        "summary": "s",
        "n_rows": 3,
        "path": "p",
    }
    # No schema, or one that asks for a field called "fields": left as it is.
    assert delegated_output(finished, None) is finished
    literal = {"type": "object", "required": ["fields"]}
    assert delegated_output(finished, literal) is finished


def test_the_reminder_is_sent_once_whichever_door_the_result_came_through():
    service = CompletionService()
    service.set_required_output(SCHEMA)
    first = service.submit(
        {"output": {"path": "p"}, "completion_bullets": ["Reported the path"]}
    )
    assert "missing `n_rows`" in first["error"]
    # The second short result is accepted, through either door.
    assert service.required_output_reminder({"summary": "s"}) is None
    second = service.submit(
        {"output": {"path": "p"}, "completion_bullets": ["Reported the path"]}
    )
    assert second == {"status": "ok"}


def test_the_result_sent_back_is_kept_until_another_is_accepted():
    service = CompletionService()
    service.set_required_output(SCHEMA)
    assert service.sent_back_result() is None
    service.submit(
        {"output": {"path": "p"}, "completion_bullets": ["Reported the path"]}
    )
    assert service.sent_back_result() == {
        "output": {"path": "p"},
        "completion_bullets": ["Reported the path"],
    }
    accepted = service.submit(
        {
            "output": {"path": "p", "n_rows": 3},
            "completion_bullets": ["Reported the row count"],
        }
    )
    assert accepted == {"status": "ok"}
    assert service.sent_back_result() is None


def test_a_submission_refused_for_another_reason_keeps_the_reminder():
    service = CompletionService()
    service.set_required_output(SCHEMA)
    refused = service.submit({"output": {"path": "p"}, "completion_bullets": []})
    assert "[Output fields]" not in refused["error"]
    reminded = service.submit(
        {"output": {"path": "p"}, "completion_bullets": ["Reported the path"]}
    )
    assert "[Output fields]" in reminded["error"]


def test_the_finish_action_accepts_the_fields_object():
    arguments = {
        "summary": "s",
        "completion_bullets": ["Reported the table"],
        "fields": {"n_rows": 3, "nested": {"any": ["shape"]}},
    }
    assert validate_finalize_arguments(arguments) is None
    assert validate_finalize_arguments({**arguments, "fields": [1]}) is not None


def test_the_fields_object_answers_to_the_rules_of_the_top_level():
    ran_nothing = {"cells": 0, "tool_calls": 0}
    base = {"summary": "s", "completion_bullets": ["Reported the table"]}
    claimed = {**base, "fields": {"metrics": {"auc": 0.9}, "artifacts": ["a.csv"]}}
    refusal = reconcile_completion_claims(claimed, ran_nothing)
    assert refusal is not None
    assert "'fields.metrics'" in refusal and "'fields.artifacts'" in refusal
    # Work that ran backs the same claims, and a field that claims nothing
    # needs no backing.
    assert reconcile_completion_claims(claimed, {"cells": 1}) is None
    plain = {**base, "fields": {"n_rows": 3, "path": "p"}}
    assert reconcile_completion_claims(plain, ran_nothing) is None

    # A table there needs rows to show, as a top-level one does; a field of
    # another kind that happens to be called main_table is the parent's own.
    rows_only = {**base, "fields": {"main_table": {"rows": [["a", "1"]]}}}
    assert validate_finalize_arguments(rows_only) == (
        "invalid arguments: $.fields.main_table: `rows` need `columns`"
    )
    path_only = {**base, "fields": {"main_table": {"path": "table.csv"}}}
    assert validate_finalize_arguments(path_only) is None
    named = {**base, "fields": {"main_table": "table.csv"}}
    assert validate_finalize_arguments(named) is None


def test_a_turn_that_is_not_a_child_finishes_as_before():
    from openai4s.agent.actions import FinalizeAction, NativeToolCall

    call = NativeToolCall(
        id="c",
        wire_id="c",
        name="finalize_response",
        ordinal=0,
        raw_arguments="{}",
        arguments={"summary": "s", "completion_bullets": ["Reported the table"]},
    )
    outcome = execute_finalize_action(FinalizeAction(call=call))
    assert outcome.completion is not None
    # A child check that answers nothing keeps the completion.
    kept = execute_finalize_action(
        FinalizeAction(call=call), output_fields=lambda _a: None
    )
    assert kept.completion is not None
    sent_back = execute_finalize_action(
        FinalizeAction(call=call), output_fields=lambda _a: "[Output fields] x"
    )
    assert sent_back.completion is None
    assert "[Output fields] x" in sent_back.history_messages[0]["content"]


def test_the_parent_is_told_about_the_parameter():
    prompt = loop_mod.SYSTEM_PROMPT.split("host.delegate", 1)[1]
    assert "output_schema" in prompt
    assert "sent back to it once" in prompt
    described = DelegateTaskTool().input_schema()["properties"]["output_schema"]
    assert "sent back" in described["description"]
    assert "sent back to the child once" in (_Host.delegate.__doc__ or "")
