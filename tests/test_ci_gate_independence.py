"""Each gate is its own job, so each can fail on its own.

Each gate in `ci.yml` is meant to fail independently of the others. Four of them
were steps inside another job: `check_directory_readmes` came after
`pre-commit` in `lint`, and the harness tier plus both response captures came
after `pytest` in `test`. A GitHub Actions step only runs when every step before
it passed, so all four were *unreachable* whenever the step above them was red.

That is not a smaller signal, it is a different one. A branch that failed
formatting and also added an undocumented directory reported one problem and
hid the other -- and the doc gap is the one a reviewer cannot see in the diff.
A branch with one unrelated red test looked exactly like a branch that had also
drifted the harness goldens and moved the response contract: three questions
collapsed into one answer, and the two that were never asked were reported as
though they had been.

The check is on the parsed workflow graph rather than on a run, because there is
no way to observe a step that did not execute from inside a working copy -- and
because the property is structural: it is about where the gate is declared, not
about what it returned this time.
"""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


#: The command that *is* each gate, and nothing else. Matched against `run:`
#: lines rather than against a step's `name`, which is prose that can say
#: anything. `pytest` excludes `--collect-only`: that step is a precondition of
#: the same gate, not a second one, and matching it would make the suite look
#: like it ran twice.
GATES = {
    "pre-commit": ("pre-commit run --all-files", ()),
    "directory-readmes": ("scripts/check_directory_readmes.py", ()),
    "mypy": ("uv run mypy", ()),
    "secret-scan": ("scripts/source_secret_scan.py", ()),
    "pytest": ("uv run pytest", ("--collect-only",)),
    "harness": ("harness.cli run --tier pr", ()),
    "response-schemas": ("scripts/capture_response_schemas.py --check", ()),
    "response-contract": ("scripts/capture_response_contract.py --check", ()),
    "container-image": ("scripts/container_smoke.sh", ()),
    "linux-bwrap-interrupt": ("harness.smoke.linux_bwrap_interrupt", ()),
    "linux-sandbox-full": ("harness.smoke.linux_sandbox", ()),
    # The two npm-side gates. They are separate for the reason this whole file
    # is about: "the installer behaves" and "the published package has anything
    # in it" are different questions, and a red answer to one must not withhold
    # the other.
    "skills-installer": ("tools/skills-installer/selftest.mjs", ()),
    "skills-package": ("tools/skills-installer/check_package.mjs", ()),
    # Deliberately `python -m pytest`, not the `uv run pytest` needle above:
    # the locked single-cell stack is its own independent question.
    "singlecell-skill": (
        "python -m pytest tests/test_single_cell_rna_analysis_skill.py",
        (),
    ),
}


def _job_for(gate: str) -> tuple[str, dict, int]:
    """(job id, job, index of the step that runs the gate)."""
    workflow = _workflow()
    found = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        for index, step in enumerate(job.get("steps") or []):
            needle, excluded = GATES[gate]
            for line in str(step.get("run") or "").splitlines():
                if needle in line and not any(bad in line for bad in excluded):
                    found.append((job_id, job, index))
                    break
    assert found, f"no job runs the {gate} gate; the check is asserting nothing"
    assert len(found) == 1, f"{gate} runs in more than one job: {[f[0] for f in found]}"
    return found[0]


@pytest.mark.parametrize("gate", sorted(GATES))
def test_every_gate_runs_in_a_job_of_its_own(gate):
    """Two gates in one job means the second is conditional on the first.

    `pytest` and `uv run pytest --collect-only` are the same job on purpose --
    collection is a precondition of running, not a separate question -- so the
    rule is stated over the gate list, which holds one entry per independent
    question.
    """
    job_id, _job, _index = _job_for(gate)
    others = sorted(
        other for other in GATES if other != gate and _job_for(other)[0] == job_id
    )
    assert not others, (
        f"the {gate} gate shares job {job_id!r} with {others}; "
        "whichever runs second cannot report while the first is failing"
    )


@pytest.mark.parametrize("gate", sorted(GATES))
def test_no_gate_sits_behind_another_command_that_can_fail_it(gate):
    """Setup may precede a gate; another gate's work may not.

    `uv sync` and a checkout are preconditions -- without them the gate cannot
    run at all, so a failure there is not a hidden answer. What must not precede
    it is a command that answers a *different* question, because then a red
    answer to that one silently withholds this one.
    """
    _job_id, job, index = _job_for(gate)
    steps = job.get("steps") or []
    before = []
    for step in steps[:index]:
        for line in str(step.get("run") or "").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # Preconditions, not answers. Without these the gate cannot run at
            # all, so a failure here is a broken job rather than a withheld
            # verdict. `compileall` and `--collect-only` belong to the suite
            # gate itself: an import error found by either is the same defect
            # `pytest` would report one step later, not a different question.
            if stripped.startswith(
                (
                    "uv sync",
                    "uv venv",
                    "npm ",
                    "npx ",
                    "python -m pip",
                    "sudo apt-get",
                    "sudo apparmor_parser",
                    "/usr/bin/bwrap ",
                    "uv run python -m compileall",
                    "uv run pytest --collect-only",
                )
            ):
                continue
            before.append(stripped)
    assert not before, (
        f"the {gate} gate runs after {before} in the same job; "
        "any of those failing means this gate never reports"
    )


