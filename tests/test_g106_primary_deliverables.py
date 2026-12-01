"""G-106: the answer leads with its primary deliverables and folds the rest.

A task's answer listed twelve files flat, ten of them CSVs, so the report
and the figures were hard to find. The answer now lists the primary
deliverables -- what the model marked `primary` in `deliverables`, else the
reports and figures -- under "Artifacts:", and the rest after "Other files
(n):", which the workbench folds. Five or fewer files are never folded.
"""

from __future__ import annotations

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.config import Config
from openai4s.server import artifact_notes
from openai4s.server.completions import completion_message
from openai4s.store import get_store


def _rows(names):
    return [
        {"artifact_id": f"a-{i}", "filename": name, "version_id": f"v-{i}"}
        for i, name in enumerate(names)
    ]


_TWELVE = ["report.md", "dose_response.png"] + [f"plate_{i}.csv" for i in range(10)]


def _sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for block in text.split("\n\n"):
        head, _, body = block.partition("\n")
        out[head] = body
    return out


def test_reports_and_figures_lead_and_the_tables_fold():
    text = completion_message({"output": {"summary": "Done."}}, _rows(_TWELVE))
    sections = _sections(text)
    assert "report.md" in sections["Artifacts:"]
    assert "dose_response.png" in sections["Artifacts:"]
    assert "plate_0.csv" not in sections["Artifacts:"]
    assert sections["Other files (10):"].count("\n- ") == 9
    assert "plate_9.csv" in sections["Other files (10):"]


def test_the_model_marks_what_is_primary(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    completion = {
        "output": {
            "summary": "Three of eight compounds are reliable.",
            "deliverables": [
                {
                    "path": "plate_0.csv",
                    "primary": True,
                    "description": "IC50 per compound",
                },
                {"path": "report.md", "primary": True},
            ],
        },
        "completion_bullets": ["Fitted the curves"],
    }
    rows = artifact_notes.annotate_completion_rows(store, completion, _rows(_TWELVE))
    text = completion_message(completion, rows)
    sections = _sections(text)
    lead = sections["Artifacts:"]
    assert "plate_0.csv" in lead and "report.md" in lead
    assert "dose_response.png" not in lead
    assert "dose_response.png" in sections["Other files (10):"]


def test_a_few_files_are_never_folded():
    text = completion_message(
        {"output": {"summary": "Done."}},
        _rows(["report.md", "a.csv", "b.csv", "c.csv", "d.csv"]),
    )
    assert "Other files" not in text
    assert "a.csv" in text and "d.csv" in text


def test_only_tables_are_not_folded():
    text = completion_message(
        {"output": {"summary": "Done."}}, _rows([f"t{i}.csv" for i in range(6)])
    )
    assert "Other files" not in text


def test_the_chinese_heading():
    text = completion_message(
        {"output": {"summary": "完成。"}}, _rows(_TWELVE), language="zh"
    )
    assert "其他文件（10 个）：" in text


def test_finalize_accepts_the_primary_mark():
    base = {"summary": "Done", "completion_bullets": ["Fitted the curves"]}
    assert (
        validate_finalize_arguments(
            {**base, "deliverables": [{"path": "a.csv", "primary": True}]}
        )
        is None
    )
    assert validate_finalize_arguments(
        {**base, "deliverables": [{"path": "a.csv", "primary": "yes"}]}
    )
