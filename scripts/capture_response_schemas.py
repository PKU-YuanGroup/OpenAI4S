#!/usr/bin/env python3
"""Regenerate (or verify) the frozen response shapes in docs/response-schemas.json.

    uv run python scripts/capture_response_schemas.py            # rewrite the artifact
    uv run python scripts/capture_response_schemas.py --check     # fail on drift

Runs the offline suite with the capture installed and records what every route
actually returned. The suite is the corpus: routes it exercises get a schema,
routes it does not are reported as uncovered. That number is the point -- it
says how much of the HTTP surface is pinned, and it is meant to go up.

It also warns, naming the test, when a response was recorded while that test
had replaced a process start or a network call and carried no
`stubbed_backend` marker: the answer may be the stand-in's rather than the
route's. Known exceptions are listed in `UNMARKED_STUB_EXCEPTIONS` below.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from openai4s.server import contract, response_capture  # noqa: E402

_MAX_WORKERS = 4

# ---------------------------------------------------------------------------
# Tests that record a response through a stand-in
# ---------------------------------------------------------------------------
#
# `tests/conftest.py` pauses the recorder for a test marked `stubbed_backend`.
# A test that stubs without the marker is still recorded, and a capture has
# twice recorded a stand-in's answers as routes' shapes that way: stubbed
# services in 5cc5540cc, refused process starts and connections in R2-22.
# During a capture the conftest calls `install_stub_probe`, which notes every
# response recorded while one of these names differs from what it was when
# the capture started; `main` names each such test unless it is listed below.

#: The process-wide names a stand-in for a process start or a network call
#: replaces: (module, attribute path).
STUB_TARGETS: tuple[tuple[str, str], ...] = (
    ("subprocess", "Popen"),
    ("subprocess", "Popen.__init__"),
    ("subprocess", "run"),
    ("subprocess", "check_output"),
    ("subprocess", "check_call"),
    ("subprocess", "call"),
    ("socket", "socket"),
    ("socket", "socket.connect"),
    ("socket", "create_connection"),
    ("socket", "getaddrinfo"),
    ("urllib.request", "urlopen"),
)

_TRIPWIRE = (
    "the stand-ins only raise if they are called, and the test checks that "
    "the route calls none of them"
)
_REMOTE_SSH = (
    "the stand-in plays the remote host's ssh, which an offline run does not "
    "have; the route's answer is the daemon's own handling of the exit it gives"
)
_LOOPBACK_SITE = (
    "the stand-ins point a made-up host at the test's own loopback site for "
    "the kernel's fetch; the routes recorded, the network settings and a "
    "permission revoke, read stored rules and grants"
)

#: Tests that record responses while a process start or a network call is
#: replaced, and that deliberately carry no `stubbed_backend` marker. Keyed by
#: test id without parameters; the value says why the recorded answer is still
#: the route's. `tests/test_capture_stub_probe.py` pins this list: an entry is
#: added there and here in the same change, never to quieten a warning alone.
UNMARKED_STUB_EXCEPTIONS: dict[str, str] = {
    "tests/test_attention_view.py::"
    "test_get_does_not_spawn_retry_approve_or_harvest": _TRIPWIRE,
    "tests/test_compute_task_centre.py::"
    "test_a_confirmed_cancel_clears_the_earlier_unconfirmed_note": _REMOTE_SSH,
    "tests/test_compute_task_centre.py::"
    "test_a_job_that_ends_during_an_unconfirmed_cancel_is_reported_as_ended": (
        _REMOTE_SSH
    ),
    "tests/test_compute_task_centre.py::"
    "test_a_job_that_is_lost_from_sight_during_an_unconfirmed_cancel_"
    "is_not_called_ended": _REMOTE_SSH,
    "tests/test_compute_task_centre.py::"
    "test_cancel_after_restart_still_requires_an_explicit_confirm": _REMOTE_SSH,
    "tests/test_compute_task_centre.py::"
    "test_confirmed_cancel_writes_cancelled_and_contacts_the_remote": _REMOTE_SSH,
    "tests/test_compute_task_centre.py::"
    "test_refresh_of_an_owned_terminal_job_returns_the_record_without_a_probe": (
        _TRIPWIRE
    ),
    "tests/test_compute_task_centre.py::"
    "test_unreachable_cancel_is_indeterminate_and_does_not_write_cancelled": (
        _REMOTE_SSH
    ),
    "tests/test_diagnostics_routes.py::"
    "test_status_adds_no_network_subprocess_or_business_writes": (
        "the stand-ins refuse every process start and every connection but "
        "the test's own request to its daemon, which they pass to the real "
        "call, and the test checks that nothing was refused"
    ),
    "tests/test_r1_net_grant_lifecycle.py::"
    "test_a_revoked_grant_refuses_the_next_fetch_from_a_running_kernel": (
        _LOOPBACK_SITE
    ),
    "tests/test_r2_network_rule_reach.py::"
    "test_a_request_a_wildcard_rule_approves_is_a_session_grant": _LOOPBACK_SITE,
    "tests/test_skill_catalog_readiness_route.py::"
    "test_browsing_the_catalogue_starts_nothing_and_contacts_nobody": _TRIPWIRE,
    "tests/test_startup_no_implicit_side_effects.py::"
    "test_an_unconfirmed_post_to_the_example_route_reaches_nothing": _TRIPWIRE,
    "tests/test_web_onboarding.py::"
    "test_get_onboarding_spawns_no_process_and_writes_nothing": _TRIPWIRE,
}

#: One process's notes sit beside the destination, like the xdist shares, and
#: are read after pytest exits.
STUB_FINDINGS_SUFFIX = ".stubs.jsonl"

_MISSING = object()


def _stub_targets() -> dict[str, object]:
    """What each name in `STUB_TARGETS` is right now."""
    found: dict[str, object] = {}
    for module_name, attribute in STUB_TARGETS:
        try:
            value: object = importlib.import_module(module_name)
            for part in attribute.split("."):
                value = getattr(value, part)
        except Exception:  # noqa: BLE001 - a name a test removed is replaced
            value = _MISSING
        found[f"{module_name}.{attribute}"] = value
    return found


def stub_findings_path(destination: Path, process: str | int) -> Path:
    """Where one process of a capture notes the tests it saw."""
    destination = Path(destination)
    return destination.with_name(f"{destination.name}.{process}{STUB_FINDINGS_SUFFIX}")


def install_stub_probe(recorder: response_capture.Recorder, destination: Path) -> Path:
    """Note each response `recorder` keeps while a stub target is replaced.

    It only observes: `observe` and `observe_raw` are called exactly as
    before, with the same arguments, whatever the probe does. Call it before
    any test runs: what the names are then is what "replaced" is measured
    against.
    """
    baseline = _stub_targets()
    target = stub_findings_path(destination, os.getpid())
    noted: set[tuple[str, tuple[str, ...], str, str, int]] = set()

    def note(method: str, path: str, code: int, route: str | None) -> None:
        if recorder.paused:
            return
        now = _stub_targets()
        changed = [name for name, value in baseline.items() if now[name] is not value]
        # A replaced class takes its methods with it: name the class alone.
        replaced = tuple(
            sorted(
                name
                for name in changed
                if not any(name.startswith(f"{other}.") for other in changed)
            )
        )
        if not replaced:
            return
        current = os.environ.get("PYTEST_CURRENT_TEST", "")
        # "<node id> (call)": the phase is the last word, and a parameter id
        # may itself contain spaces.
        test = current.rsplit(" ", 1)[0] if current else "?"
        resolved = route or response_capture.route_for(path) or path
        key = (test, replaced, method, resolved, int(code))
        if key in noted:
            return
        noted.add(key)
        row = {
            "test": test,
            "replaced": list(replaced),
            "method": method,
            "route": resolved,
            "status": int(code),
        }
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")

    for name in ("observe", "observe_raw"):
        original = getattr(recorder, name)

        def observed(
            method: str,
            path: str,
            code: int,
            *args: Any,
            _original: Any = original,
            **kwargs: Any,
        ) -> Any:
            try:
                note(method, path, code, kwargs.get("route"))
            except Exception:  # noqa: BLE001 - never change what is recorded
                pass
            return _original(method, path, code, *args, **kwargs)

        setattr(recorder, name, observed)
    return target


def read_stub_findings(destination: Path) -> list[dict[str, Any]]:
    """Every note the processes of one capture left beside `destination`."""
    destination = Path(destination)
    if not destination.parent.is_dir():
        return []
    prefix = f"{destination.name}."
    rows: list[dict[str, Any]] = []
    for path in sorted(destination.parent.iterdir(), key=lambda item: item.name):
        if not (
            path.is_file()
            and path.name.startswith(prefix)
            and path.name.endswith(STUB_FINDINGS_SUFFIX)
        ):
            continue
        for line in path.read_text("utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                # A worker killed mid-write leaves half a line; the rest of
                # its notes still stand.
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def unmarked_stub_warning(
    findings: Iterable[Mapping[str, Any]],
    exceptions: Mapping[str, str] = UNMARKED_STUB_EXCEPTIONS,
) -> list[str]:
    """The warning for `findings`, one test at a time; empty when none is new."""
    tests: dict[str, dict[str, set[str]]] = {}
    for row in findings:
        test = str(row.get("test") or "?")
        if test.split("[", 1)[0] in exceptions:
            continue
        entry = tests.setdefault(test, {"replaced": set(), "recorded": set()})
        entry["replaced"].update(str(name) for name in row.get("replaced") or ())
        entry["recorded"].add(
            f"{row.get('method')} {row.get('route')} {row.get('status')}"
        )
    if not tests:
        return []
    lines = [
        f"warning: {len(tests)} tests had a response recorded while they "
        "replaced a process start or a network call, and carry no "
        "`stubbed_backend` marker:"
    ]
    for test in sorted(tests):
        lines.append(f"  {test}")
        lines.append(f"    replaced: {', '.join(sorted(tests[test]['replaced']))}")
        lines.append(f"    recorded: {'; '.join(sorted(tests[test]['recorded']))}")
    lines.append(
        "Mark a test `stubbed_backend` if a stand-in answered for the route. "
        "If none did, list it in UNMARKED_STUB_EXCEPTIONS in "
        "scripts/capture_response_schemas.py with the reason, and in the pin "
        "in tests/test_capture_stub_probe.py."
    )
    return lines


def _run_suite(destination: Path) -> int:
    env = dict(os.environ)
    env["OPENAI4S_CAPTURE_SCHEMAS"] = str(destination)
    # The response artifact is a CI/offline contract. Do not let an optional
    # OpenMHS checkout on a developer machine alter collection order, import
    # paths, or the global native-tool catalog while the suite is captured.
    # `capture_response_contract.py` applies the same posture for its route
    # driver; schema capture must be equally reproducible.
    env["OPENAI4S_OPENMHS"] = "off"
    # Deliberately no -x. Stopping at the first failure truncates the capture,
    # and every route the run never reached would then be reported as "frozen
    # but no longer observed" -- drift that is really just an aborted run.
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            # No `-q`: addopts already passes one, and a second hides the
            # `N passed, M failed` line this gate's log is read for.
            "--no-header",
            # The same width and scheduler CI runs the suite under. This used
            # to be the one gate that could not take them: the capture is
            # written once per session, so four workers each writing the same
            # destination would retain only the last one's fraction of the
            # evidence. They now leave shares that `response_capture.assemble`
            # merges below through the same `merge` call `Recorder.observe`
            # makes, so a route observed in two workers reaches the schema it
            # would have reached in one process.
            "-n",
            "auto",
            "--maxprocesses",
            str(_MAX_WORKERS),
            "--dist",
            "loadfile",
            "tests",
        ],
        cwd=ROOT,
        env=env,
    )
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare against the committed artifact instead of rewriting it",
    )
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        captured = Path(tmp) / "captured.json"
        code = _run_suite(captured)
        if code != 0 and args.check:
            # Do not assemble a known-aborted run.  Besides being incomplete,
            # a worker failure may be the reason a share is absent; the pytest
            # failure is the useful result and must not be hidden by a second
            # assembly error.
            print(
                f"the suite failed (pytest exited {code}); the capture would be "
                "incomplete and any drift it reported would be an artefact of "
                "that, not a real change",
                file=sys.stderr,
            )
            return code
        # Merge the workers' shares, if the run was split. Here rather than in
        # a pytest hook because every one of those processes has now exited:
        # there is no writer left to race.
        try:
            response_capture.assemble(captured, require_complete=True)
        except (OSError, ValueError) as error:
            print(
                f"the xdist response capture was incomplete: {error}",
                file=sys.stderr,
            )
            return code or 1
        if code != 0:
            # Regeneration must still work here. The suite contains tests that
            # validate this very artifact, so a stale file makes them fail --
            # and refusing to write on a failing suite would mean the only way
            # to fix the file is blocked by the file being unfixed. Say the
            # capture may be short and let the coverage line be the check.
            print(
                f"\nwarning: the suite failed (pytest exited {code}), so this "
                "capture may have missed routes. Compare the coverage line "
                "below against the previous run before committing.",
                file=sys.stderr,
            )
        if not captured.is_file():
            print(
                "no responses were captured; the suite did not reach the gateway",
                file=sys.stderr,
            )
            return 1
        observed = json.loads(captured.read_text("utf-8"))
        stubbed = read_stub_findings(captured)

    routes = observed.get("routes") or {}
    covered = {key.split(" ", 1)[1].rsplit(" [", 1)[0] for key in routes}
    known = contract.http_routes()
    uncovered = sorted(known - covered)
    print(f"captured {len(routes)} route/status shapes")
    print(
        f"coverage: {len(covered)}/{len(known)} routes exercised by the offline suite"
    )

    if uncovered:
        # The count on its own is not actionable. These are the routes whose
        # responses nothing checks, so they are also the list of tests worth
        # writing next -- and leaving it as a number is how a known gap turns
        # into a forgotten one.
        print(f"\n{len(uncovered)} routes no offline test reaches:")
        for route in uncovered:
            print(f"  {route}")

    # A warning, not a gate: it changes neither the capture nor the exit code.
    warning = unmarked_stub_warning(stubbed)
    if warning:
        print("", file=sys.stderr)
        for line in warning:
            print(line, file=sys.stderr)

    if args.check:
        problems = response_capture.check(observed, response_capture.load())
        breaking = [p for p in problems if "BREAKING" in p]
        other = [p for p in problems if "BREAKING" not in p]

        if other:
            # Reported, not enforced. The capture depends on which optional
            # extras are installed and on which tests a platform skips: a route
            # whose list is empty here and populated there differs in shape
            # without anything having changed. Failing on that would train
            # everyone to regenerate the file to make CI shut up, which is how
            # a contract gate stops meaning anything.
            print("\nshapes moved without breaking a client:")
            for problem in other:
                print(f"  {problem}")
            print("  (regenerate and commit when the change is yours)")

        if breaking:
            print("\na client written against the frozen shapes would break:")
            for problem in breaking:
                print(f"  {problem}")
            print(
                "\nIf this was intended, rerun without --check and commit the "
                "diff. If it was not, the diff is the bug report."
            )
            return 1

        if uncovered:
            # A gate now, not a metric. Plan line 311 says a new or changed
            # route must update the response schema and the response contract,
            # and this was the only thing positioned to enforce the first half
            # -- it printed the list and returned 0, so a route could sit in the
            # contract with no shape indefinitely. `/frames/<id>/admissions/<id>`
            # did, for forty-three commits.
            #
            # Safe to turn on today precisely because the number is 0: this
            # cannot fail on work already done, only on work that skips the
            # test. A route genuinely unreachable offline belongs in the
            # contract's own exclusions with a reason, not in a list nobody
            # reads.
            print(
                f"\n{len(uncovered)} routes are in the contract with no frozen "
                "shape. Drive them from the offline suite, or say in the "
                "contract why they cannot be."
            )
            return 1

        print("no breaking change to the frozen response shapes")
        return 0

    written = response_capture.save(observed)
    print(f"wrote {written.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
