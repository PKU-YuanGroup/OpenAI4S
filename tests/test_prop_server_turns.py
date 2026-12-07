"""Property tests for what the daemon reads out of a turn: its Cells and its plan.

Each property states one rule that a class of past fixes broke, checked over
generated input against today's code.

| Bug class | Property | Fixes |
| --- | --- | --- |
| The pipeline script counted as run when no Cell ran it | ``test_a_pipeline_script_counts_as_run_only_when_a_cell_that_did_not_fail_runs_it`` | 7803fc664, 2a2f8e1a8, c1435e602 |
| A Cell too deep to read crashed a daemon-side reader | ``test_a_cell_too_deep_to_read_is_unparsed_to_every_daemon_reader`` | 9ba04de78 |
| A planner block too deep to decode cost the reply its plan | ``test_a_planner_reply_yields_its_first_plan_block_whatever_precedes_it`` | 4bfb21ec0 |
| A plan's status after its turn misreported its steps | ``test_a_plan_after_its_turn_is_finished_paused_or_names_its_unmarked_steps`` | c37f4ca9a, 015bb54c8, 23fab8cf6 |
"""

from __future__ import annotations

import ast
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from openai4s.agent.actions import is_completion_only_cell
from openai4s.config import Config
from openai4s.host.progress import PLAN_STEP_STATUSES
from openai4s.server import notebook_export, pipeline_wrapup
from openai4s.server.cell_run import script_run_target
from openai4s.server.completions import bookkeeping_calls
from openai4s.server.plans import PlanService, extract_plan_json, public_plan
from openai4s.store import get_store

# ---------------------------------------------------------------------------
# The pipeline script ran
# ---------------------------------------------------------------------------

_SCRIPT_NAMES = st.one_of(
    st.sampled_from(["pipeline.py", "pipeline.R", "run_all.py", "analysis-v2.py"]),
    st.from_regex(r"[a-z][a-z0-9_]{0,8}\.(py|R)", fullmatch=True),
)
_VARIABLES = st.sampled_from(["SCRIPT", "path", "target", "p"])

#: Cell texts by what they do, ``{s}`` the script and ``{v}`` a variable:
#: run the script; run whatever ``{v}`` was assigned (in the same Cell or
#: another); name the script without running it.
_PY_RUNS = [
    'import runpy\nrunpy.run_path("{s}", run_name="__main__")',
    'exec(open("{s}").read())',
    'import subprocess\nsubprocess.run(["python", "{s}"], check=True)',
    'host.bash("python {s}")',
]
_PY_VAR_RUNS = [
    '{v} = "{s}"\nimport runpy\nrunpy.run_path({v})',
    "import runpy\nrunpy.run_path({v})",
    'import subprocess\nsubprocess.run(["python", {v}])',
]
_PY_NOT_RUNS = [
    '{v} = "{s}"',
    '{v} = "other_{s}"',
    "# next: python {s}",
    'print("now run python {s}")',
    '"""Usage: python {s}"""\nx = 1',
    'with open("{s}", "w") as fh:\n    fh.write("print(1)")',
    "host.exec_background(\"import runpy; runpy.run_path('{s}')\")",
    'import runpy\nrunpy.run_path("other_{s}")',
]
_R_RUNS = ['source("{s}")']
_R_NOT_RUNS = ['writeLines(lines, "{s}")', 'cat("{s} written\\n")']
_FAILED = ["error", "failed", "interrupted", "cancelled"]


@st.composite
def _turn_cells(draw: st.DrawFn) -> tuple[str, list[dict[str, Any]], bool]:
    script = draw(_SCRIPT_NAMES)
    cells: list[dict[str, Any]] = []
    assigned: set[str] = set()
    pending_var_runs: list[str] = []
    ran = False
    for _ in range(draw(st.integers(1, 4))):
        language = draw(st.sampled_from(["python", "python", "python", "r"]))
        # Most Cells name the script without running it, so that the one Cell
        # that decides the answer is often alone in the turn.
        kind = draw(st.sampled_from(["not", "not", "run", "var"]))
        if language == "r":
            kind = "run" if kind == "run" else "not"
            template = draw(st.sampled_from(_R_RUNS if kind == "run" else _R_NOT_RUNS))
        else:
            forms = {"run": _PY_RUNS, "var": _PY_VAR_RUNS, "not": _PY_NOT_RUNS}
            template = draw(st.sampled_from(forms[kind]))
        variable = draw(_VARIABLES)
        failed = draw(st.booleans())
        cell: dict[str, Any] = {
            "language": language,
            "code": template.format(s=script, v=variable),
            "status": draw(st.sampled_from(_FAILED)) if failed else "ok",
        }
        if failed and draw(st.booleans()):
            cell["status"], cell["error"] = "ok", "Traceback: boom"
        if template.startswith('{v} = "{s}"') and language == "python":
            assigned.add(variable)
        if kind == "var" and not failed:
            pending_var_runs.append(variable)
        elif kind == "run" and not failed:
            ran = True
        cells.append(cell)
    # A variable is the kernel's from one Cell to the next, whichever Cell of
    # the turn assigned it.
    ran = ran or any(variable in assigned for variable in pending_var_runs)
    return script, cells, ran


