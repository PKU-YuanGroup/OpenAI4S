#!/usr/bin/env python3
"""Run the offline gates a change needs, chosen from the files it touches.

    uv run python scripts/check_changes.py            # run them
    uv run python scripts/check_changes.py --dry-run  # only print the plan

A green `pytest` says nothing about the other CI jobs, and which of those a
change can turn red depends on what it touched. This replaces the contributor
guide's prose mapping ("a gateway route -> both response captures; scenario
code -> the harness tier; ...") with the mapping itself, so it is applied
rather than remembered. Every gate runs even after one fails.

Changed files are the commits since the merge base with `origin/main` (or
`main`), plus staged, unstaged and untracked files.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass

ALWAYS = "always"


@dataclass(frozen=True)
class Gate:
    name: str
    command: tuple[str, ...]
    #: Path prefixes that make this gate necessary; `ALWAYS` for every change.
    triggers: tuple[str, ...]
    #: What a caller must know before starting it; printed with the plan.
    note: str = ""


# pre-commit covers formatting, ruff, strict mypy, CSS tokens and the bilingual
# directory READMEs (a new file needs a row in both).
GATES: tuple[Gate, ...] = (
    Gate(
        "pre-commit",
        ("uv", "run", "pre-commit", "run", "--all-files"),
        (ALWAYS,),
    ),
    # CI runs this on every pull request; a test fixture shaped like a real key
    # turns it red.
    Gate(
        "source-security",
        ("uv", "run", "python", "scripts/source_secret_scan.py"),
        (ALWAYS,),
    ),
    # An agent that knows only this script's name tends to start it under a
    # 10-minute command limit, and loses the run when the suite is killed.
    Gate(
        "pytest",
        ("uv", "run", "pytest", "-n", "auto", "--maxprocesses=4", "--dist", "loadfile"),
        (ALWAYS,),
        note=(
            "the whole suite runs longer than 10 minutes on four workers: start"
            " this script with a time limit of 30 minutes or more, or it is"
            " killed before it reports"
        ),
    ),
    Gate(
        "response-contract",
        ("uv", "run", "python", "scripts/capture_response_contract.py", "--check"),
        ("openai4s/server/",),
    ),
    Gate(
        "response-schemas",
        ("uv", "run", "python", "scripts/capture_response_schemas.py", "--check"),
        ("openai4s/server/",),
    ),
    Gate(
        "harness-pr",
        (
            "uv",
            "run",
            "python",
            "-m",
            "harness.cli",
            "run",
            "--tier",
            "pr",
            "--offline",
        ),
        (
            "harness/",
            "openai4s/agent/",
            "openai4s/host/",
            "openai4s/host_dispatch.py",
            "openai4s/orchestration/",
            "openai4s/judgment/",
            "openai4s/rl/",
        ),
    ),
    # The build rewrites `openai4s/server/webui/dist/`; CI rebuilds and fails
    # on any difference, so commit the rebuilt tree with the source.
    Gate(
        "frontend",
        ("sh", "-c", "npm test --prefix frontend && npm run build --prefix frontend"),
        # `csv.prop.test.ts` holds the share page's CSV reader to the workbench's.
        ("frontend/", "openai4s/server/webui/share/"),
    ),
    Gate(
        "release-artifacts",
        (
            "sh",
            "-c",
            "uv build --no-sources --out-dir dist --clear"
            " && uv run python scripts/verify_release_artifacts.py dist",
        ),
        ("pyproject.toml", "MANIFEST.in", "uv.lock", "skills/", "envs/", "workflows/"),
    ),
)


def plan(paths: Iterable[str]) -> list[Gate]:
    """The gates `paths` need, in run order; none for no change."""
    changed = [path for path in paths if path]
    if not changed:
        return []
    return [
        gate
        for gate in GATES
        if ALWAYS in gate.triggers
        or any(path.startswith(gate.triggers) for path in changed)
    ]


def _git(*args: str) -> list[str]:
    done = subprocess.run(("git", *args), capture_output=True, text=True)
    return done.stdout.split("\n") if done.returncode == 0 else []


def changed_paths() -> list[str]:
    paths: set[str] = set()
    for base in ("origin/main", "main"):
        merge_base = _git("merge-base", "HEAD", base)
        if merge_base and merge_base[0]:
            paths.update(_git("diff", "--name-only", f"{merge_base[0]}...HEAD"))
            break
    paths.update(_git("diff", "--name-only", "HEAD"))
    paths.update(_git("ls-files", "--others", "--exclude-standard"))
    return sorted(path for path in paths if path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print the plan only")
    args = parser.parse_args(argv)

    paths = changed_paths()
    gates = plan(paths)
    print(
        f"{len(paths)} changed file(s); gates: {', '.join(g.name for g in gates) or 'none'}"
    )
    # Before any gate starts, so a run that is cut short has still said it.
    for gate in gates:
        if gate.note:
            print(f"  note on {gate.name}: {gate.note}", flush=True)
    if args.dry_run:
        for gate in gates:
            print(f"  {gate.name}: {' '.join(gate.command)}")
        return 0
    failed = []
    for gate in gates:
        print(f"--- {gate.name}: {' '.join(gate.command)}", flush=True)
        if subprocess.run(gate.command).returncode != 0:
            failed.append(gate.name)
    print("failing gates: " + ", ".join(failed) if failed else "all gates passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
