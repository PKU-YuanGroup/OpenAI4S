"""H-18: the table the user asked for is in the answer body.

A literature task ran 28 minutes and its answer was the fixed layout --
summary, key findings, a metric/value table, limitations, artifacts -- while
the 11-row table the user had asked for existed only in report.md and a CSV;
the answer's "#3 #4 #8 #9" pointed at rows nobody could see. A completion now
carries a ``main_table`` (inline rows, or the path of the CSV the run wrote,
whose first rows are projected) and the answer shows it right under the
summary, above every fixed section.
"""

from __future__ import annotations

import os

import pytest

from openai4s.agent.actions import FinalizeAction, NativeToolCall
from openai4s.agent.finalize import (
    execute_finalize_action,
    finalize_response_tool_spec,
    validate_finalize_arguments,
)
from openai4s.server.completions import completion_message, workspace_table_reader
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA

_COLUMNS = ["#", "Paper", "Year", "Effect"]
_ROWS = [[str(n), f"Paper {n}", str(2018 + n), f"{n / 10:.1f}"] for n in range(1, 12)]


def _completion(table, **extra):
    return {
        "output": {
            "summary": "8 of 11 studies report a positive effect (#3 #4 #8 #9 strongest).",
            "findings": ["Effect sizes cluster around 0.5"],
            "limitations": ["Two studies are preprints"],
            "main_table": table,
            **extra,
        },
        "completion_bullets": ["Compiled the literature table"],
    }


def test_inline_rows_are_the_answer_body_above_the_sections():
    text = completion_message(
        _completion({"title": "Included studies", "columns": _COLUMNS, "rows": _ROWS}),
        language="en",
    )
    assert text.startswith("8 of 11 studies")
    table_at = text.index("| # | Paper | Year | Effect |")
    assert "**Included studies**" in text
    assert "| 9 | Paper 9 | 2027 | 0.9 |" in text
    # Every row the answer can cite is visible, before the supplement.
    assert all(f"| {n} | Paper {n} |" in text for n in range(1, 12))
    assert table_at < text.index("Key findings:") < text.index("Limitations:")


def test_a_path_projects_the_first_rows_of_the_file(tmp_path):
    rows = ["id,gene,fold change"] + [f"{n},G{n},{n}.5" for n in range(1, 31)]
    (tmp_path / "results.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    text = completion_message(
        _completion({"path": "results.csv", "max_rows": 5}),
        language="zh",
        read_table=workspace_table_reader(tmp_path),
    )
    assert "| id | gene | fold change |" in text
    assert "| 5 | G5 | 5.5 |" in text and "| 6 | G6 |" not in text
    assert "（共 30 行，这里显示前 5 行，完整表格见 `results.csv`。）" in text
    assert text.index("| id |") < text.index("关键发现：")


def test_an_unreadable_path_names_the_file_and_stays_inside_the_workspace(tmp_path):
    outside = tmp_path.parent / "outside.csv"
    outside.write_text("a,b\n1,2\n", encoding="utf-8")
    read = workspace_table_reader(tmp_path)
    assert read("../outside.csv") is None
    assert read(str(outside)) is None
    (tmp_path / "notes.txt").write_text("a,b\n1,2\n", encoding="utf-8")
    assert read("notes.txt") is None
    text = completion_message(
        _completion({"path": "missing.csv"}), language="en", read_table=read
    )
    assert "The table is in `missing.csv`." in text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_named_like_a_table_does_not_hang(tmp_path):
    os.mkfifo(tmp_path / "stream.csv")
    assert workspace_table_reader(tmp_path)("stream.csv") is None


def test_an_answer_that_already_streamed_still_gets_its_table():
    text = completion_message(
        {
            "output": {
                "summary": "Recap.",
                "main_table": {"columns": ["a", "b"], "rows": [["1", "x|y"]]},
            },
            "completion_bullets": ["Compiled the table"],
        },
        previous_text="Here is the answer.",
        answered_in_reply=True,
        language="en",
    )
    assert "| a | b |\n| --- | --- |\n| 1 | x/y |" in text


def test_finalize_accepts_a_main_table_and_refuses_one_with_nothing_to_show():
    base = {"summary": "Done.", "completion_bullets": ["Compiled the table"]}
    assert (
        validate_finalize_arguments(
            {**base, "main_table": {"columns": ["a"], "rows": [["1"]]}}
        )
        is None
    )
    assert (
        validate_finalize_arguments({**base, "main_table": {"path": "t.csv"}}) is None
    )
    assert "need `columns`" in str(
        validate_finalize_arguments({**base, "main_table": {"rows": [["1"]]}})
    )
    assert "give `columns` + `rows`" in str(
        validate_finalize_arguments({**base, "main_table": {"title": "T"}})
    )
    action = FinalizeAction(
        NativeToolCall(
            id="c1",
            wire_id="c1",
            name="finalize_response",
            ordinal=0,
            raw_arguments="{}",
            arguments={**base, "main_table": {"columns": ["a"], "rows": [["1"]]}},
        )
    )
    outcome = execute_finalize_action(action, evidence={"cells": 1, "tool_calls": 0})
    assert outcome.completion is not None
    assert outcome.completion["output"]["main_table"]["rows"] == [["1"]]


def test_the_model_is_told_to_put_the_table_there():
    spec = finalize_response_tool_spec()
    assert "main_table" in spec.input_schema["properties"]
    assert "When the user asked for a table" in spec.description
    assert "put that table in the output's `main_table`" in _GATEWAY_PROMPT_EXTRA