def test_every_gate_the_release_receipt_runs_is_an_independent_ci_job():
    """The list above is the contract, so it must not drift from the gates a
    release receipt runs (`scripts/release_gates.LOCAL_GATES`, which
    `scripts/run_quality_gates.py` executes locally).

    A gate quietly dropped from `ci.yml` *and* from this dict would leave every
    assertion here green while the gate stopped existing. The typed release list
    is the third copy; it used to be prose in CLAUDE.md, which no check reads.
    """
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    try:
        from scripts import release_gates
    finally:
        sys.path.remove(str(root))
    needles = [command for command, _excluded in GATES.values()]
    unmatched = [
        gate.name
        for gate in release_gates.LOCAL_GATES
        if not any(needle in " ".join(gate.command) for needle in needles)
    ]
    assert not unmatched, (
        f"{unmatched} run in the release receipt but are not an independent CI "
        "gate in GATES; either add the gate or drop it from the receipt"
    )


def test_every_job_has_a_timeout():
    """A job with no timeout is a gate that can hang instead of failing, and a
    hung required check blocks a branch with no verdict at all."""
    jobs = (_workflow().get("jobs") or {}).items()
    missing = sorted(job_id for job_id, job in jobs if not job.get("timeout-minutes"))
    assert not missing, missing


def _assert_browser_driver_install_timeouts(workflow: dict) -> None:
    """`playwright install --with-deps` runs apt-get with no timeout of its own.
    A stalled mirror held one such step until the 45-minute job limit, so each
    carries its own bound. A missing bound is that hang again, and a bound at or
    over the job's never fires: the job is cancelled first, with no verdict on
    the step that hung."""
    checked = set()
    for job_id, job in (workflow.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            if "playwright install --with-deps" not in str(step.get("run") or ""):
                continue
            checked.add(job_id)
            bound = step.get("timeout-minutes")
            assert (
                bound is not None
            ), f"{job_id}: {step.get('name')!r} has no timeout-minutes"
            # Support literals and the workflow's per-engine conditional only.
            # Extracting every digit would accept -15, 15.5, and 3e2 (300),
            # or an env-derived timeout whose only literal is its fallback.
            if type(bound) is int:
                minutes = [bound]
            else:
                assert isinstance(bound, str), (
                    f"{job_id}: step timeout must be an integer or a supported "
                    f"expression, got {bound!r}"
                )
                literal = re.fullmatch(r"[0-9]+", bound)
                conditional = re.fullmatch(
                    r"\$\{\{\s*matrix\.engine\s*==\s*'[^']+'\s*"
                    r"&&\s*([0-9]+)\s*\|\|\s*([0-9]+)\s*\}\}",
                    bound,
                )
                assert literal or conditional, (
                    f"{job_id}: unsupported step timeout {bound!r}; "
                    "extend the validator before using a new expression form"
                )
                minutes = (
                    [int(bound)]
                    if literal
                    else [int(value) for value in conditional.groups()]
                )
            for value in minutes:
                assert 0 < value < job["timeout-minutes"], (
                    f"{job_id}: step bound {value} does not fire before the "
                    f"job's {job['timeout-minutes']}-minute limit"
                )
    expected = {"browser-smoke", "browser-stage0", "browser-team-mode"}
    assert (
        expected <= checked
    ), f"missing browser installs: {sorted(expected - checked)}"


def test_every_browser_driver_install_is_bounded_below_its_job():
    _assert_browser_driver_install_timeouts(_workflow())


@pytest.mark.parametrize(
    "bound",
    [
        None,
        True,
        0,
        -15,
        15.5,
        45,
        60,
        "15 minutes",
        "${{ matrix.engine == 'webkit' && -35 || 20 }}",
        "${{ matrix.engine == 'webkit' && 35.5 || 20 }}",
        "${{ matrix.engine == 'webkit' && 3e2 || 20 }}",
        "${{ matrix.engine == 'webkit' && 45 || 20 }}",
        "${{ matrix.engine == 'webkit' && 35 || 45 }}",
        "${{ env.INSTALL_TIMEOUT || 20 }}",
    ],
)
def test_browser_timeout_guard_rejects_invalid_bounds(bound):
    workflow = _workflow()
    step = next(
        step
        for step in workflow["jobs"]["browser-smoke"]["steps"]
        if "playwright install --with-deps" in step.get("run", "")
    )
    step["timeout-minutes"] = bound
    with pytest.raises(AssertionError, match="browser-smoke:"):
        _assert_browser_driver_install_timeouts(workflow)


@pytest.mark.parametrize(
    "job_id", ["browser-smoke", "browser-stage0", "browser-team-mode"]
)
def test_duplicate_installs_cannot_hide_a_missing_browser_job(job_id):
    workflow = _workflow()
    jobs = workflow["jobs"]
    for step in jobs[job_id]["steps"]:
        if "playwright install --with-deps" in step.get("run", ""):
            step["run"] = "echo browser dependencies are cached"
    other = jobs["browser-stage0" if job_id == "browser-smoke" else "browser-smoke"]
    duplicate = next(
        step
        for step in other["steps"]
        if "playwright install --with-deps" in step.get("run", "")
    )
    other["steps"].append(deepcopy(duplicate))
    with pytest.raises(AssertionError, match=f"missing browser installs:.*{job_id}"):
        _assert_browser_driver_install_timeouts(workflow)