@given(_turn_cells())
def test_a_pipeline_script_counts_as_run_only_when_a_cell_that_did_not_fail_runs_it(
    turn: tuple[str, list[dict[str, Any]], bool],
) -> None:
    """A turn ran its pipeline script exactly when a Cell that did not fail
    calls something that runs a file with the script among its arguments
    (directly, or through a variable a Cell of the turn assigned it to); a
    comment, a print, a docstring, writing the file, a background-job launch
    or a script with a longer name is not a run.

    Generalises: 7803fc664, 2a2f8e1a8, c1435e602
    """
    script, cells, ran = turn

    assert pipeline_wrapup.script_ran(cells, script) is ran, cells


# ---------------------------------------------------------------------------
# A Cell too deep to read
# ---------------------------------------------------------------------------

#: An attribute chain most supported interpreters refuse to build:
#: ``ast.parse`` raises RecursionError in about 25 ms, from about 3,000 links
#: on 3.11 and 10,000 on 3.12 and 3.13. On 3.14 it differs by platform: 3.14.7
#: on macOS refuses from about 95,000 links, and 3.14.4 on CI's Linux runner
#: reads all 200,000.
_DEEP = "a" + ".b" * 200_000
_DEEP_PLACES = [
    "x = {deep}",
    "print({deep})",
    "host.submit_output(summary={deep})",
    'host.plan_update("s1", "completed", result={deep})',
    "def f():\n    return {deep}",
    'import runpy\nrunpy.run_path("pipeline.py", init_globals={{"k": {deep}}})',
]
_AROUND = [
    "",
    "import runpy",
    "# reading the data",
    'import runpy\nrunpy.run_path("pipeline.py")',
    'host.plan_update("s1", "in_progress")',
]


@pytest.mark.skipif(
    sys.version_info < (3, 11), reason="ast.parse has no depth limit before 3.11"
)
@settings(max_examples=15)
@given(
    st.sampled_from(_DEEP_PLACES),
    st.sampled_from(_AROUND),
    st.sampled_from(_AROUND),
)
def test_a_cell_too_deep_to_read_is_unparsed_to_every_daemon_reader(
    place: str, before: str, after: str
) -> None:
    """Every reader the daemon runs on a Cell before the kernel sees it
    answers for a Cell too deep to parse what it answers for one that does
    not parse at all, wherever the deep expression sits and whatever the
    Cell's other lines would have meant; none raises.

    ``max_examples`` is 15 (the profile's 100 would take about 20 s): each
    example parses a 200,000-link source seven times, and the inputs are a
    product of three small lists that 15 derandomized draws already spread
    over.

    Skipped where this interpreter reads the Cell, which is then not too deep
    for it; the test parses the Cell once itself to learn which.

    Generalises: 9ba04de78
    """
    code = "\n".join(part for part in (before, place.format(deep=_DEEP), after) if part)
    try:
        ast.parse(code)
    except RecursionError:
        pass
    else:
        pytest.skip("this interpreter reads a 200,000-link attribute chain")

    assert is_completion_only_cell(code) is False
    assert script_run_target(code, "python") is None
    assert bookkeeping_calls(code) == ()
    assert notebook_export._is_diagnostic_cell(code) is False
    assert (
        pipeline_wrapup.script_ran(
            [{"language": "python", "code": code}], "pipeline.py"
        )
        is False
    )


# ---------------------------------------------------------------------------
# A planner reply's plan
# ---------------------------------------------------------------------------

#: Past what ``json.loads`` follows on every interpreter CI runs (3.14 stops
#: under 200,000 levels); 600 decodes everywhere.
_DEPTHS = st.sampled_from([600, 1_500_000])
_LANGS = st.sampled_from(["json", "JSON", "", "text"])


@st.composite
def _block(draw: st.DrawFn) -> str:
    kind = draw(
        st.sampled_from(
            [
                "deep_array",
                "deep_object",
                "malformed",
                "list",
                "note",
                "title_only",
                "plan",
            ]
        )
    )
    depth = draw(_DEPTHS)
    if kind == "deep_array":
        return "[" * depth + "]" * depth
    if kind == "deep_object":
        return '{"steps": ' + "[" * depth + "]" * depth + "}"
    if kind == "malformed":
        return draw(
            st.sampled_from(["[1, 2,", "{'steps': []}", "not json", '{"steps": [1,'])
        )
    if kind == "list":
        return '[{"title": "a"}]'
    if kind == "note":
        return json.dumps({"note": draw(st.text("abc ", max_size=5))})
    title = draw(st.text("abcdef ", min_size=1, max_size=8))
    if kind == "title_only":
        return json.dumps({"title": title})
    return json.dumps({"title": title, "steps": [{"title": "Load"}, {"title": "Fit"}]})


