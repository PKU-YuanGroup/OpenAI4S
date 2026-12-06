"""H-22: an analysis that delivered files ends with one pipeline script that ran.

Three analysis tasks delivered figures, tables and reports but no script that
reruns them; a Word/PowerPoint export left no generator. Reproducing the work
meant reading the Notebook, or asking Provenance to generate a script on
demand (another model call, `artifact_reproduction.py`). The other harness
writes the whole pipeline to one file, runs it, and delivers the file.

This is the wrap-up step the turn is held to, once. When a Web analysis turn
completes -- through ``finalize_response`` or ``host.submit_output`` -- after
it ran analysis cells and produced deliverables, the completion must name a
``pipeline_script`` that is in the working directory and that a cell of this
turn ran as a whole. If not, the completion is refused one time with a note
saying what to do; the next completion is accepted whatever it says, so this
can never become a loop.

Not held to it: explicitly code-shaped turns (``reusable_pipeline`` /
``codebase_change`` have their own source/test contract), a review follow-up
(it corrects files, it does not start over), a plan turn, a turn that ran no
analysis cell or produced no deliverable, and a completion that declares the
task ``partial``/``blocked``/``failed``.

R2-12: where the turn ran a background job, the reminder asks for the whole
run as a background job too. Told to run the script "from a cell", a model
that had put a 25-second job in the background reran it in a Cell that
blocked until it ended, which is what the background job was there to avoid.
"""

from __future__ import annotations

import ast
import posixpath
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, MutableMapping

from openai4s.agent.actions import CodeCell, is_completion_only_cell
from openai4s.artifact_paths import artifact_role

#: The completion field (``finalize_response`` argument, ``output`` key).
PIPELINE_KEY = "pipeline_script"
#: ``RunState.metadata`` flag: the one reminder of this run was given.
NUDGED_KEY = "pipeline_wrapup_nudged"

_FAILED = frozenset({"error", "failed", "interrupted", "cancelled"})
_NOT_DONE = frozenset({"partial", "blocked", "failed"})
#: What runs a script file: Python's runpy/exec/subprocess, a shell command,
#: R's source/system.
_RUNS = re.compile(
    r"\b(?:run_path|run_module|runpy|exec|execfile|source|sys\.source|system2?"
    r"|subprocess|check_call|check_output|Popen|bash|python3?|Rscript)\b|%run\b"
)
#: Python callables that run a file named in their arguments (``runpy``,
#: ``exec``, ``os``/``subprocess``, the kernel's ``host.bash``). Not
#: ``exec_background`` (R3-CMP-2): the Cell that starts a job finishes ``ok``
#: whatever the job then does, so a failed or unfinished run was accepted; the
#: job's own record, written when it ends, is what shows the script ran.
_PY_RUNNERS = frozenset(
    {
        "run_path",
        "run_module",
        "exec",
        "execfile",
        "system",
        "popen",
        "Popen",
        "run",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "bash",
    }
)

_NOTE = (
    "[Completion not accepted yet: wrap-up step, asked once] This analysis "
    "produced deliverables, but {problem}. Write ONE standalone pipeline "
    "script -- `pipeline.py`, or `pipeline.R` for an R analysis -- that "
    "reruns the whole analysis from the input files to the main results, with "
    "its parameters (input paths, thresholds, seeds) as constants at the top. "
    "{run} A Word/PowerPoint/PDF you generated keeps its "
    "generator script the same way. If a standalone script cannot be written "
    "here, finish again and say why in `limitations`; this reminder is not "
    "repeated."
)
_RUN_IN_A_CELL = (
    "In one final python cell, write it, run it once as a whole "
    '(`runpy.run_path("pipeline.py", run_name="__main__")`), check that it '
    "reproduces the main result, then finish again (`host.submit_output`) "
    "naming it in `pipeline_script`. A `pipeline.R` runs from an R cell "
    '(`source("pipeline.R")`) before the python cell that submits.'
)
#: R2-12: said instead where the turn ran a background job.
_RUN_IN_THE_BACKGROUND = (
    "This turn ran a background job, so the script repeats long work: do not "
    "rerun it in a cell, which blocks until it ends. Run it once as a whole "
    "as a background job (`exec_background` with `import runpy; "
    'runpy.run_path("pipeline.py", run_name="__main__")`, then `exec_wait`), '
    "check that it reproduces the main result, then finish again naming it in "
    "`pipeline_script`. When a whole rerun would take too long to be worth "
    "it, write the script, leave `pipeline_script` out and say in "
    "`limitations` that it was not rerun."
)


