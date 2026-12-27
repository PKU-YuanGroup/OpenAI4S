from __future__ import annotations

import hashlib

import pytest

from openai4s.execution.dependencies import analyze_code
from openai4s.kernel.recovery import BootstrapManifest
from openai4s.server import cell_run
from openai4s.server.recovery_recipe import build_recovery_recipe
from openai4s.server.session_recovery import (
    KERNEL_STOPPED_STEP_TEXT,
    RESTART_STEP_TEXT,
)


def _manifest(language: str = "python") -> dict:
    return BootstrapManifest(
        language=language,
        interpreter="/env/bin/python" if language == "python" else "/env/bin/Rscript",
        runtime_version="3.12" if language == "python" else "R version 4.4.0",
        working_directory="/workspace",
        environment={"environment_name": "science", "is_conda": True},
        sdk_version="sdk-1" if language == "python" else None,
    ).record()


def _cell(code: str, index: int, *, language: str = "python", **updates) -> dict:
    metadata = analyze_code(code, language)
    value = {
        "producing_cell_id": f"cell-{index}",
        "state_revision": index,
        "language": language,
        "status": "ok",
        "code": code,
        "replay_policy": "conditional",
        "files_read": [],
        "files_written": [],
        **metadata.as_record(),
    }
    value.update(updates)
    return value


def test_recipe_compiles_a_dependency_closed_python_namespace():
    recipe = build_recovery_recipe(
        [
            _cell("data = [2, 4, 6]", 1),
            _cell(
                "factor = 3\nscores = [value * factor for value in data]\n"
                "total = sum(scores)",
                2,
            ),
        ],
        generation_refs={"python": {"bootstrap": _manifest()}},
        artifact_hashes={"prediction.csv": "a" * 64},
    )

    assert recipe["namespace_coverage"] == "verified"
    assert recipe["summary"] == {
        "state_cells": 2,
        "safe_replay_cells": 2,
        "manual_cells": 0,
    }
    assert [step["replay_policy"] for step in recipe["steps"]] == ["safe", "safe"]
    assert recipe["steps"][1]["payload"]["dependency_cells"] == ["cell-1"]
    assert recipe["steps"][1]["payload"]["required_symbols"] == [
        "data",
        "sum",
    ]
    assert recipe["required_symbols"]["python"] == [
        "data",
        "factor",
        "scores",
        "total",
    ]
    assert recipe["artifact_hashes"] == {"prediction.csv": "a" * 64}
    assert recipe["environment_requirements"]["python"] == {
        "environment_name": "science",
        "is_conda": True,
        "runtime_version": "3.12",
        "sdk_version": "sdk-1",
    }