def _decoded(text: str) -> Any:
    try:
        return json.loads(text.strip())
    except (ValueError, RecursionError):
        return None


@given(st.lists(st.tuples(_LANGS, _block()), max_size=4), st.booleans())
def test_a_planner_reply_yields_its_first_plan_block_whatever_precedes_it(
    blocks: list[tuple[str, str]], prose: bool
) -> None:
    """A planner reply's plan is its first ``json`` block holding an object
    with ``steps`` or a ``title``, else its first fenced block of any kind
    holding an object with ``steps``; a block that does not decode -- however
    deep it nests -- is passed over, never raised.

    Generalises: 4bfb21ec0
    """
    reply = "Plan:\n1. Load the counts\n2. Fit the model\n\n" if prose else ""
    for lang, body in blocks:
        reply += f"```{lang}\n{body}\n```\n"

    expected = None
    for lang, body in blocks:
        value = _decoded(body)
        if (
            lang.lower() == "json"
            and isinstance(value, dict)
            and ("steps" in value or "title" in value)
        ):
            expected = value
            break
    else:
        for _lang, body in blocks:
            value = _decoded(body)
            if isinstance(value, dict) and "steps" in value:
                expected = value
                break

    assert extract_plan_json(reply) == expected


# ---------------------------------------------------------------------------
# A plan after its turn
# ---------------------------------------------------------------------------

_SETTLED = {"completed", "failed", "skipped"}
_store_root: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _scratch_store():
    """A store of the test's own, under a scratch data directory."""

    with tempfile.TemporaryDirectory(
        prefix="prop-turns-", ignore_cleanup_errors=True
    ) as root:
        _store_root["store"] = get_store(Config(data_dir=Path(root)).db_path)
        yield
        _store_root.clear()


@given(
    st.lists(
        st.one_of(st.none(), st.sampled_from(sorted(PLAN_STEP_STATUSES))),
        min_size=1,
        max_size=6,
    ),
    st.sampled_from(["completed", "failed", "cancelled"]),
)
def test_a_plan_after_its_turn_is_finished_paused_or_names_its_unmarked_steps(
    marks: list[str | None], turn_status: str
) -> None:
    """After its execution turn a plan is `failed` if the turn failed,
    `paused` if the turn was cancelled or left a step in progress, and
    `completed` otherwise, naming every step without a settled outcome
    (completed, failed, skipped); a paused plan's resume runs exactly the
    unsettled steps and tells the agent not to redo the settled ones.

    Generalises: c37f4ca9a, 015bb54c8, 23fab8cf6
    """
    store = _store_root["store"]
    frame_id = store.new_frame(kind="turn", project_id="science")
    steps = [
        {
            "id": f"s{index + 1}",
            "title": f"Step {index + 1}",
            "detail": "",
            "deliverables": [],
        }
        for index in range(len(marks))
    ]
    plan = store.create_plan(
        frame_id=frame_id,
        project_id="science",
        title="Fit the model",
        rationale="",
        confidence="high",
        steps=steps,
    )
    seeds: list[str] = []

    def run_message(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seeds.append(args[2])
        if len(seeds) == 1:  # the execution turn marks its steps as it goes
            for step, mark in zip(steps, marks):
                if mark is not None:
                    store.set_plan_step_status(plan["plan_id"], step["id"], mark)
        return {"status": turn_status if len(seeds) == 1 else "cancelled"}

    service = PlanService(
        store=store,
        emitter_for=lambda _frame: (lambda _e: None),
        run_message=run_message,
    )
    service.run_execution(frame_id, "science", "test-model")

    stored = store.get_plan(plan["plan_id"])
    unsettled = [step["id"] for step, mark in zip(steps, marks) if mark not in _SETTLED]
    if turn_status == "failed":
        expected = "failed"
    elif turn_status == "cancelled" or "in_progress" in marks:
        expected = "paused"
    else:
        expected = "completed"
    assert stored["status"] == expected
    assert public_plan(stored)["unmarked_steps"] == (
        unsettled if expected == "completed" else []
    )
    assert [step["id"] for step in service.unfinished_steps(stored)] == unsettled

    if expected == "paused" and unsettled:
        service.resume_execution(frame_id, "science", "test-model")
        seed = seeds[-1]
        head, _, rest = seed.partition("Steps still to complete:")
        assert rest, seed
        listed = re.findall(r"^- \[(s\d+)\]", rest, re.MULTILINE)
        assert listed == unsettled
        settled_ids = re.findall(r"^- \[(s\d+)\]", head, re.MULTILINE)
        assert settled_ids == [s["id"] for s, m in zip(steps, marks) if m in _SETTLED]