def declared_script(output: Any) -> str | None:
    """The ``pipeline_script`` a completion names: a path, or ``{"path": …}``."""

    if not isinstance(output, Mapping):
        return None
    value = output.get(PIPELINE_KEY)
    if isinstance(value, Mapping):
        value = value.get("path")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _names_file(text: str, name: str, pattern: re.Pattern[str]) -> bool:
    """``text`` is a path to ``name``, or a command line that runs it."""

    if posixpath.basename(text.strip().replace("\\", "/")) == name:
        return True
    return any(_RUNS.search(text[: match.start()]) for match in pattern.finditer(text))


def _assigned_strings(cells: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """The strings each plain name was assigned in these Python cells.

    A variable stays in the kernel from one cell to the next, so
    ``SCRIPT = "pipeline.py"`` in one cell and ``runpy.run_path(SCRIPT)`` in
    the same or a later one name the same file (R1-RUN-4).
    """

    names: dict[str, list[str]] = {}
    for cell in cells:
        if str(cell.get("language") or "python") != "python":
            continue
        try:
            tree = ast.parse(str(cell.get("code") or ""))
        except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
            continue  # R3-RUN-5: too deep to read is unparsed, not a crash
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
                targets, value = [node.target], node.value
            else:
                continue
            strings = [
                sub.value
                for sub in ast.walk(value)
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
            ]
            for target in targets:
                if strings and isinstance(target, ast.Name):
                    names.setdefault(target.id, []).extend(strings)
    return names


def _python_ran(
    code: str,
    name: str,
    pattern: re.Pattern[str],
    names: Mapping[str, list[str]] | None = None,
) -> bool:
    """A call in this Python cell that runs ``name``: a runner (``run_path``,
    ``exec``, ``subprocess.run``, ``host.bash`` …) whose arguments name it,
    as a string or through a variable the turn's cells assigned it to.

    Read from the syntax tree, so the file name in a comment, in a
    ``print``, or in the script's own source text the cell writes out (its
    docstring's "Usage: python pipeline.py") is not a run (R1-RUN-3).
    """

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        return False  # a Python cell that does not parse ran nothing
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        callee = (
            func.attr
            if isinstance(func, ast.Attribute)
            else func.id if isinstance(func, ast.Name) else ""
        )
        if callee not in _PY_RUNNERS:
            continue
        arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
        for argument in arguments:
            for sub in ast.walk(argument):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    texts = [sub.value]
                elif isinstance(sub, ast.Name) and names:
                    texts = list(names.get(sub.id) or ())
                else:
                    continue
                if any(_names_file(text, name, pattern) for text in texts):
                    return True
    return False


def script_ran(cells: Iterable[Mapping[str, Any]], script: str) -> bool:
    """Whether a cell that did not fail ran ``script`` as a whole.

    A Python cell must call something that runs a file (``runpy.run_path``,
    ``exec(open(...))``, ``subprocess``/``host.bash`` with ``python``) with
    the script among its arguments. An R cell's text must name the script in
    a statement that runs a file (``source``, ``system``), on its own line or
    the line before it for a call split over two lines. Writing the file is
    not running it.
    """

    name = posixpath.basename(script.replace("\\", "/"))
    if not name:
        return False
    pattern = re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])")
    cells = list(cells)
    names = _assigned_strings(cells)
    for cell in cells:
        status = str(cell.get("status") or "").lower()
        if status in _FAILED or cell.get("error"):
            continue
        code = str(cell.get("code") or "")
        if str(cell.get("language") or "python") == "python":
            if _python_ran(code, name, pattern, names):
                return True
            continue
        for match in pattern.finditer(code):
            start = code.rfind("\n", 0, match.start())
            window = code[start + 1 : match.start()]
            if start > 0:
                previous = code[code.rfind("\n", 0, start) + 1 : start]
                # A call split over two lines: the line before is left open.
                if previous.rstrip().endswith(("(", "[", "{", ",", "\\")):
                    window = previous + "\n" + window
            if _RUNS.search(window):
                return True
    return False


def _ran_a_background_job(cells: Iterable[Mapping[str, Any]]) -> bool:
    """A finished ``exec_background`` job is among these records (R2-12)."""

    from openai4s.server.reviews import background_job_of

    return any(background_job_of(cell) is not None for cell in cells)


