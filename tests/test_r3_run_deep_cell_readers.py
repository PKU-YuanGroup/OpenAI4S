"""R3-RUN-5: a Cell too deep to read does not parse; it does not fail the turn.

``ast.parse`` answers an expression nested deeper than the interpreter will
build with ``RecursionError``, not ``SyntaxError`` (Python 3.11 and later; a
sum of twenty thousand terms is enough on 3.12 and 3.13). The daemon reads
every Cell the model writes -- is it only a completion call, does it run a
script, is it bookkeeping -- before the kernel sees it, and seven of those
readers caught ``SyntaxError`` and ``ValueError`` alone.

Reproduced against a scripted provider on the Web path: the model wrote one
Cell holding a sum of 60,000 terms and the turn ended "This turn failed.
internal error". The Cell never reached the kernel, the model was never shown
an error it could act on, and the Cell after it never ran. (The CLI path does
not run these readers and was right already; its case below pins what the
Web path now does too: the kernel refuses the Cell and the run goes on.)

Now each reader treats such a Cell as it treats one with a syntax error, and
the last case keeps the next reader honest: every ``ast.parse`` in the
product sits in a ``try`` that expects ``RecursionError``, or is listed here
with the reason its input cannot be too deep.

R5-ROB-5: the builtin ``compile`` reads a source the same way and raises the
same ``RecursionError``, and the check above did not look at it. It now holds
every ``compile`` call to the same rule, or to a short list of functions
whose callers expect ``RecursionError`` instead. Its first run flagged the
kernel worker's ``_compile_cell`` (listed: its one caller catches
``BaseException`` and reports the Cell's error) and ``SidecarManifest`` in
``kernel/recovery.py``, which parses a recorded sidecar for the recovery
readers; those catch TypeError and ValueError only, so a recorded sidecar too
deep to read raised out of them. It now is a sidecar that does not compile.

The cases that feed a reader are not run on Python 3.10: its ``ast.parse``
has no depth limit to report. It accepts these sources, and one deep enough
takes the interpreter down rather than raising anything a reader could catch.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import re
import sys
from pathlib import Path
from typing import Callable

import pytest

import openai4s
import openai4s.agent.loop as loop_mod
from openai4s.agent import Agent
from openai4s.agent.actions import is_completion_only_cell
from openai4s.kernel.recovery import BootstrapManifest, replay_safety_error
from openai4s.server import notebook_export, pipeline_wrapup, recovery_recipe
from openai4s.server.cell_run import script_run_target
from openai4s.server.completions import bookkeeping_calls
from openai4s.tools.dynamic import validate_dynamic_source

depth_is_reported = pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="ast.parse has no depth limit before Python 3.11",
)

#: A sum no supported interpreter reads: RecursionError on 3.11 to 3.14.
DEEP = "total = " + "+".join(["1"] * 200_000) + "\n"
#: The same, under the size a dynamic tool's source may have.
DEEP_TOOL = "total = " + "+".join(["1"] * 49_000) + "\n"

READERS = {
    "is_completion_only_cell": (lambda: is_completion_only_cell(DEEP), False),
    "script_run_target": (lambda: script_run_target(DEEP, "python"), None),
    "bookkeeping_calls": (lambda: bookkeeping_calls(DEEP), ()),
    "pipeline _assigned_strings": (
        lambda: pipeline_wrapup._assigned_strings([{"code": DEEP}]),
        {},
    ),
    "pipeline _python_ran": (
        lambda: pipeline_wrapup._python_ran(
            DEEP, "pipeline.py", re.compile("pipeline")
        ),
        False,
    ),
    "notebook _is_diagnostic_cell": (
        lambda: notebook_export._is_diagnostic_cell(DEEP),
        False,
    ),
}


@depth_is_reported
def test_the_sum_is_one_ast_parse_refuses_without_a_syntax_error():
    with pytest.raises((RecursionError, MemoryError)):
        ast.parse(DEEP)


@depth_is_reported
@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_reader_answers_as_for_a_cell_that_does_not_parse(reader):
    read, unparsed = READERS[reader]
    assert read() == unparsed


@depth_is_reported
def test_a_cell_too_deep_to_read_is_not_safe_to_replay():
    refusal = replay_safety_error(DEEP, language="python")
    assert isinstance(refusal, str) and refusal.startswith("cell does not parse")
    assert replay_safety_error("x = (", language="python").startswith(
        "cell does not parse"
    )


def _recorded_bootstrap(source: str) -> dict:
    """A recorded Python bootstrap manifest carrying one sidecar, ``source``."""
    data = source.encode("utf-8")
    return {
        "version": 2,
        "language": "python",
        "interpreter": sys.executable,
        "runtime_version": "3",
        "working_directory": "/work",
        "sidecars": [
            {
                "name": "deep",
                "sha256": hashlib.sha256(data).hexdigest(),
                "source_b64": base64.b64encode(data).decode("ascii"),
                "order": 0,
                "local_import_roots": ["deep"],
            }
        ],
    }


@depth_is_reported
def test_a_recorded_sidecar_too_deep_to_read_does_not_compile():
    # The same record with a source that reads is a manifest, so the empty
    # answer below is the depth and not a record this test got wrong.
    read = recovery_recipe._bootstrap_manifests(
        {"python": {"bootstrap_manifest": _recorded_bootstrap("total = 1\n")}}
    )
    assert [sidecar.name for sidecar in read["python"].sidecars] == ["deep"]

    deep = _recorded_bootstrap(DEEP)
    assert recovery_recipe._bootstrap_manifests({"python": {"bootstrap": deep}}) == {}
    # What the restore control reports, wrapped in its RecoveryActionError.
    with pytest.raises(ValueError, match="sidecar 'deep' does not compile"):
        BootstrapManifest.from_record(deep)


@depth_is_reported
def test_a_dynamic_tool_too_deep_to_read_is_refused_as_a_value_error():
    # The tool's caller turns ValueError into the refusal the model reads.
    with pytest.raises(ValueError):
        validate_dynamic_source(DEEP_TOOL)


class _Scripted:
    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = []

    def __call__(self, messages, cfg, **kw):
        self.calls.append(messages)
        content = (
            self._replies.pop(0)
            if self._replies
            else "```python\nhost.submit_output({}, ['Finished the task'])\n```"
        )
        return {
            "content": content,
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }


@depth_is_reported
def test_the_kernel_refuses_the_cell_and_the_run_goes_on(monkeypatch):
    scripted = _Scripted(
        [
            f"```python\n{DEEP}print('total', total)\n```",
            "```python\nprint('still here')\n```",
            "```python\nhost.submit_output({'after': True}, ['Ran the next cell'])\n```",
        ]
    )
    monkeypatch.setattr(loop_mod, "chat", scripted)

    result = Agent(use_skills=False, allow_delegate=False, max_turns=6).run("add them")

    assert result["stop_reason"] == "submitted"
    assert result["submitted_output"]["output"] == {"after": True}
    # The model was shown the kernel's refusal of the first Cell and then the
    # second Cell's output: three provider calls, one after each Cell.
    assert len(scripted.calls) == 3
    shown = "\n".join(
        str(message.get("content"))
        for message in scripted.calls[-1]
        if message.get("role") != "system"
    )
    assert "RecursionError" in shown
    assert "still here" in shown


# -- the next reader ---------------------------------------------------------

#: ``ast.parse`` calls whose input cannot be a source too deep to read.
TRUSTED_INPUT = {
    "server/contract.py": "reads this repository's own sources",
    "mcp_servers/example_server.py": "the example MCP server, in its own process",
}
_EXPECTS_DEPTH = {"RecursionError", "RuntimeError", "Exception", "BaseException"}


def _expects_depth(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    caught = (
        handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    )
    return any(
        isinstance(name, ast.Name) and name.id in _EXPECTS_DEPTH for name in caught
    )


def _is_ast_parse(call: ast.Call) -> bool:
    return (
        isinstance(call.func, ast.Attribute)
        and call.func.attr == "parse"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "ast"
    )


def _is_compile(call: ast.Call) -> bool:
    # The builtin. ``re.compile`` and its kind are attributes and read no Python.
    return isinstance(call.func, ast.Name) and call.func.id == "compile"


def _unguarded_calls(
    tree: ast.AST, reads: Callable[[ast.Call], bool]
) -> list[tuple[int, str]]:
    """(line, enclosing function) of each ``reads`` call outside a ``try``
    that expects RecursionError."""

    found: list[tuple[int, str]] = []

    def visit(node: ast.AST, guarded: bool, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Try):
            inside = guarded or any(_expects_depth(h) for h in node.handlers)
            for child in node.body:
                visit(child, inside, function)
            for child in (*node.handlers, *node.orelse, *node.finalbody):
                visit(child, guarded, function)
            return
        if isinstance(node, ast.Call) and reads(node) and not guarded:
            found.append((node.lineno, function))
        for child in ast.iter_child_nodes(node):
            visit(child, guarded, function)

    visit(tree, False, "<module>")
    return found


def _unguarded_parses(tree: ast.AST) -> list[int]:
    """Lines calling ``ast.parse`` outside a ``try`` that expects RecursionError."""

    return [line for line, _function in _unguarded_calls(tree, _is_ast_parse)]


#: Functions whose ``compile`` sits outside such a ``try`` because each of
#: their callers, all in the same file, sits inside one.
COMPILE_CAUGHT_BY_CALLERS = {
    "kernel/worker.py::_compile_cell": (
        "the Cell the kernel runs: `_run_cell` compiles it inside "
        "`except BaseException` and reports RecursionError to the model as "
        "the Cell's error (test_the_kernel_refuses_the_cell_and_the_run_goes_on)"
    ),
}


def _unguarded_compiles(root: Path) -> tuple[dict[str, list[int]], set[str]]:
    """Unguarded ``compile`` lines by file under ``root``, and the
    ``COMPILE_CAUGHT_BY_CALLERS`` entries that matched."""

    unguarded: dict[str, list[int]] = {}
    seen: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_bytes())
        for line, function in _unguarded_calls(tree, _is_compile):
            key = f"{relative}::{function}"
            if key in COMPILE_CAUGHT_BY_CALLERS:
                callers = [
                    node
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == function
                ]
                bare = _unguarded_calls(
                    tree,
                    lambda call, name=function: isinstance(call.func, ast.Name)
                    and call.func.id == name,
                )
                # The reason holds while the function has callers and every
                # one of them expects RecursionError.
                if callers and not bare:
                    seen.add(key)
                    continue
            unguarded.setdefault(relative, []).append(line)
    return unguarded, seen


def test_the_check_tells_a_guarded_parse_from_an_unguarded_one():
    guarded = (
        "try:\n    ast.parse(code)\nexcept (SyntaxError, RecursionError):\n    pass\n"
    )
    narrow = "try:\n    ast.parse(code)\nexcept SyntaxError:\n    pass\n"
    in_handler = "try:\n    pass\nexcept RecursionError:\n    ast.parse(code)\n"
    assert _unguarded_parses(ast.parse(guarded)) == []
    assert _unguarded_parses(ast.parse(narrow)) == [2]
    assert _unguarded_parses(ast.parse(in_handler)) == [4]
    assert _unguarded_parses(ast.parse("tree = ast.parse(code)\n")) == [1]


def test_every_ast_parse_in_the_product_expects_a_source_too_deep():
    root = Path(openai4s.__file__).resolve().parent
    unguarded = {}
    seen = set()
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        lines = _unguarded_parses(ast.parse(path.read_bytes()))
        if not lines:
            continue
        if relative in TRUSTED_INPUT:
            seen.add(relative)
            continue
        unguarded[relative] = lines
    assert unguarded == {}, (
        "ast.parse raises RecursionError for a source nested too deep; catch it "
        "beside SyntaxError, or list the file in TRUSTED_INPUT with the reason"
    )
    # An entry nothing matches any more is a reason nobody is checking.
    assert seen == set(TRUSTED_INPUT)


def test_the_check_tells_the_builtin_compile_and_who_catches_it(tmp_path):
    def unguarded(source: str) -> list[tuple[int, str]]:
        return _unguarded_calls(ast.parse(source), _is_compile)

    assert unguarded("pattern = re.compile(text)\n") == []
    assert unguarded("def f(s):\n    return compile(s, 'f', 'exec')\n") == [(2, "f")]
    assert (
        unguarded(
            "def f(s):\n    try:\n        compile(s, 'f', 'exec')\n"
            "    except (SyntaxError, RecursionError):\n        pass\n"
        )
        == []
    )
    # A listed function passes while every caller expects RecursionError, and
    # stops passing when one does not.
    tree = tmp_path / "kernel"
    tree.mkdir()
    listed = (
        "def _compile_cell(code, tag):\n    return compile(code, tag, 'exec')\n"
        "def _run_cell(code):\n    try:\n        _compile_cell(code, 't')\n"
        "    except BaseException:\n        pass\n"
    )
    (tree / "worker.py").write_text(listed)
    assert _unguarded_compiles(tmp_path) == ({}, set(COMPILE_CAUGHT_BY_CALLERS))
    (tree / "worker.py").write_text(
        listed + "def later(code):\n    _compile_cell(code, 'x')\n"
    )
    assert _unguarded_compiles(tmp_path) == ({"kernel/worker.py": [2]}, set())


def test_every_compile_in_the_product_expects_a_source_too_deep():
    unguarded, seen = _unguarded_compiles(Path(openai4s.__file__).resolve().parent)
    assert unguarded == {}, (
        "compile raises RecursionError for a source nested too deep; catch it "
        "beside SyntaxError, or list the function in COMPILE_CAUGHT_BY_CALLERS "
        "when every caller of it already does"
    )
    assert seen == set(COMPILE_CAUGHT_BY_CALLERS)