def test_recipe_retains_external_and_unresolved_state_as_manual_steps():
    external = _cell(
        "job = host.compute_submit({'command': 'train'})",
        1,
        files_written=["checkpoint.bin"],
    )
    dependent = _cell("result = job", 2)
    random_cell = _cell("import random\nnonce = random.random()", 3)

    recipe = build_recovery_recipe(
        [external, dependent, random_cell],
        generation_refs={"python": {"bootstrap": _manifest()}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "unverified"
    assert recipe["summary"]["manual_cells"] == 3
    assert all(step["replay_policy"] == "never" for step in recipe["steps"])
    first_reasons = recipe["steps"][0]["payload"]["manual_reasons"]
    assert "Cell wrote external/workspace files" in first_reasons
    assert any("unsafe Host" in reason for reason in first_reasons)
    assert recipe["steps"][1]["payload"]["manual_reasons"] == [
        "unresolved input symbols: job"
    ]
    assert any(
        "random state" in reason
        for reason in recipe["steps"][2]["payload"]["manual_reasons"]
    )


@pytest.mark.parametrize(
    "ended",
    [
        *(
            {"error": text, "interrupted": True}
            for texts in (RESTART_STEP_TEXT, KERNEL_STOPPED_STEP_TEXT)
            for text in texts.values()
        ),
        *(
            {"error": f"{message} (internal_error req-1)"}
            for message in (
                cell_run.KERNEL_EXITED_MESSAGE.format(detail="exit code -9"),
                cell_run.CELL_TIMEOUT_MESSAGE,
                cell_run.CELL_TIMEOUT_RESET_UNAVAILABLE_MESSAGE,
                cell_run.CELL_CANCELLED_MESSAGE,
                cell_run.CELL_CANCELLED_RESET_UNAVAILABLE_MESSAGE,
                cell_run.CELL_CANCELLED_BEFORE_START_MESSAGE,
            )
        ),
    ],
    ids=lambda ended: ended["error"][:40],
)
def test_recipe_leaves_out_a_cell_that_left_nothing(ended):
    """Its kernel is gone, and the next Cell ran in a new one. Or it never began."""

    session = {
        "generation_refs": {"python": {"bootstrap": _manifest()}},
        "artifact_hashes": {},
    }
    cells = [_cell("x = 41", 1), _cell("x = fit(x)", 2, status="error", **ended)]
    recipe = build_recovery_recipe(cells, **session)
    assert recipe["namespace_coverage"] == "verified"
    assert [step["payload"]["code"] for step in recipe["steps"]] == ["x = 41"]

    # One that the person stopped may have changed them: that kernel went on.
    # So it did when a Cell raised an error of its own with the same words, and it
    # may do so where nobody could reset it.
    for error in (
        "Interrupted",
        f"Traceback (most recent call last):\nRuntimeError: {ended['error']}",
        cell_run.CELL_TIMEOUT_NO_RESET_MESSAGE,
        cell_run.CELL_CANCELLED_NO_RESET_MESSAGE,
        cell_run.KERNEL_FAILURE_MESSAGE,
    ):
        cells = [cells[0], {**cells[1], **ended, "error": error}]
        recipe = build_recovery_recipe(cells, **session)
        assert recipe["namespace_coverage"] == "unverified", error


@pytest.mark.parametrize(
    ("language", "error"),
    [
        ("python", "SyntaxError: '(' was never closed (<cell 2>, line 1)"),
        ("r", "ParseError: <text>:2:0: unexpected end of input"),
    ],
)
def test_recipe_leaves_out_a_cell_of_which_nothing_ran(language, error):
    code = "x = (1" if language == "python" else "x <- (1"
    recipe = build_recovery_recipe(
        [
            _cell("a = 1" if language == "python" else "a <- 1", 1, language=language),
            _cell(code, 2, language=language, status="error", error=error),
        ],
        generation_refs={language: {"bootstrap": _manifest(language)}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "verified"
    assert len(recipe["steps"]) == 1


@pytest.mark.parametrize(
    ("language", "first", "helper", "later"),
    [
        ("python", "a = 1", "tmp = a\nb = tmp\ndel tmp", "c = b"),
        ("r", "a <- 1", "tmp <- a\nb <- tmp\nrm(tmp)", "c <- b"),
    ],
)
def test_recipe_runs_a_cell_again_that_deletes_its_own_helper(
    language, first, helper, later
):
    """The helper comes from no other Cell, and nobody has to find it afterwards."""

    def recipe(*sources):
        return build_recovery_recipe(
            [_cell(code, i, language=language) for i, code in enumerate(sources, 1)],
            generation_refs={language: {"bootstrap": _manifest(language)}},
            artifact_hashes={},
        )

    whole = recipe(first, helper, later)
    assert whole["namespace_coverage"] == "verified"
    assert whole["required_symbols"] == {language: ["a", "b", "c"]}
    assert whole["steps"][1]["payload"]["required_symbols"] == ["a"]

    # One that sets it anew does have it.
    again = recipe(first, helper + "\n" + first.replace("a", "tmp"), later)
    assert again["namespace_coverage"] == "verified"
    assert again["required_symbols"] == {language: ["a", "b", "c", "tmp"]}


@pytest.mark.parametrize(
    ("language", "first", "second", "third"),
    [
        ("python", "n = 1", "n = 2\nif n > 5:\n    del n", "m = n"),
        ("python", "n = 1", "if False:\n    n = 2\n    del n", "m = n"),
        ("r", "n <- 1", "n <- 2\nif (n > 5) rm(n)", "m <- n"),
        (
            "python",
            "n = 1",
            "try:\n    a = 1\nexcept OSError as n:\n    a = 2",
            "m = 1",
        ),
        ("python", "rows = []", "b = any((n := r) > 3 for r in rows)", "m = 1"),
        ("python", "p = 0", "match p:\n    case [n]:\n        b = n\nc = 1", "m = 1"),
        ("python", "p = [0]", "match p:\n    case [n]:\n        pass", "m = n"),
    ],
)
def test_recipe_does_not_ask_for_a_name_that_may_not_be_there(
    language, first, second, third
):
    """A session without it lost every variable, though the Cells left the same."""

    sources = (first, second, third)
    recipe = build_recovery_recipe(
        [_cell(code, i, language=language) for i, code in enumerate(sources, 1)],
        generation_refs={language: {"bootstrap": _manifest(language)}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "verified"
    assert len(recipe["steps"]) == 3
    assert "m" in recipe["required_symbols"][language]
    assert "n" not in recipe["required_symbols"][language]


def test_recipe_asks_for_a_name_that_was_there_before_a_match():
    cells = [_cell("n = 30", 1), _cell("match 0:\n    case [n]:\n        pass", 2)]
    recipe = build_recovery_recipe(
        cells,
        generation_refs={"python": {"bootstrap": _manifest()}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "verified"
    assert recipe["required_symbols"] == {"python": ["n"]}


@pytest.mark.parametrize(
    ("language", "error"),
    [
        (
            "python",
            'SystemExit trapped (worker kept alive):   File "job.py", line 1\n'
            "    x = (\n        ^\nSyntaxError: '(' was never closed\n",
        ),
        (
            "python",
            "Traceback (most recent call last):\n"
            '  File "/w/lazy.py", line 4, in __repr__\n    ast.parse("a b")\n'
            '  File "<unknown>", line 1\n    a b\n      ^\nSyntaxError: invalid syntax\n',
        ),
        ("r", "Error: job.py failed\n  x = (\nSyntaxError: '(' was never closed"),
    ],
)
def test_recipe_keeps_a_cell_that_ends_with_the_syntax_error_of_another(
    language, error
):
    """It ran, and changed a variable. The value from before it came back."""

    assign = "x = {}" if language == "python" else "x <- {}"
    recipe = build_recovery_recipe(
        [
            _cell(assign.format(1), 1, language=language),
            _cell(assign.format(2), 2, language=language, status="error", error=error),
        ],
        generation_refs={language: {"bootstrap": _manifest(language)}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "unverified"


@pytest.mark.parametrize("text", sorted(RESTART_STEP_TEXT.values()))
def test_recipe_keeps_a_cell_that_says_so_itself(text):
    session = {
        "generation_refs": {"python": {"bootstrap": _manifest()}},
        "artifact_hashes": {},
    }
    cells = [_cell("x = 41", 1), _cell("x = 1", 2, status="error", error=text)]
    recipe = build_recovery_recipe(cells, **session)
    assert recipe["namespace_coverage"] == "unverified"


def test_recipe_requires_exact_recorded_source_hash_and_r_bootstrap():
    r_cell = _cell("values <- c(1, 2, 3)\naverage <- mean(values)", 1, language="r")
    r_cell["code_hash"] = hashlib.sha256(b"different").hexdigest()

    recipe = build_recovery_recipe(
        [r_cell],
        generation_refs={"r": {"bootstrap": _manifest("r")}},
        artifact_hashes={},
    )

    assert recipe["namespace_coverage"] == "unverified"
    assert recipe["steps"][0]["replay_policy"] == "never"
    assert (
        "recorded source hash does not match Cell source"
        in recipe["steps"][0]["payload"]["manual_reasons"]
    )
