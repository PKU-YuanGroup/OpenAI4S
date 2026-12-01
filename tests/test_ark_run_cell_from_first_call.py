"""G-133: Ark models are offered ``run_cell`` from the first call.

Two real Web runs of one data-analysis task on ``doubao-seed-evolving`` showed
the behaviour that earned StepFun the standing offer: replies that said "now
I run the code" and carried a native tool instead. One run paged a CSV through
eight tool calls before its first cell; the other sent seven identical
``write_todos`` calls and was stopped by the no-progress circuit with no cell
run. The on-demand offer never came because the announced-cell streak needs
two consecutive matching replies and the wording varied.
"""

from __future__ import annotations

import pytest

from openai4s.agent.actions import NativeToolBatch, announced_cell_note
from openai4s.agent.runtime import ChatModel
from openai4s.config import LLMConfig
from openai4s.llm.client import request_capabilities


@pytest.mark.parametrize("model", ["", "doubao-seed-evolving", "doubao-seed-2.1-pro"])
def test_an_ark_model_is_offered_run_cell_from_the_first_call(model):
    config = LLMConfig(provider="ark", model=model, api_key="k")

    assert request_capabilities(config).cell_tool is True
    assert ChatModel(config, lambda *a, **k: {}).offers_run_cell is True


def _batch() -> NativeToolBatch:
    """A native batch with no code-running tool in it."""
    return NativeToolBatch(())


@pytest.mark.parametrize(
    "reply",
    [
        "现在用代码加载并检查数据。",
        "我先使用代码读取这份表格。",
    ],
)
def test_saying_it_will_use_code_and_sending_a_tool_draws_the_note(reply):
    assert announced_cell_note(reply, _batch()) != ""


@pytest.mark.parametrize(
    "reply",
    [
        "在代码中没有发现问题。",
        "刚才用代码检查过了，结果一致。",
    ],
)
def test_reading_or_past_code_is_not_an_announcement(reply):
    assert announced_cell_note(reply, _batch()) == ""
