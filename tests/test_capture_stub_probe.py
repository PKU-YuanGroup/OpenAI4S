"""A capture names each test that records through a stand-in without the marker.

`docs/response-schemas.json` claims to be captured from real responses, and a
test marked `stubbed_backend` pauses the recorder so a stand-in's answer is
never frozen as a route's contract. A test that stubs without the marker is
recorded anyway, and a capture has twice taken a stand-in's answers that way
(5cc5540cc, R2-22). `scripts/capture_response_schemas.py` now warns, naming
each test that had a response recorded while it replaced a process start or
a network call, unless `UNMARKED_STUB_EXCEPTIONS` lists it with a reason.

The detector runs here on small synthetic test files, through the real
`tests/conftest.py` loaded as a plugin, never as a full capture.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from openai4s.server import response_capture
from scripts import capture_response_schemas as capture

ROOT = Path(__file__).resolve().parents[1]

#: The known exceptions, pinned. Adding one is a decision made in review, in
#: the same change as the entry in `UNMARKED_STUB_EXCEPTIONS`; an entry added
#: to that list alone fails `test_the_known_exceptions_are_pinned`. A new test
#: that records through a stand-in without the marker fails nothing: the next
#: capture names it in its warning.
PINNED_EXCEPTIONS = {
    "tests/test_attention_view.py::test_get_does_not_spawn_retry_approve_or_harvest",
    "tests/test_compute_task_centre.py::"
    "test_a_confirmed_cancel_clears_the_earlier_unconfirmed_note",
    "tests/test_compute_task_centre.py::"
    "test_a_job_that_ends_during_an_unconfirmed_cancel_is_reported_as_ended",
    "tests/test_compute_task_centre.py::"
    "test_a_job_that_is_lost_from_sight_during_an_unconfirmed_cancel_"
    "is_not_called_ended",
    "tests/test_compute_task_centre.py::"
    "test_cancel_after_restart_still_requires_an_explicit_confirm",
    "tests/test_compute_task_centre.py::"
    "test_confirmed_cancel_writes_cancelled_and_contacts_the_remote",
    "tests/test_compute_task_centre.py::"
    "test_refresh_of_an_owned_terminal_job_returns_the_record_without_a_probe",
    "tests/test_compute_task_centre.py::"
    "test_unreachable_cancel_is_indeterminate_and_does_not_write_cancelled",
    "tests/test_diagnostics_routes.py::"
    "test_status_adds_no_network_subprocess_or_business_writes",
    "tests/test_r1_net_grant_lifecycle.py::"
    "test_a_revoked_grant_refuses_the_next_fetch_from_a_running_kernel",
    "tests/test_r2_network_rule_reach.py::"
    "test_a_request_a_wildcard_rule_approves_is_a_session_grant",
    "tests/test_skill_catalog_readiness_route.py::"
    "test_browsing_the_catalogue_starts_nothing_and_contacts_nobody",
    "tests/test_startup_no_implicit_side_effects.py::"
    "test_an_unconfirmed_post_to_the_example_route_reaches_nothing",
    "tests/test_web_onboarding.py::"
    "test_get_onboarding_spawns_no_process_and_writes_nothing",
}

SYNTHETIC = textwrap.dedent("""
    import socket
    import subprocess
    import urllib.request

    import pytest


    @pytest.fixture
    def recorder(request):
        return request.config._openai4s_recorder[0]


    def test_replaces_a_process_start(recorder, monkeypatch):
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
        recorder.observe("GET", "/agents", 200, {"agents": []})


    def test_replaces_a_lookup_for_a_raw_answer(recorder, monkeypatch):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
        recorder.observe_raw("GET", "/agents", 204, "text/plain", 0)


    @pytest.mark.parametrize("which", ["one", "two words"])
    def test_replaces_a_connect(recorder, monkeypatch, which):
        monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: None)
        recorder.observe("GET", "/projects", 200, {"projects": [which]})


    @pytest.mark.stubbed_backend
    def test_marked(recorder, monkeypatch):
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: None)
        recorder.observe("GET", "/projects", 500, {"error": "stub"})


    def test_restored_before_the_answer(recorder, monkeypatch):
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "run", lambda *a, **k: None)
        recorder.observe("GET", "/agents", 404, {"error": "no such agent"})


    def test_replaces_nothing(recorder):
        recorder.observe("GET", "/agents", 200, {"agents": [], "total": 0})
    """)

#: What the synthetic tests that are not paused hand the recorder, in order.
UNPAUSED_JSON = [
    ("GET", "/agents", 200, {"agents": []}),
    ("GET", "/projects", 200, {"projects": ["one"]}),
    ("GET", "/projects", 200, {"projects": ["two words"]}),
    ("GET", "/agents", 404, {"error": "no such agent"}),
    ("GET", "/agents", 200, {"agents": [], "total": 0}),
]


def _capture_synthetic(tmp_path: Path) -> Path:
    """Run the synthetic file as a capture would, under the real conftest."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_synthetic.py").write_text(SYNTHETIC, encoding="utf-8")
    destination = tmp_path / "out" / "captured.json"
    destination.parent.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "OPENAI4S_CAPTURE"))
    }
    env.update(
        OPENAI4S_CAPTURE_SCHEMAS=str(destination),
        OPENAI4S_DATA_DIR=str(tmp_path / "data"),
        OPENAI4S_SKIP_DOTENV="1",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pyproject.toml"),
            "--rootdir",
            str(suite),
            "-p",
            "tests.conftest",
            "-p",
            "no:cacheprovider",
            # Not the folder every run of this user shares: at its end a run
            # deletes the old ones there, and another suite's is gigabytes.
            "--basetemp",
            str(tmp_path / "inner"),
            "--no-header",
            str(suite / "test_synthetic.py"),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        # Only ends a run that hangs: with the machine busy, it has taken more
        # than two minutes.
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout
    return destination


def test_a_capture_names_each_test_that_records_through_an_unmarked_stand_in(
    tmp_path,
):
    destination = _capture_synthetic(tmp_path)
    findings = capture.read_stub_findings(destination)

    named = {row["test"]: row for row in findings}
    assert set(named) == {
        "test_synthetic.py::test_replaces_a_process_start",
        "test_synthetic.py::test_replaces_a_lookup_for_a_raw_answer",
        "test_synthetic.py::test_replaces_a_connect[one]",
        "test_synthetic.py::test_replaces_a_connect[two words]",
    }
    process = named["test_synthetic.py::test_replaces_a_process_start"]
    # The class is named, not also the `__init__` it took with it.
    assert process["replaced"] == ["subprocess.Popen"]
    assert (process["method"], process["route"], process["status"]) == (
        "GET",
        "/agents",
        200,
    )
    raw = named["test_synthetic.py::test_replaces_a_lookup_for_a_raw_answer"]
    assert raw["replaced"] == ["socket.getaddrinfo"]
    assert raw["status"] == 204
    assert named["test_synthetic.py::test_replaces_a_connect[two words]"][
        "replaced"
    ] == ["socket.socket.connect"]

    # None of them is a known exception, so the capture names all four.
    warning = "\n".join(capture.unmarked_stub_warning(findings))
    for test in named:
        assert f"  {test}\n" in warning
    assert "warning: 4 tests" in warning

    # And what was recorded is what the same answers record with no probe.
    expected = response_capture.Recorder()
    for method, path, code, body in UNPAUSED_JSON:
        expected.observe(method, path, code, body)
    assert json.loads(destination.read_text("utf-8")) == expected.document()


def test_a_known_exception_is_not_named_with_any_of_its_parameters():
    findings = [
        {
            "test": "tests/test_x.py::test_known[a b]",
            "replaced": ["socket.getaddrinfo"],
            "method": "GET",
            "route": "/network/settings",
            "status": 200,
        },
        {
            "test": "tests/test_x.py::test_new",
            "replaced": ["subprocess.run"],
            "method": "POST",
            "route": "/frames/([^/]+)/kernel/restart",
            "status": 200,
        },
        {
            "test": "tests/test_x.py::test_new",
            "replaced": ["subprocess.Popen"],
            "method": "GET",
            "route": "/frames/([^/]+)/kernel",
            "status": 200,
        },
    ]
    known = {"tests/test_x.py::test_known": "it never answers"}

    lines = capture.unmarked_stub_warning(findings, known)
    assert lines[0].startswith("warning: 1 tests")
    assert lines[1:4] == [
        "  tests/test_x.py::test_new",
        "    replaced: subprocess.Popen, subprocess.run",
        "    recorded: GET /frames/([^/]+)/kernel 200; "
        "POST /frames/([^/]+)/kernel/restart 200",
    ]
    assert "test_known" not in "\n".join(lines)
    assert capture.unmarked_stub_warning(findings[:1], known) == []
    # The real list excuses neither of them.
    real = capture.unmarked_stub_warning(findings)
    assert real[0].startswith("warning: 2 tests")
    assert "  tests/test_x.py::test_known[a b]" in real


def test_the_probe_never_changes_what_is_recorded(tmp_path, monkeypatch):
    """Not even when it cannot write its note."""
    plain = response_capture.Recorder()
    probed = response_capture.Recorder()
    unwritable = tmp_path / "no-such-directory" / "captured.json"
    capture.install_stub_probe(probed, unwritable)

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    for recorder in (plain, probed):
        recorder.observe("GET", "/agents", 200, {"agents": [{"id": "a"}]})
        recorder.observe("GET", "/agents", 404, {"error": "no such agent"})
        recorder.observe_raw("GET", "/agents", 204, "text/plain", 0)
        recorder.paused = True
        recorder.observe("GET", "/projects", 200, {"projects": []})
        recorder.paused = False

    assert probed.document() == plain.document()
    assert probed.contracts() == plain.contracts()
    assert probed.counts == plain.counts
    assert not unwritable.parent.exists()


def test_the_capture_warns_and_keeps_its_exit_code(tmp_path, monkeypatch, capsys):
    """A warning, not a gate: stdout and the exit code are the same either way."""

    def capture_with(findings: list[dict]):
        def fake_suite(destination: Path) -> int:
            recorder = response_capture.Recorder()
            recorder.observe("GET", "/agents", 200, {"agents": []})
            response_capture.save_partial(
                recorder, destination, "gw0", worker_count=1, run_id="run"
            )
            if findings:
                capture.stub_findings_path(destination, 4242).write_text(
                    "".join(json.dumps(row) + "\n" for row in findings)
                    + '{"half a line',
                    encoding="utf-8",
                )
            return 0

        monkeypatch.setattr(capture, "_run_suite", fake_suite)
        # `--check` only: the rewrite would replace docs/response-schemas.json.
        monkeypatch.setattr(sys, "argv", ["capture_response_schemas.py", "--check"])
        code = capture.main()
        out, err = capsys.readouterr()
        return code, out, err

    quiet = capture_with([])
    warned = capture_with(
        [
            {
                "test": "tests/test_new_route.py::test_stubbed_answer",
                "replaced": ["subprocess.run"],
                "method": "GET",
                "route": "/agents",
                "status": 200,
            }
        ]
    )

    assert warned[0] == quiet[0]
    assert warned[1] == quiet[1]
    assert "  tests/test_new_route.py::test_stubbed_answer\n" in warned[2]
    assert "stubbed_backend" not in quiet[2]


def test_the_known_exceptions_are_pinned():
    assert set(capture.UNMARKED_STUB_EXCEPTIONS) == PINNED_EXCEPTIONS
    for test, reason in capture.UNMARKED_STUB_EXCEPTIONS.items():
        assert reason.strip(), test
        assert "[" not in test, f"{test}: list the test, not one parameter"


def _marks(node: ast.AST) -> set[str]:
    """Every `pytest.mark.<name>` a decorator list or assignment mentions."""
    return {
        found.attr
        for found in ast.walk(node)
        if isinstance(found, ast.Attribute)
        and isinstance(found.value, ast.Attribute)
        and found.value.attr == "mark"
    }


@pytest.mark.parametrize("test", sorted(PINNED_EXCEPTIONS))
def test_each_known_exception_is_a_test_that_exists_and_is_unmarked(test):
    """A stale entry is removed, not kept to excuse a later test of that name.

    One that carries the marker is paused already and needs no entry; one
    that was renamed or removed would excuse whatever takes its name.
    """
    path, *scope = test.split("::")
    tree = ast.parse((ROOT / path).read_text("utf-8"))
    marks: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in statement.targets
        ):
            marks |= _marks(statement.value)
    body: list[ast.stmt] = tree.body
    found: ast.AST | None = None
    for name in scope:
        found = next(
            (
                node
                for node in body
                if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                and node.name == name
            ),
            None,
        )
        assert found is not None, f"{test}: no such test"
        for decorator in found.decorator_list:
            marks |= _marks(decorator)
        body = found.body if isinstance(found, ast.ClassDef) else []
    assert isinstance(found, ast.FunctionDef), test
    assert "stubbed_backend" not in marks, f"{test} is marked: drop its entry"
