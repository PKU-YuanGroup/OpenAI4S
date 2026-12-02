"""H-19: the metrics table is readable, or absent.

Task one's table was 14 rows of raw keys (`IL6 FC / IL6 CI low / IL6 CI high
/ IL6 p welch` ...); the literature task's was "papers included 11, DOIs
verified 11, unverified DOIs 0, years covered from 2019" -- counts of the
work itself, not results. Several quantities of one object are now one row
with a column each (a low/high pair reads as one interval), and a table of
bookkeeping counts is not shown at all.
"""

from __future__ import annotations

from openai4s.agent.finalize import finalize_response_tool_spec
from openai4s.server.completions import completion_message
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def _render(metrics, language="en"):
    return completion_message(
        {
            "output": {"summary": "IL6 and TNF are induced.", "metrics": metrics},
            "completion_bullets": ["Computed the fold changes"],
        },
        language=language,
    )


def test_quantities_of_one_object_share_a_row():
    metrics = {}
    for gene, fc in (("IL6", 4.2), ("TNF", 2.5), ("CXCL8", 1.1)):
        metrics[f"{gene} FC"] = fc
        metrics[f"{gene} CI low"] = round(fc - 0.5, 2)
        metrics[f"{gene} CI high"] = round(fc + 0.5, 2)
        metrics[f"{gene} p welch"] = 0.001
    metrics["n replicates"] = 3
    text = _render(metrics)
    body = text.split("Metrics:\n\n", 1)[1]
    assert "| Item | FC | CI | p welch |" in body
    assert "| IL6 | 4.2 | [3.7, 4.7] | 0.001 |" in body
    assert "| CXCL8 | 1.1 | [0.6, 1.6] | 0.001 |" in body
    # What fits no row stays a plain metric/value row.
    assert "| n replicates | 3 |" in body
    assert "IL6 CI low" not in body


def test_snake_case_keys_and_a_mapping_per_object_pivot_too():
    text = _render(
        {"IL6_FC": 4.2, "IL6_p_adj": 0.01, "TNF_FC": 2.5, "TNF_p_adj": 0.04},
        "zh",
    )
    assert "| 对象 | FC | p adj |" in text
    assert "| TNF | 2.5 | 0.04 |" in text
    nested = _render({"IL6": {"fold change": 4.2, "p": 0.01}})
    assert "| Item | fold change | p |" in nested
    assert "| IL6 | 4.2 | 0.01 |" in nested


def test_one_objects_few_metrics_stay_a_two_column_table():
    text = _render({"welch_t": -4.66, "welch_df": 7.61, "ci95_low": -1.86})
    assert "| welch t | -4.66 |" in text and "| Item |" not in text


def test_a_low_high_pair_reads_as_one_interval():
    text = _render({"mean difference": 1.2, "ci95 low": 0.4, "ci95 high": 2.0})
    assert "| ci95 | [0.4, 2.0] |" in text
    assert "ci95 low" not in text


def test_bookkeeping_counts_are_not_metrics():
    literature = _render(
        {
            "纳入论文数": 11,
            "DOI 核实通过数": 11,
            "未核实 DOI 数": 0,
            "覆盖年份起": 2019,
        },
        "zh",
    )
    assert "指标：" not in literature and "| 指标 |" not in literature
    english = _render({"papers included": 11, "DOIs verified": 11, "pooled OR": 1.8})
    assert "| pooled OR | 1.8 |" in english
    assert "papers included" not in english and "DOIs verified" not in english


def test_the_model_is_told_what_a_metric_is():
    metrics = finalize_response_tool_spec().input_schema["properties"]["metrics"]
    assert "share a row" in metrics["description"]
    assert "not metrics" in metrics["description"]
    assert "Counts of the work itself" in _GATEWAY_PROMPT_EXTRA
