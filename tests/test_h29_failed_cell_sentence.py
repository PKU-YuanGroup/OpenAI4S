"""H-29: a failed cell's fixed sentence states the fact and promises nothing.

The server's row after a failed cell read "This cell failed: `…`. The agent
will correct it from this error and try again." even where the error was the
point of the cell (a deliberate division by zero, R's `stop()`), and the agent
did not retry. Whether it tries again is for the narration after the row.
"""

from __future__ import annotations

import pytest

from openai4s.agent.actions import CodeCell
from openai4s.agent.models import ExecutionOutcome
from openai4s.server.completions import outcome_narration

PROMISES = ("try again", "correct it", "retry", "重试", "修正")


def _failed(language: str, code_language: str, error_line: str) -> str:
    observation = (
        "[Observation]\nERROR (cell line 1):\nTraceback (most recent call last):\n"
        f'  File "<kernel:3>", line 1, in <module>\n{error_line}'
    )
    return outcome_narration(
        CodeCell(code_language, "x"),
        ExecutionOutcome(observation=observation),
        language,
    )


@pytest.mark.parametrize(
    ("code_language", "error_line"),
    [
        ("python", "ZeroDivisionError: division by zero"),
        ("r", "Error: intended stop"),
    ],
)
def test_a_failed_cell_row_states_the_error_and_nothing_more(code_language, error_line):
    en = _failed("en", code_language, error_line)
    zh = _failed("zh", code_language, error_line)
    assert en == f"This cell failed: `{error_line}`."
    assert zh == f"这个单元运行出错：`{error_line}`。"
    for text in (en, zh):
        assert not any(word in text for word in PROMISES), text
