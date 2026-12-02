"""G-104: a final answer leads with its conclusion and keeps its own structure.

The answer was a fixed template: one unbroken summary paragraph, then "Key
findings / Metrics / Limitations / Completed work / Artifacts", with metrics
as `key: value` lines. Now the finalize description asks for a first
sentence that states the conclusion and a table for per-item results; a
summary the model organised in Markdown is rendered as written, with the
structured fields only adding what it left out; metrics are a two-column
table (never folded); and the self-contained HTML export renders tables.
"""

from __future__ import annotations

from openai4s.agent.finalize import finalize_response_tool_spec
from openai4s.server.completions import completion_message, has_markdown_structure
from openai4s.server.share_page import _prose


def test_metrics_are_a_two_column_table():
    text = completion_message(
        {"output": {"summary": "Done.", "metrics": {"IC50_uM": 3.2, "a|b": 1}}},
        language="en",
    )
    assert "Metrics:\n\n| Metric | Value |\n| --- | --- |" in text
    assert "| IC50 (µM) | 3.2 |" in text
    # A pipe in a key cannot break the table.
    assert "| a/b | 1 |" in text
    zh = completion_message(
        {"output": {"summary": "完成。", "metrics": {"n": 8}}}, language="zh"
    )
    assert "指标：\n\n| 指标 | 数值 |\n| --- | --- |\n| n | 8 |" in zh


def test_an_organised_answer_is_rendered_as_written():
    summary = (
        "3 of 8 compounds are reliable, 3 usable with caveats, 2 undetermined.\n\n"
        "## Per-compound results\n\n"
        "| Compound | IC50 (uM) | Verdict |\n| --- | --- | --- |\n"
        "| C1 | 0.8 | reliable |\n"
    )
    text = completion_message(
        {
            "output": {
                "summary": summary,
                "findings": [
                    "3 of 8 compounds are reliable",
                    "Plate 2 edge wells were excluded",
                ],
            },
            "completion_bullets": ["Fitted dose-response curves for 8 compounds"],
        },
        language="en",
    )
    # Conclusion first, structure kept.
    assert text.startswith(summary.strip())
    # A finding the answer already states is not repeated; a new one stays.
    assert "Plate 2 edge wells were excluded" in text
    assert text.count("3 of 8 compounds are reliable") == 1
    # The bookkeeping list does not follow an answer the model organised.
    assert "Completed work" not in text


def test_a_single_paragraph_is_not_called_organised():
    assert has_markdown_structure("One paragraph of prose. Two sentences.") is False
    assert has_markdown_structure("Lead.\n\nMore.") is True
    assert has_markdown_structure("Lead.\n- item") is True
    assert has_markdown_structure("| a | b |\n| --- | --- |") is True


def test_the_finalize_description_asks_for_the_conclusion_first():
    spec = finalize_response_tool_spec()
    assert "conclusion" in spec.description and "table" in spec.description
    summary = spec.input_schema["properties"]["summary"]["description"]
    assert "first sentence states the conclusion" in summary
    assert "table for per-item results" in summary


def test_the_html_export_renders_tables():
    html = _prose("Metrics:\n\n| Metric | Value |\n| --- | --- |\n| n | 8 |\n\nAfter.")
    assert (
        "<table><tr><th>Metric</th><th>Value</th></tr><tr><td>n</td><td>8</td></tr></table>"
        in html
    )
    assert "<p>After.</p>" in html
    assert "| --- |" not in html
