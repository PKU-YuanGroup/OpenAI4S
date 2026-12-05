"""The real-model evaluation, as the opt-in pytest entry point run before a release.

    uv run pytest harness/live_eval -m live_llm -s

Never part of the default suite or CI: `pyproject.toml` collects only
``tests/`` and deselects ``live_llm``, so this runs only when both the path
and the marker are given. It spends about 3 to 4 million input tokens on a
real model. The model and its key are the ones ``openai4s serve`` reads, from
the OPENAI4S_* variables or the repository's git-ignored ``.env``:
``tests/conftest.py``, which replaces them with fakes, does not apply here.

The test prints where it left the run's records, ``results.json`` and the
daemon's log; read them with ``python -m harness.live_eval.summary``. The
scores are for a person to read: this test fails only when the evaluation
itself did not run, never on a score.
"""

from __future__ import annotations

import json

import pytest

from harness.live_eval import bench
from harness.live_eval.tasks import TASKS

pytestmark = pytest.mark.live_llm


def test_the_real_model_evaluation(tmp_path):
    out = tmp_path / "live-eval"
    document = bench.evaluate(out)
    print(f"\nlive evaluation written to {out}")
    print(json.dumps(document["summary"], indent=1))

    recorded = {row["id"]: row for row in document["results"]}
    assert set(recorded) == {task["id"] for task in TASKS}
    broken = [
        row["id"]
        for row in document["results"]
        if any(
            check["name"] == "the check itself ran" for check in row.get("checks", [])
        )
    ]
    assert not broken, f"a check crashed on the recorded run: {broken}"
    assert (out / "results.json").is_file()