def _output_of(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The completion's fields: a submit record's ``output``, or finalize args."""

    inner = payload.get("output")
    if isinstance(inner, Mapping) and "completion_bullets" in payload:
        return inner
    return payload


class PipelineWrapup:
    """One turn's wrap-up check, with the turn's baseline taken at its start."""

    def __init__(
        self,
        *,
        store: Any,
        root_frame_id: str,
        workspace: str | Path | None,
        applies: bool,
    ) -> None:
        self.store = store
        self.root_frame_id = root_frame_id
        self.workspace = workspace
        self.applies = applies
        self.cells_before = 0
        self.versions_before: dict[str, Any] = {}
        if not applies:
            return
        self.cells_before = int(store.cell_count(root_frame_id) or 0)
        self.versions_before = {
            str(row.get("artifact_id") or row.get("id")): row.get("latest_version_id")
            for row in store.list_artifacts({"root_frame_id": root_frame_id})
            if row.get("artifact_id") or row.get("id")
        }

    def _delivered(self) -> bool:
        rows = [
            row
            for row in self.store.list_artifacts({"root_frame_id": self.root_frame_id})
            if (row.get("artifact_id") or row.get("id"))
            and self.versions_before.get(str(row.get("artifact_id") or row.get("id")))
            != row.get("latest_version_id")
            and not row.get("is_user_upload")
            and int(row.get("priority") or 0) >= 0
        ]
        if not rows:
            return False
        marks = self.store.artifact_role_marks(
            str(row.get("artifact_id") or row.get("id")) for row in rows
        )
        return any(
            artifact_role(
                str(row.get("filename") or ""),
                marks.get(str(row.get("artifact_id") or row.get("id"))),
            )
            == "deliverable"
            for row in rows
        )

    def _present(self, script: str) -> bool:
        if not self.workspace:
            return False
        try:
            root = Path(self.workspace).resolve()
            target = (root / script).resolve()
            return target.is_relative_to(root) and target.is_file()
        except (OSError, ValueError):
            return False

    def _turn_cells(self) -> list[Mapping[str, Any]]:
        return list(self.store.list_cells(self.root_frame_id))[self.cells_before :]

    @staticmethod
    def _analysed(cells: Iterable[Mapping[str, Any]]) -> bool:
        return any(
            str(cell.get("language") or "python") in {"python", "r"}
            and str(cell.get("status") or "").lower() not in _FAILED
            and not is_completion_only_cell(
                CodeCell(
                    str(cell.get("language") or "python"), str(cell.get("code") or "")
                )
            )
            for cell in cells
        )

    def analysis_delivered(self) -> bool:
        """This turn ran an analysis cell and produced a deliverable.

        The turn this wrap-up holds; H-46's project-facts step holds the same.
        """

        return self.applies and self._analysed(self._turn_cells()) and self._delivered()

    def check(
        self, payload: Mapping[str, Any], metadata: MutableMapping[str, Any]
    ) -> str | None:
        """The one reminder for this run, or ``None`` to accept the completion."""

        if not self.applies or metadata.get(NUDGED_KEY):
            return None
        if not isinstance(payload, Mapping):
            return None
        status = payload.get("task_status")
        output = _output_of(payload)
        if status in _NOT_DONE or output.get("task_status") in _NOT_DONE:
            return None
        cells = self._turn_cells()
        if not self._analysed(cells) or not self._delivered():
            return None
        script = declared_script(output)
        if script is None:
            problem = "the completion names no `pipeline_script`"
        elif not self._present(script):
            problem = f"`{script}` is not in the working directory"
        elif not script_ran(cells, script):
            problem = f"no cell of this turn ran `{script}` as a whole"
        else:
            return None
        metadata[NUDGED_KEY] = True
        run = _RUN_IN_THE_BACKGROUND if _ran_a_background_job(cells) else _RUN_IN_A_CELL
        return _NOTE.format(problem=problem, run=run)


def with_wrapup(
    first: Callable[[Mapping[str, Any]], str | None] | None,
    wrapup: Callable[[Mapping[str, Any], MutableMapping[str, Any]], str | None] | None,
    metadata: MutableMapping[str, Any],
) -> Callable[[Mapping[str, Any]], str | None] | None:
    """``first`` (the code-mode evidence check), then the wrap-up check."""

    if wrapup is None:
        return first

    def check(arguments: Mapping[str, Any]) -> str | None:
        error = first(arguments) if first is not None else None
        return error if error is not None else wrapup(arguments, metadata)

    return check


__all__ = [
    "NUDGED_KEY",
    "PIPELINE_KEY",
    "PipelineWrapup",
    "declared_script",
    "script_ran",
    "with_wrapup",
]
