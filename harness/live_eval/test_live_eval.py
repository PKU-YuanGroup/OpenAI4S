"""The real-model evaluation, as the opt-in pytest entry point run before a release.

    uv run pytest harness/live_eval -m live_llm -s

Never part of the default suite or CI: `pyproject.toml` collects only
``tests/`` and deselects ``live_llm``, so this runs only when both the path
and the marker are given. It spends about 3 to 4 million input tokens on a
real model. The model and its key are the ones ``openai4s serve`` reads, from
the OPENAI4S_* variables or the repository's git-ignored ``.env``:
``tests/conftest.py``, which replaces them with fakes, does not apply here.

Each run writes to a new directory named by the time it started, under
``OPENAI4S_LIVE_EVAL_DIR`` when that is set and otherwise under
``live-eval-runs/`` at the repository root, which git ignores. The test prints
where it left the run's records, ``results.json`` and the daemon's log; read
them with ``python -m harness.live_eval.summary``. The scores are for a person
to read: this test fails when the evaluation itself did not run, when the run
recorded no model tokens or when no task got an answer from the model, never
on a score.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from harness.live_eval import bench
from harness.live_eval.tasks import TASKS

pytestmark = pytest.mark.live_llm

#: Where the runs are kept unless OPENAI4S_LIVE_EVAL_DIR names a directory;
#: not pytest's temporary directory, which pytest deletes after three later
#: sessions.
RUNS = Path(__file__).resolve().parents[2] / "live-eval-runs"


def run_directory(environ: Mapping[str, str] = os.environ) -> Path:
    """A new directory for one run, named by the time it started."""
    base = Path(environ.get("OPENAI4S_LIVE_EVAL_DIR") or RUNS).expanduser()
    return base / time.strftime("%Y%m%d-%H%M%S")


def test_the_real_model_evaluation():
    out = run_directory()
    out.mkdir(parents=True)
    document = bench.evaluate(out)
    print(f"\nlive evaluation written to {out}")
    print(json.dumps(document["summary"], indent=1))

    # A wrong key, an endpoint nobody answers, or a run together with tests/
    # (whose conftest puts in a fake key) records a run with no model in it.
    assert (
        document["summary"]["tokens_in"] > 0
    ), f"the run recorded no model tokens; {bench.NO_MODEL}"
    assert any(
        row.get("model_answers") for row in document["results"]
    ), f"no task got an answer from the model; {bench.NO_MODEL}"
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
