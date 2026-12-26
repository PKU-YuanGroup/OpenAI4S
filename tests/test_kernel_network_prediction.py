"""What a new kernel is expected to reach, held against what a kernel does.

Settings -> Diagnostics and the system prompt say what the Cells of a kernel
nobody has started yet will reach (``egress_proxy.expected_cell_network``).
They start nothing to find out, so an answer can be wrong without anything
failing: it said "through the proxy" for a kernel that then ran with no
sandbox and dialled out directly, and "directly" for kernels that never
started. Here the other side runs too -- the kernel's own start and its own
admission of a Cell, under the same settings -- and the two have to agree.
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess
import warnings
from types import SimpleNamespace

import pytest

from openai4s import egress
from openai4s.kernel.constraints import expected_posture
from openai4s.security import egress_proxy as ep
from openai4s.security import sandbox, wsl
from openai4s.security.sandbox import (
    KernelReadIsolation,
    SandboxConfigurationError,
    SandboxUnavailableError,
    create_kernel_sandbox,
)

_SETTINGS = (
    "OPENAI4S_KERNEL_SANDBOX",
    "OPENAI4S_KERNEL_ALLOW_RAW_NETWORK",
    "OPENAI4S_EGRESS",
    "OPENAI4S_ALLOW_NETWORK",
    "OPENAI4S_TEAM_MODE",
)


@pytest.fixture(autouse=True)
def _a_process_that_has_started_no_kernel(monkeypatch):
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(egress, "stored_egress_mode", lambda: None)
    monkeypatch.setattr(sandbox, "_failed_self_tests", {})
    monkeypatch.setattr(sandbox, "_warned_details", set())


def _settled(answer) -> bool:
    """Whether the answer no longer hangs on a self-test nobody has run yet."""

    return answer["if_self_test_fails"] == answer["state"]


# --------------------------------------------------------------------------- #
#  Real kernels: the four settings the page got wrong, and two it had right
# --------------------------------------------------------------------------- #


def _what_a_real_kernel_reaches(workspace) -> str:
    from openai4s.kernel.manager import Kernel

    try:
        kernel = Kernel(cwd=str(workspace))
    except (SandboxConfigurationError, SandboxUnavailableError):
        return "no_cells"
    try:
        result = kernel.execute("print('ran')")
        status = dict(kernel.sandbox_status)
    except egress.EgressBoundaryUnavailable:
        return "no_cells"
    finally:
        kernel.shutdown()
    assert (result.get("stdout") or "").strip() == "ran", result
    if status["network_policy"] != "blocked":
        return "open"
    if status["egress_proxy"] == "unavailable":
        pytest.skip("the egress proxy did not start here: " + status["detail"])
    return "proxy" if status["egress_proxy"] == "on" else "none"


@pytest.mark.parametrize(
    "settings, tool",
    [
        pytest.param({}, "as installed", id="the defaults"),
        pytest.param(
            {"OPENAI4S_KERNEL_SANDBOX": "off"}, "as installed", id="sandbox off"
        ),
        pytest.param(
            {"OPENAI4S_KERNEL_SANDBOX": "enforce"}, "missing", id="required, no tool"
        ),
        pytest.param(
            {"OPENAI4S_KERNEL_SANDBOX": "strict"},
            "as installed",
            id="a mode it does not know",
        ),
        pytest.param({}, "broken", id="a tool that fails its self-test"),
        pytest.param(
            {"OPENAI4S_EGRESS": "allowlist", "OPENAI4S_KERNEL_SANDBOX": "off"},
            "as installed",
            id="allowlist, sandbox off",
        ),
    ],
)
def test_a_real_kernel_does_what_was_expected_of_it(
    tmp_path, monkeypatch, settings, tool
):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    tools = tmp_path / "tools"
    tools.mkdir()
    if tool == "missing":
        monkeypatch.setenv("PATH", str(tools))
    elif tool == "broken":
        for name in ("sandbox-exec", "bwrap"):
            (tools / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            (tools / name).chmod(0o755)
        monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    before = ep.expected_cell_network()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        reached = _what_a_real_kernel_reaches(workspace)

    # Before any kernel ran, the answer may still hang on the self-test, and
    # then it has to say what happens when that fails.
    assert reached == before["state"] or (
        not _settled(before) and reached == before["if_self_test_fails"]
    ), (reached, before)
    # Once this process has seen one, it is what the next kernel will do.
    after = ep.expected_cell_network()
    assert after["state"] == reached and _settled(after), (reached, after)


# --------------------------------------------------------------------------- #
#  Every combination of the settings, through the kernel's own decisions
# --------------------------------------------------------------------------- #

_HOSTS = {
    "macOS": ("darwin", False),
    "Linux": ("linux", False),
    "WSL": ("linux", True),
}
#: What the sandbox tool does: it is not installed, it works, it fails in a way
#: the process remembers (no kernel tries it again), or in a way it does not.
_TOOLS = ("missing", "works", "refused by the system", "broken")

#: The kernel's own words for a blocked network without a proxy, by reason.
_WORDS_FOR_NO_PROXY = {
    "egress mode is off": "egress_off",
    "networking is disabled": "network_disabled",
    "team mode: ": "team_mode",
    "WSL: ": "wsl_no_bridge",
}


class _Lease:
    port = 4242
    token = "tok"
    url = "http://openai4s:tok@127.0.0.1:4242"

    def unix_socket(self):
        return "/run/openai4s-egress-test/proxy.sock"

    def close(self):
        pass


def _self_test(tool):
    """``subprocess.run`` as the sandbox self-test sees it with that tool."""

    checks = dict.fromkeys(
        (
            "workspace_write",
            "temp_write",
            "outside_write_blocked",
            "network_blocked",
            "wsl_private_pid",
            "wsl_interop_hidden",
            "wsl_vsock_denied",
            "sibling_read_blocked",
            "sibling_symlink_read_blocked",
            "sibling_hardlink_read_blocked",
            "allowed_roots_readable",
            "proxy_answered",
            "other_loopback_port_blocked",
            "external_tcp_blocked",
        ),
        True,
    )

    def run(command, **_kwargs):
        if tool == "works":
            answer = json.dumps({"ok": True, "checks": checks})
            return SimpleNamespace(returncode=0, stdout=answer, stderr="")
        words = "Operation not permitted" if tool == "refused by the system" else ""
        return SimpleNamespace(returncode=1, stdout="", stderr=words)

    return run


def _what_the_kernel_decides(workspace, *, platform, which, team) -> tuple[str, str]:
    """Start the sandbox as ``Kernel`` does and admit a Cell as ``execute`` does."""

    isolation = KernelReadIsolation((workspace.parent,)) if team else None
    try:
        boundary = create_kernel_sandbox(
            workspace,
            platform_name=platform,
            which=which,
            read_isolation=isolation,
            egress_proxy=True,
            egress_lease_factory=lambda **_kwargs: _Lease(),
        )
    except SandboxConfigurationError:
        return "no_cells", "sandbox_setting_invalid"
    except SandboxUnavailableError:
        return "no_cells", "sandbox_unavailable"
    try:
        status = boundary.status
        if egress.cell_admission_refusal(status) is not None:
            return "no_cells", "allowlist_needs_sandbox"
        if status.network_policy != "blocked":
            return "open", "raw_network_or_no_sandbox"
        if status.egress_proxy == "on":
            return (
                "proxy",
                {
                    "seatbelt": "seatbelt_loopback_proxy",
                    "bubblewrap": "bubblewrap_unix_socket_bridge",
                }[status.backend],
            )
        reasons = [
            reason
            for words, reason in _WORDS_FOR_NO_PROXY.items()
            if words in status.detail
        ]
        assert len(reasons) == 1, status
        return "none", reasons[0]
    finally:
        boundary.close()


@pytest.mark.parametrize("egress_mode", ["ask", "allowlist", "off"])
@pytest.mark.parametrize("mode", [None, "auto", "enforce", "off", "strict"])
def test_every_setting_gives_the_answer_the_kernel_gives(
    tmp_path, monkeypatch, mode, egress_mode
):
    workspace = tmp_path / "data" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("OPENAI4S_EGRESS", egress_mode)
    if mode is not None:
        monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", mode)

    wrong = []
    for raw, networking, team, host, tool in itertools.product(
        (None, "1", "maybe"), (None, "0"), (False, True), _HOSTS, _TOOLS
    ):
        platform, on_wsl = _HOSTS[host]

        def which(name, _tool=tool):
            return None if _tool == "missing" else f"/usr/bin/{name}"

        with monkeypatch.context() as here:
            for name, value in (
                ("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raw),
                ("OPENAI4S_ALLOW_NETWORK", networking),
                ("OPENAI4S_TEAM_MODE", "1" if team else None),
            ):
                if value is not None:
                    here.setenv(name, value)
            here.setattr(wsl, "is_wsl", lambda _on=on_wsl: _on)
            # Built for the machine's own ABI, which this one need not be.
            here.setattr(wsl, "socket_filter", lambda: b"")
            here.setattr(sandbox, "_failed_self_tests", {})
            here.setattr(sandbox, "_self_test_outcomes", {})
            here.setattr(sandbox.subprocess, "run", _self_test(tool))

            def predicted():
                return ep.expected_cell_network(
                    expected_posture(platform=platform, which=which)
                )

            before = predicted()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                state, reason = _what_the_kernel_decides(
                    workspace, platform=platform, which=which, team=team
                )
            after = predicted()

        first = before["state"]
        if tool in ("refused by the system", "broken"):
            first = before["if_self_test_fails"]
        settled = (after["state"], after["reason"])
        if first != state or settled != (state, reason) or not _settled(after):
            case = (raw, networking, team, host, tool)
            wrong.append((case, before, (state, reason), after))
    assert not wrong, f"{len(wrong)} settings, first: {wrong[0]}, last: {wrong[-1]}"


# --------------------------------------------------------------------------- #
#  Where the answer comes from
# --------------------------------------------------------------------------- #


def test_asking_runs_no_tool_and_opens_no_socket(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("the expected network ran something to find out")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    for platform in ("darwin", "linux"):
        posture = expected_posture(platform=platform, which=lambda name: f"/bin/{name}")
        assert ep.expected_cell_network(posture)["state"] == "proxy"


def test_only_a_self_test_a_kernel_would_run_settles_the_answer(tmp_path):
    """A runner a test or a caller injects says nothing about this machine."""

    def which(name):
        return f"/usr/bin/{name}"

    boundary = create_kernel_sandbox(
        tmp_path, platform_name="darwin", which=which, runner=_self_test("works")
    )
    boundary.close()
    expected = ep.expected_cell_network(
        expected_posture(platform="darwin", which=which)
    )
    assert expected == {
        "state": "proxy",
        "reason": "seatbelt_loopback_proxy",
        "if_self_test_fails": "open",
    }


def test_a_platform_no_kernel_runs_on_is_not_called_open(monkeypatch):
    from openai4s import platform_support

    monkeypatch.setattr(platform_support, "sys", SimpleNamespace(platform="win32"))
    with pytest.raises(platform_support.UnsupportedPlatform):
        platform_support.require_supported()
    expected = ep.expected_cell_network(expected_posture(platform="win32"))
    assert (expected["state"], expected["reason"]) == (
        "no_cells",
        "platform_unsupported",
    )
