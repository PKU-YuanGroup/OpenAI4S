"""Rules the root agent guide used to state in prose, checked here instead.

Each test replaced sentences of `CLAUDE.md` (`AGENTS.md` is the same file).
A sentence an agent can skim past is a suggestion; a red test is not, and it
costs no context window on the turns where the rule is not in play.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
import types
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


#: The gates no change can skip.
EVERY_CHANGE = ["pre-commit", "source-security", "pytest"]


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ([], []),
        (["openai4s/storage/metadata.py"], EVERY_CHANGE),
        (["tests/test_kernel.py"], EVERY_CHANGE),
        (
            ["openai4s/server/gateway.py"],
            [*EVERY_CHANGE, "response-contract", "response-schemas"],
        ),
        (["openai4s/host_dispatch.py"], [*EVERY_CHANGE, "harness-pr"]),
        (["harness/scenarios/x.json"], [*EVERY_CHANGE, "harness-pr"]),
        (["frontend/src/app.tsx"], [*EVERY_CHANGE, "frontend"]),
        (
            ["openai4s/server/webui/share/share.js"],
            [*EVERY_CHANGE, "response-contract", "response-schemas", "frontend"],
        ),
        (["pyproject.toml"], [*EVERY_CHANGE, "release-artifacts"]),
        (["skills/x/SKILL.md"], [*EVERY_CHANGE, "release-artifacts"]),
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


def test_check_changes_says_how_long_to_allow_before_it_starts(monkeypatch, capsys):
    """Six of twelve agents that knew only this script's name started it
    under a 10-minute command limit and lost the run when the suite was
    killed. The plan they read first now says how long to allow."""
    module = _check_changes()
    monkeypatch.setattr(module, "changed_paths", lambda: ["openai4s/store.py"])
    printed_before_each_gate = []

    def run(command, *args, **kwargs):
        printed_before_each_gate.append(capsys.readouterr().out)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(module, "subprocess", types.SimpleNamespace(run=run))
    assert module.main(["--dry-run"]) == 0
    assert "30 minutes" in capsys.readouterr().out
    assert module.main([]) == 0
    assert "30 minutes" in printed_before_each_gate[0]


GUIDE = ROOT / "CLAUDE.md"

#: Words the guide shows as an example argument rather than as a name.
GUIDE_PLACEHOLDERS = frozenset({"tests/test_x.py"})

_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_PATH_WORD = re.compile(
    r"(?:[\w.-]+/)+[\w.-]*|[\w-]+\.(?:py|md|toml|ya?ml|json|sh|mjs|R|css|js|lock)"
)
_SNAKE_WORD = re.compile(r"_?[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+")


def _code_words(text: str) -> list[str]:
    words = []
    for span in _CODE_SPAN.findall(text):
        if "://" not in span:
            words += [
                word.strip(",;:()[]'\"").removeprefix("./").removeprefix("@")
                for word in span.split()
            ]
    return words


def guide_paths(text: str) -> set[str]:
    return {
        word
        for word in _code_words(text)
        if _PATH_WORD.fullmatch(word) and not word.startswith(("~", "-", "$"))
    }


def guide_identifiers(text: str) -> set[str]:
    return {
        name
        for word in _code_words(text)
        if not _PATH_WORD.fullmatch(word)
        for name in _SNAKE_WORD.findall(word)
    }


def _tracked_paths() -> tuple[set[str], set[str]]:
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=ROOT,
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError):
        pytest.skip("not a git checkout")
    files = set(filter(None, listed.split("\0")))
    dirs = {parent.as_posix() for name in files for parent in Path(name).parents}
    return files, dirs - {"."}


def unresolved_paths(paths: set[str], files: set[str], dirs: set[str]) -> list[str]:
    """A path resolves from the root, from `openai4s/`, or as the tail of a
    tracked path (the guide may name `r_worker.R` or `webui/vendor/`)."""
    names = files | dirs
    missing = []
    for word in sorted(paths - GUIDE_PLACEHOLDERS):
        path = word.rstrip("/")
        if path in names or f"openai4s/{path}" in names:
            continue
        if not any(name.endswith(f"/{path}") for name in names):
            missing.append(word)
    return missing


def unmatched_identifiers(identifiers: set[str]) -> list[str]:
    """Identifiers that appear as a whole word in no tracked file but the guide."""
    if not identifiers:
        return []
    patterns = [arg for name in sorted(identifiers) for arg in ("-e", name)]
    try:
        grep = subprocess.run(
            ["git", "grep", "-I", "-h", "-o", "-w", "-F", *patterns, "--", "."]
            + [":(exclude)CLAUDE.md", ":(exclude)AGENTS.md"],
            cwd=ROOT,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("not a git checkout")
    if grep.returncode not in (0, 1):  # 1 means no line matched
        pytest.skip(f"git grep failed: {grep.stderr.decode('utf-8', 'replace')}")
    found = set(grep.stdout.decode("utf-8", "replace").splitlines())
    return sorted(identifiers - found)


def test_the_guide_names_only_paths_that_exist():
    """A renamed file leaves the guide pointing at nothing, and an agent that
    trusts it searches for a module that is gone."""
    files, dirs = _tracked_paths()
    text = GUIDE.read_text(encoding="utf-8")
    assert not unresolved_paths(guide_paths(text), files, dirs)


def test_the_guide_names_only_identifiers_that_exist():
    """The same for the locks, frames and variables it names."""
    _tracked_paths()  # skips outside a git checkout
    text = GUIDE.read_text(encoding="utf-8")
    assert not unmatched_identifiers(guide_identifiers(text))


#: The guide's size when a pre-registered blind ablation measured it
#: (2026-12-05: two real bug fixes from this repository, three fresh runs per
#: text). Neither the 35 KB guide it replaced nor a 6-7 KB text of task-domain
#: rules scored the 2 points out of 10 more that keeping them required.
#: Text past this size has not been measured.
GUIDE_BUDGET_BYTES = 2048


def test_the_guide_stays_within_the_size_it_was_measured_at():
    size = len(GUIDE.read_bytes())
    assert size <= GUIDE_BUDGET_BYTES, (
        f"CLAUDE.md is {size} bytes, past the {GUIDE_BUDGET_BYTES} it was measured"
        " at: make the new rule a test or a lint check, or measure the longer text"
        " first"
    )
