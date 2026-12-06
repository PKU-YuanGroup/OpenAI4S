"""Rules the root agent guide used to state in prose, checked here instead.

Each test replaced sentences of `CLAUDE.md` (`AGENTS.md` is the same file).
A sentence an agent can skim past is a suggestion; a red test is not, and it
costs no context window on the turns where the rule is not in play.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

FIRST_PARTY = ("openai4s", "openai4s_compute_provider", "openai4s_worker_runtime")

#: Modules that run only inside another program's interpreter, where the
#: package they import belongs to that program: the OpenMHS lab loads its
#: instrument drivers in the lab's own environment, which has `mhs`.
RUN_ELSEWHERE = frozenset(
    {
        "openai4s/mhs_lab/instruments/assay_station/driver.py",
        "openai4s/mhs_lab/instruments/flow_reactor/driver.py",
    }
)

_GUARDING_HANDLERS = {
    "ImportError",
    "ModuleNotFoundError",
    "Exception",
    "BaseException",
}


def test_agents_md_is_the_same_file_as_claude_md():
    """Codex reads `AGENTS.md`, Claude Code reads `CLAUDE.md`; one text serves
    both, so neither can drift from the other."""
    agents = ROOT / "AGENTS.md"
    assert agents.is_symlink(), "AGENTS.md must be a symlink to CLAUDE.md"
    assert agents.resolve() == (ROOT / "CLAUDE.md").resolve()


def _guarded(parents: list[ast.AST]) -> bool:
    for parent in parents:
        if isinstance(parent, ast.If) and "TYPE_CHECKING" in ast.unparse(parent.test):
            return True
        if isinstance(parent, ast.Try):
            for handler in parent.handlers:
                if handler.type is None:
                    return True
                types = (
                    handler.type.elts
                    if isinstance(handler.type, ast.Tuple)
                    else [handler.type]
                )
                names = {
                    node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
                    for node in types
                }
                if names & _GUARDING_HANDLERS:
                    return True
    return False


def _unguarded_module_level_imports(path: Path) -> list[str]:
    """Third-party imports that run when the module is imported."""
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    found: list[str] = []

    def visit(node: ast.AST, parents: list[ast.AST]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue  # runs only when that capability is used
            if isinstance(child, ast.Import):
                modules = [alias.name for alias in child.names]
            elif isinstance(child, ast.ImportFrom) and not child.level:
                modules = [child.module or ""]
            else:
                modules = []
            for module in modules:
                top = module.split(".")[0]
                if top in stdlib or top in FIRST_PARTY or _guarded(parents):
                    continue
                found.append(f"{path.relative_to(ROOT)}:{child.lineno}: {module}")
            visit(child, [*parents, child])

    visit(ast.parse(path.read_text(encoding="utf-8"), str(path)), [])
    return found


def test_the_core_declares_no_runtime_dependency():
    """The engine, the LLM client and the web server are stdlib-only by design;
    optional science libraries live in extras."""
    assert PYPROJECT["project"].get("dependencies", []) == []


def test_every_shipped_module_imports_with_nothing_installed():
    """`dependencies = []` holds only if importing any shipped module works in an
    environment with nothing else installed. A third-party import at module
    level must sit under `try/except ImportError` (or `if TYPE_CHECKING`); one
    inside a function runs only when that capability is used. The release
    import smoke covers a dozen entry modules; this covers all of them."""
    offenders = [
        line
        for package in FIRST_PARTY
        for path in sorted((ROOT / package).rglob("*.py"))
        if str(path.relative_to(ROOT)) not in RUN_ELSEWHERE
        for line in _unguarded_module_level_imports(path)
    ]
    assert not offenders, offenders


def test_the_run_elsewhere_list_names_files_that_exist():
    missing = sorted(name for name in RUN_ELSEWHERE if not (ROOT / name).is_file())
    assert not missing, missing


def test_lint_and_format_targets_are_pinned():
    """Without `select`, ruff's rule set is whatever the pinned ruff calls its
    default (0.0.274: effectively E + F; 0.16: 413 rules), so a version bump
    would silently adopt hundreds of rules. Adopt more families one per PR, by
    editing this list. Without `target-version`, black picks a target per file
    from the interpreter running the hook and skips its AST safety check on
    older ones; it stays at the `requires-python` floor."""
    tool = PYPROJECT["tool"]
    assert tool["ruff"]["lint"]["select"] == ["E", "F"]
    floor = re.fullmatch(r">=\s*3\.(\d+)", PYPROJECT["project"]["requires-python"])
    assert floor, PYPROJECT["project"]["requires-python"]
    assert tool["black"]["target-version"] == [f"py3{floor.group(1)}"]
    assert tool["isort"]["profile"] == "black"


@pytest.mark.parametrize("tree", ["skills*", "envs*", "workflows*"])
def test_data_only_trees_ship_as_packages(tree):
    """An installed `openai4s` resolves these as namespace packages. With
    `workflows*` missing, an installed `openai4s benchmark` found zero
    manifests and passed with exit code 0."""
    assert tree in PYPROJECT["tool"]["setuptools"]["packages"]["find"]["include"]


def _check_changes():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_changes", ROOT / "scripts" / "check_changes.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve the defining module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ([], []),
        (["openai4s/storage/metadata.py"], ["pre-commit", "pytest"]),
        (["tests/test_kernel.py"], ["pre-commit", "pytest"]),
        (
            ["openai4s/server/gateway.py"],
            ["pre-commit", "pytest", "response-contract", "response-schemas"],
        ),
        (["openai4s/host_dispatch.py"], ["pre-commit", "pytest", "harness-pr"]),
        (["harness/scenarios/x.json"], ["pre-commit", "pytest", "harness-pr"]),
        (["frontend/src/app.tsx"], ["pre-commit", "pytest", "frontend"]),
        (["pyproject.toml"], ["pre-commit", "pytest", "release-artifacts"]),
        (["skills/x/SKILL.md"], ["pre-commit", "pytest", "release-artifacts"]),
    ],
)
def test_check_changes_runs_the_gates_a_change_can_turn_red(paths, expected):
    """`scripts/check_changes.py` is the guide's old "match the gate to what
    you touched" paragraph as code; this pins the mapping."""
    assert [gate.name for gate in _check_changes().plan(paths)] == expected


def test_check_changes_names_only_commands_that_exist():
    module = _check_changes()
    for gate in module.GATES:
        for word in gate.command:
            if word.startswith("scripts/"):
                assert (ROOT / word).is_file(), word
