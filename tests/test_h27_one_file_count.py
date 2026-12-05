"""H-27: a Cell wrote 33 files and no number on screen was 33.

The answer said "Other files (18)" and "Working files (4)" beside groups with
no count, and the session's file area said 29. The answer now ends with its
total split into the rows it shows, which add up to it.
"""

from __future__ import annotations

from openai4s.server.completions import completion_message


def _rows(names):
    return [
        {"artifact_id": f"a{i}", "filename": name, "version_id": f"v{i}"}
        for i, name in enumerate(names)
    ]


def _total_line(text: str) -> str:
    return text.strip().splitlines()[-1]


def test_the_answer_total_is_the_sum_of_its_rows():
    names = (
        ["report.md", "main_figure.png"]
        + [f"table_{i}.csv" for i in range(18)]
        + ["run.py", "helper.sh", "run.log", "notes.log"]
    )
    text = completion_message({"output": {"summary": "Done."}}, _rows(names))
    assert "Other files (18)" in text
    assert _total_line(text) == (
        f"{len(names)} files in all: 2 listed above, 18 other, 4 working."
    )
    zh = completion_message(
        {"output": {"summary": "完成。"}}, _rows(names), language="zh"
    )
    assert (
        _total_line(zh)
        == f"共 {len(names)} 个文件：结果 2 个、其他文件 18 个、过程文件 4 个。"
    )


def test_no_total_when_every_file_is_listed():
    text = completion_message(
        {"output": {"summary": "Done."}}, _rows(["report.md", "figure.png"])
    )
    assert "in all" not in text
