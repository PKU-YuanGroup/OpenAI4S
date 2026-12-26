"""What a Cell can and cannot do on this machine, in the words the model reads.

The OS sandbox (``openai4s.security.sandbox``) enforces the limits; this is
the paragraph that tells the model about them before it runs into them. Left
untold, a model that needed a missing R package spent a session running
``install.packages`` into a read-only environment, creating library
directories under ``$HOME``, reading ``~/.condarc`` and scanning local ports
for a proxy -- every attempt refused by the sandbox, none by anything the
model could read.

It reads the configuration the sandbox reads, looks for the sandbox
executable on PATH, and takes the last self-test this process has seen. It
starts no worker, runs no self-test and opens no socket, so it can be composed
into a system prompt on every session start. The measured posture of the
worker that actually runs a Cell can still be weaker (``auto`` degrades when
the self-test fails), which is why the text says what the sandbox does where
it is in force.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_SANDBOX_ENV = "OPENAI4S_KERNEL_SANDBOX"
_RAW_NETWORK_ENV = "OPENAI4S_KERNEL_ALLOW_RAW_NETWORK"
#: What the prompt calls each sandbox backend.
_BACKEND_LABELS = {"seatbelt": "macOS Seatbelt", "bubblewrap": "bubblewrap"}


def expected_posture(
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    isolated: bool | None = None,
) -> dict[str, Any]:
    """The sandbox a new Kernel gets here, read the way the Kernel reads it.

    ``mode`` (``invalid`` for settings no Kernel starts with), ``backend``,
    ``raw_network``, ``isolated`` (a team Kernel, which never runs without its
    sandbox; the server's team mode unless the caller knows better) and
    ``self_test_passed``: what this process last saw the backend's self-test
    find, ``None`` before there was one. After a failure ``backend`` is
    ``None``, as on a machine without the tool, because the next Kernel gets no
    sandbox either.
    """

    from openai4s.security import sandbox
    from openai4s.security.egress_proxy import team_mode

    posture: dict[str, Any] = {
        "mode": "invalid",
        "backend": None,
        "raw_network": False,
        "isolated": team_mode() if isolated is None else isolated,
        "self_test_passed": None,
    }
    try:
        mode = sandbox._sandbox_mode(None)
        raw_network = sandbox._raw_network_allowed()
    except sandbox.SandboxConfigurationError:
        return posture
    posture.update(mode=mode, raw_network=raw_network)
    if mode == "off":
        return posture
    backend, executable, _detail = sandbox._detect_backend(
        platform_name=platform or sys.platform, which=which
    )
    if backend and executable:
        passed = sandbox.last_self_test(
            backend,
            executable,
            allow_network=raw_network,
            isolated=posture["isolated"],
        )
        posture["self_test_passed"] = passed
        if passed is not False:
            posture["backend"] = _BACKEND_LABELS[backend]
    return posture


def _home_relative(path: str | os.PathLike[str] | None) -> str | None:
    """A path with the home directory written as ``~``; the model needs which
    interpreter, not whose account it lives in."""

    if not path:
        return None
    text = str(path)
    home = str(Path.home())
    if home and home != "/" and (text == home or text.startswith(home + os.sep)):
        return "~" + text[len(home) :]
    return text


def _interpreters(python_env_name: str | None, r_env_name: str | None) -> list[str]:
    lines: list[str] = []
    try:
        from openai4s.kernel.environments import get_environment
        from openai4s.kernel.r_kernel import resolve_r_interpreter
    except Exception:  # noqa: BLE001 - interpreter discovery is advisory
        return lines
    try:
        python_env = get_environment(python_env_name) if python_env_name else None
        python = (python_env.interpreter if python_env is not None else None) or (
            sys.executable
        )
        label = python_env.name if python_env is not None else "base"
        lines.append(
            f"```python cells run on {_home_relative(python)} (environment "
            f"'{label}')."
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        r_env = get_environment(r_env_name) if r_env_name else None
        rscript = resolve_r_interpreter(r_env)
        on_path = shutil.which("Rscript")
        if rscript:
            line = f"```r cells run on {_home_relative(rscript)}"
            if on_path and Path(on_path).resolve() != Path(rscript).resolve():
                line += (
                    f"; a different R is on PATH at {_home_relative(on_path)} "
                    "(its packages are not the R kernel's)"
                )
            lines.append(line + ".")
        elif on_path:
            lines.append(f"Rscript on PATH: {_home_relative(on_path)}.")
        else:
            lines.append("No R interpreter was found; ```r cells cannot run.")
    except Exception:  # noqa: BLE001
        pass
    return lines


def cell_network(posture: Mapping[str, Any]) -> tuple[str, str]:
    """G-76: the network a new Kernel's Cells are expected to have, and why.

    The ``state`` and ``reason`` of ``egress_proxy.expected_cell_network``, for
    both network passages of the system prompt.
    """

    try:
        from openai4s.security.egress_proxy import expected_cell_network

        answer = expected_cell_network(posture)
        return answer["state"], answer["reason"]
    except Exception:  # noqa: BLE001 - a prompt passage must not stop a turn
        return "none" if posture.get("backend") else "open", ""


#: Why no Cell is expected to run, by ``expected_cell_network``'s reason.
_NO_CELLS_BECAUSE = {
    "sandbox_setting_invalid": (
        f"{_SANDBOX_ENV} or {_RAW_NETWORK_ENV} has a value the kernel does not "
        "recognise, so it does not start"
    ),
    "sandbox_unavailable": (
        "kernels must run inside an OS sandbox here, and no working one is "
        "available, so they do not start"
    ),
    "allowlist_needs_sandbox": (
        "the outbound allowlist is set to Allowlist only, and then a Cell runs "
        "only inside an OS sandbox that is proven to block direct network"
    ),
    "platform_unsupported": "kernels do not run on this operating system",
}


def kernel_constraints_note(
    *,
    python_env_name: str | None = None,
    r_env_name: str | None = None,
    posture: dict[str, Any] | None = None,
) -> str:
    """The "Kernel environment" paragraph of the system prompt."""

    posture = posture if posture is not None else expected_posture()
    native_tools = "web_search, web_fetch, web_download and science_search"
    host_tools = (
        f"{native_tools} "
        "(host.web_search / host.web_fetch / host.web_download / host.science "
        "in a python cell)"
    )
    sandboxed = posture["backend"] is not None and posture["mode"] != "off"
    state, why = cell_network(posture)
    if state == "no_cells":
        network = (
            "- Network: Cells and host.bash are expected to be refused under "
            f"this server's current settings: {_NO_CELLS_BECAUSE[why]}. If one "
            "is refused, do not retry it or look for a way around it; tell the "
            "user what has to change. The native tools need no Cell: "
            f"{native_tools}."
        )
    elif state == "proxy":
        # G-76: raw network blocked, allowlisted HTTP(S) through the Host
        # egress proxy (Seatbelt directly, bubblewrap through its bridge;
        # single-user, not WSL, egress mode not off).
        network = (
            f"- Network: Cells and host.bash run inside the OS sandbox "
            f"({posture['backend']}) with raw network blocked. HTTP(S) on ports "
            "80/443 to allowlisted hosts goes through the kernel's egress proxy "
            "(HTTP_PROXY/HTTPS_PROXY are set, so requests, urllib, pip, curl, "
            "git and R's download.file use it): the categories switched on in "
            "Settings -> Network and the domains the user approved. In ask mode "
            "a request to any other host waits while the user is asked on an "
            "approval card; refused, unanswered or unattended (and in allowlist "
            "mode) it gets HTTP 403 from the proxy, which requests shows as a "
            "ProxyError, and a [Network] line after the cell names the host and "
            "why: call request_network_access with the domain and a reason "
            "instead of retrying, and do not unset the proxy variables or look "
            "for another route. An approval covers the Host tools and a cell's "
            "HTTP(S) through the proxy until the daemon restarts. The Host tools "
            f"stay the visible way to read the web: {host_tools}."
        )
    elif state == "none":
        network = (
            f"- Network: Cells and host.bash run inside the OS sandbox "
            f"({posture['backend']}) with direct network blocked. requests, "
            "urllib, curl, wget, git clone, pip install and install.packages() "
            "from the internet fail with a connection error; that is policy, "
            "not an outage, so do not retry them or look for a proxy. Reach "
            f"the network only through the Host tools: {host_tools}."
        )
    else:
        reason = (
            "OPENAI4S_KERNEL_ALLOW_RAW_NETWORK is set"
            if posture["raw_network"]
            else "this deployment runs Cells without an OS sandbox"
        )
        network = (
            f"- Network: direct network from Cells may work here ({reason}), "
            "but use the Host tools for anything external -- they are "
            f"audited and visible to the user: {host_tools}."
        )
    packages = (
        "- Packages: do not install into an existing environment (pip, conda "
        "or mamba install, install.packages(), an R library directory under "
        "$HOME). "
        + ("The kernel cannot write there, and " if sandboxed else "")
        + "other sessions run in the same environments. If a package is "
        'missing, call host.env.list(["pkg"]): switch to the built-in '
        'environment it recommends with host.env.use("<name>"), or request the '
        "install with env_setup / host.env.create (the user approves each "
        "install). An environment listed with builtin=false is the user's own: "
        "switch into it only if the user named it."
    )
    files = (
        "- Files: Cells can write only the session workspace (the current "
        "directory) and a private temporary directory; $HOME, the "
        "environments and every other path are read-only."
        if sandboxed
        else "- Files: keep data and outputs in the session workspace (the "
        "current directory); do not write elsewhere on this machine."
    )
    lines = [
        "Kernel environment (the limits Cells and host.bash run under here):",
        network,
        packages,
        files,
    ]
    interpreters = _interpreters(python_env_name, r_env_name)
    if interpreters:
        lines.append("- Interpreters: " + " ".join(interpreters))
    lines.append(
        "- If one of these limits blocks the task, say so and ask the user. Do "
        "not probe the machine for a way around it (reading ~/.condarc or "
        "pip.conf, scanning local ports, `which -a`, `conda info`)."
    )
    return "\n".join(lines)


__all__ = ["cell_network", "expected_posture", "kernel_constraints_note"]
