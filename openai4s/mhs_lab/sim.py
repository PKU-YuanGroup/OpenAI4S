"""A market device on the simulator recorded for its package.

``--backend sim`` is the package's real upstream simulator, started by
``python -m mhs sim serve``. That process replaces itself (``os.execvp``) with
``<runtime> run --rm -i``, and the container has no network, so the lab only
accepts it on the MCP surface (a stdio process). SIGTERM lets the client stop
the container and ``--rm`` remove it. Killing the client before Docker's stop
grace, or signalling its process group, leaves the container running.

The lab never builds, downloads, or clones that environment. Install refuses,
in one sentence, until the operator has built it.
"""

from __future__ import annotations

import ctypes
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BACKENDS = ("fake", "sim")
#: Explicit connector env for a sim device. Anything else, including a provider
#: key, is dropped on the way into the connector row.
SIM_ENV_NAMES = (
    "MHS_SIM_RUNTIME",
    "MHS_SIM_HOME",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONFIG",
    "DOCKER_CONTEXT",
)
_PROBE_TIMEOUT_S = 30.0
#: Docker's default ``stop`` grace. ``run --rm`` removes the container only
#: after that stop finishes.
_DOCKER_STOP_GRACE_S = 10.0
#: How long the runtime client may take to exit after SIGTERM. The wait
#: returns as soon as the process is gone.
_RUNTIME_STOP_WAIT_S = _DOCKER_STOP_GRACE_S + 2.0
_CONTAINER_WAIT_S = 5.0
_RUNTIME_LIST_TIMEOUT_S = 5.0
#: A list call that exceeds ``_RUNTIME_LIST_TIMEOUT_S``. Distinct from ``None``,
#: which means the runtime never started. Callers can still read the lines the
#: process wrote before it was killed.
_RUNTIME_TIMEOUT_CODE = 124

_SIM_RECORD_MISSING = (
    "The package has no simulator record; install it with --backend fake, "
    "or choose a package whose market entry has a sim object."
)
_SIM_SURFACE_UNAVAILABLE = (
    "The native surface serves HTTP endpoints the lab starts, and a simulator "
    "container has no network, so --via mhs --backend sim is not available yet; "
    "install it with --via mcp."
)
_SIM_RUNTIME_MISSING = (
    "No container runtime was found; set MHS_SIM_RUNTIME to the runtime "
    "executable, or install docker on PATH."
)


class LabRefused(ValueError):
    """``lab add`` refused a device. ``code`` is the stable API error code."""

    def __init__(self, message: str, code: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def device_backend(device: dict[str, Any]) -> str:
    """``sim`` only when the record says so. A missing key is a pre-change fake device."""
    return "sim" if device.get("backend") == "sim" else "fake"


def require_backend(raw: object) -> str:
    if isinstance(raw, str) and raw in BACKENDS:
        return raw
    raise LabRefused('Pass "fake" or "sim" for backend.', "invalid_backend", 400)


def device_label(device: dict[str, Any]) -> str:
    name = device.get("name")
    if device_backend(device) == "sim":
        return f"{name} (real simulator)"
    return f"{name} (fake backend)"


def device_provenance(device: dict[str, Any]) -> str:
    package = device["package"]
    if device_backend(device) == "sim":
        return (
            f"OpenMHS market package {package} (real upstream simulator in a "
            "container; contract_checked on a simulator, not a hardware "
            "qualification)"
        )
    return f"OpenMHS market package {package} (fake backend)"


def connector_env_for(device: dict[str, Any]) -> dict[str, str]:
    """The install-time env a sim connector may receive. Nothing else."""
    raw = device.get("sim_env")
    if not isinstance(raw, dict):
        return {}
    env: dict[str, str] = {}
    for name in SIM_ENV_NAMES:
        value = raw.get(name)
        if isinstance(value, str) and value.strip():
            env[name] = value
    return env


def require_sim(entry: dict[str, Any], via: str) -> dict[str, str]:
    """Refuse ``--backend sim`` until the recorded environment can actually run.

    Returns the connector env to store on the device: the runtime's absolute
    path, plus the daemon-location variables that were set at install time.
    """
    if not isinstance(entry.get("sim"), dict):
        raise LabRefused(_SIM_RECORD_MISSING, "sim_record_missing")
    if via != "mcp":
        raise LabRefused(_SIM_SURFACE_UNAVAILABLE, "sim_surface_unavailable")
    env = _probe_env()
    if not _sim_command_available(env):
        raise LabRefused(
            _command_missing(_sdk_version(env)),
            "sim_command_missing",
        )
    runtime = find_runtime()
    if runtime is None:
        raise LabRefused(_SIM_RUNTIME_MISSING, "sim_runtime_missing")
    package_id = str(entry["id"])
    if not _environment_ready(env, package_id, _package_dir(package_id)):
        raise LabRefused(_env_not_built(package_id), "sim_env_not_built")
    return _capture_sim_env(runtime)


def find_runtime() -> str | None:
    """Absolute path of ``$MHS_SIM_RUNTIME``, or of ``docker`` when that is unset.

    A set ``MHS_SIM_RUNTIME`` that cannot be resolved is a refusal: the lab does
    not silently substitute ``docker``.
    """
    requested = os.environ.get("MHS_SIM_RUNTIME", "").strip()
    found = shutil.which(requested or "docker")
    if not found:
        return None
    path = Path(found)
    if not path.is_absolute():
        path = Path.cwd() / path
    return str(path.absolute())


def is_sim_serve_command(command: str, state_dir: str) -> bool:
    """True for the ``mhs sim serve`` process of one device, not for ``mhs.mcp``.

    ``mhs.mcp --command "python -m mhs sim serve ... --state-dir <dir>"`` contains
    the same words. Signalling that parent kills the group, including the
    container runtime. The serve process is the one whose own argv is
    ``mhs sim serve``, or the container runtime it became, and whose command
    does not wrap another command.
    """
    if "mhs.mcp" in command or "--command" in command:
        return False
    if not _contains_dir(command, state_dir):
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    if any(
        tokens[index : index + 3] == ["mhs", "sim", "serve"]
        for index in range(max(0, len(tokens) - 2))
    ):
        return True
    # ``mhs sim serve`` replaces itself with the container runtime (``os.execvp``),
    # so the running process is ``<runtime> run ... -v <state dir>:/state ...``: the
    # device's state directory as a mount source is what names it.
    return any(
        token.startswith(state_dir.rstrip("/") + ":")
        or token.startswith("src=" + state_dir.rstrip("/"))
        for token in tokens
    )


def end_sim_containers(devices: list[dict[str, Any]]) -> None:
    """End simulator containers for these devices.

    ``mhs sim serve`` replaces itself with ``<runtime> run --rm -i``, so the
    matched pid is that client. SIGTERM is forwarded into the container and
    the client removes it when the stop finishes. Docker's default stop grace
    is 10s; killing the client sooner leaves the container on the daemon.
    Descendants are not signalled: the container is not a child of the client,
    and a runtime child that has not replaced the server exits when its stdin
    closes. A container the process table cannot see is stopped through the
    runtime. A failure here is not an error: the caller still stops HTTP
    endpoints.
    """
    state_dirs = _sim_state_dirs(devices)
    if not state_dirs:
        return
    rows: list[tuple[int, int, str]] = []
    try:
        rows = _process_table()
    except Exception:  # noqa: BLE001 - a missing process table still stops HTTP
        rows = []
    own = {os.getpid(), os.getppid()}
    serve: list[int] = []
    commands: dict[int, str] = {}
    for pid, _ppid, command in rows:
        if pid in own or pid in serve:
            continue
        if any(is_sim_serve_command(command, state_dir) for state_dir in state_dirs):
            serve.append(pid)
            commands[pid] = command
    descendants = _descendants(rows, set(serve)) if serve else []
    for pid in serve:
        _signal(pid, signal.SIGTERM)
    if serve or descendants:
        _wait_until_dead([*serve, *descendants], _RUNTIME_STOP_WAIT_S)
    for pid in serve:
        # ``docker run --rm`` is the client that removes the container. SIGKILL
        # drops it before that removal. A server that has not exec'd yet is
        # still ``mhs sim serve`` and can be killed once the grace has passed.
        if _alive(pid) and not _is_runtime_client(commands.get(pid, "")):
            _signal(pid, signal.SIGKILL)
    _reap_runtime_containers(devices, state_dirs)
    if serve or descendants:
        _wait_until_dead([*serve, *descendants], _CONTAINER_WAIT_S)


def _is_runtime_client(command: str) -> bool:
    """True when ``command`` is the runtime ``mhs sim serve`` replaced itself with."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    return not any(
        tokens[index : index + 3] == ["mhs", "sim", "serve"]
        for index in range(max(0, len(tokens) - 2))
    )


def _reap_runtime_containers(
    devices: list[dict[str, Any]], state_dirs: list[str]
) -> None:
    """Stop and remove containers still mounted on these state directories.

    The container runs under the daemon, not as a child of ``docker run``, so
    the host process table does not name it once the client is gone. ``stop``
    uses Docker's grace; ``rm -f`` removes one whose client died before
    ``--rm``. A missing runtime, or a runtime that refuses the command, is
    ignored.
    """
    chosen = _runtime_for(devices)
    if chosen is None:
        return
    runtime, env = chosen
    ids = _containers_mounted_at(runtime, env, state_dirs)
    if not ids:
        return
    grace = str(int(_DOCKER_STOP_GRACE_S))
    _run_runtime(
        runtime,
        ["stop", "-t", grace, *ids],
        env,
        timeout=_DOCKER_STOP_GRACE_S + 5.0,
    )
    _run_runtime(runtime, ["rm", "-f", *ids], env, timeout=_RUNTIME_LIST_TIMEOUT_S)


def _runtime_for(devices: list[dict[str, Any]]) -> tuple[str, dict[str, str]] | None:
    """The runtime recorded at install, or ``docker`` when that was not recorded."""
    env = os.environ.copy()
    runtime: str | None = None
    for device in devices:
        if device_backend(device) != "sim":
            continue
        raw = device.get("sim_env")
        if isinstance(raw, dict):
            for name in SIM_ENV_NAMES:
                value = raw.get(name)
                if isinstance(value, str) and value.strip():
                    env[name] = value
            chosen = raw.get("MHS_SIM_RUNTIME")
            if isinstance(chosen, str) and chosen.strip():
                runtime = chosen.strip()
        if runtime is None:
            chosen = device.get("sim_runtime")
            if isinstance(chosen, str) and chosen.strip():
                runtime = chosen.strip()
        if runtime:
            break
    if runtime is None:
        runtime = find_runtime()
    if not runtime:
        return None
    return runtime, env


def _containers_mounted_at(
    runtime: str, env: dict[str, str], state_dirs: list[str]
) -> list[str]:
    """Ids of containers whose bind-mount source is one of ``state_dirs``.

    ``inspect`` of every id exits non-zero when any one id has already gone,
    after it has printed a line for each id that remains. A timeout keeps the
    lines written before the deadline. Ids that produced no line are inspected
    on their own, inside one more list timeout, so one failure cannot drop the
    containers this lab still has to stop.
    """
    listed = _run_runtime(
        runtime, ["ps", "-aq", "--no-trunc"], env, timeout=_RUNTIME_LIST_TIMEOUT_S
    )
    if listed is None or listed.returncode != 0:
        return []
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not ids:
        return []
    wanted = {_dir_key(path) for path in state_dirs}
    inspected = _inspect_mounts(runtime, env, ids, _RUNTIME_LIST_TIMEOUT_S)
    if inspected is None:
        return []
    found, seen = _read_mount_inspect(inspected.stdout or "", wanted)
    if inspected.returncode != _RUNTIME_TIMEOUT_CODE or len(ids) == 1:
        return found
    missing = [ident for ident in ids if ident not in seen]
    if not missing:
        return found
    return _inspect_remaining(runtime, env, missing, wanted, found)


def _inspect_mounts(
    runtime: str, env: dict[str, str], ids: list[str], timeout: float
) -> subprocess.CompletedProcess[str] | None:
    return _run_runtime(
        runtime,
        ["inspect", "--format", "{{.Id}}\t{{json .Mounts}}", *ids],
        env,
        timeout=timeout,
    )


def _read_mount_inspect(stdout: str, wanted: set[str]) -> tuple[list[str], set[str]]:
    """Matching ids, and every id whose mount JSON parsed, from inspect stdout."""
    found: list[str] = []
    seen: set[str] = set()
    for line in stdout.splitlines():
        ident, sep, raw = line.partition("\t")
        ident = ident.strip()
        if not sep or not ident:
            continue
        try:
            mounts = json.loads(raw)
        except ValueError:
            continue
        seen.add(ident)
        if not isinstance(mounts, list):
            continue
        for mount in mounts:
            if not isinstance(mount, dict):
                continue
            source = mount.get("Source")
            if isinstance(source, str) and _dir_key(source) in wanted:
                found.append(ident)
                break
    return found, seen


def _inspect_remaining(
    runtime: str,
    env: dict[str, str],
    missing: list[str],
    wanted: set[str],
    found: list[str],
) -> list[str]:
    """Inspect ids a timed-out combined call never printed.

    The shared deadline is one list timeout, not one timeout per id, so a hung
    runtime cannot stall shutdown for every container on the daemon.
    """
    deadline = time.monotonic() + _RUNTIME_LIST_TIMEOUT_S
    have = set(found)
    for ident in missing:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        inspected = _inspect_mounts(runtime, env, [ident], remaining)
        if inspected is None:
            continue
        # A one-id inspect that hits the deadline still names that container
        # on stdout. Keep the line; the deadline stops the next id.
        extra, _seen = _read_mount_inspect(inspected.stdout or "", wanted)
        for container_id in extra:
            if container_id not in have:
                found.append(container_id)
                have.add(container_id)
    return found


def _dir_key(path: str) -> str:
    candidate = Path(path)
    try:
        candidate = candidate.resolve()
    except OSError:
        candidate = candidate.absolute()
    return str(candidate).rstrip("/")


def _run_runtime(
    runtime: str, args: list[str], env: dict[str, str], *, timeout: float
) -> subprocess.CompletedProcess[str] | None:
    try:
        return (
            subprocess.run(  # noqa: S603 - runtime path recorded at install, fixed args
                [runtime, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
        )
    except subprocess.TimeoutExpired as exc:
        # The combined inspect is killed at the list timeout. The lines it
        # already wrote still name containers this lab has to stop.
        return subprocess.CompletedProcess(
            [runtime, *args],
            _RUNTIME_TIMEOUT_CODE,
            _runtime_output(exc.stdout),
            _runtime_output(exc.stderr),
        )
    except OSError:
        return None


def _runtime_output(data: str | bytes | None) -> str:
    """Text captured before a runtime call timed out. The pipe is still bytes."""
    if not data:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return data


def release_sim_connectors(devices: list[dict[str, Any]]) -> None:
    """Drop a live MCP session after its simulator container has been ended.

    Disconnecting first would ``killpg`` the connector, and the container
    runtime shares that process group.
    """
    try:
        from openai4s.mcp_client import disconnect_if_initialized
    except ImportError:
        return
    for device in devices:
        if device_backend(device) != "sim" or device.get("via") != "mcp":
            continue
        try:
            disconnect_if_initialized(f"mhs-{device['id']}")
        except Exception:  # noqa: BLE001 - stopping the lab still finishes
            continue


def _capture_sim_env(runtime: str) -> dict[str, str]:
    env = {"MHS_SIM_RUNTIME": runtime}
    for name in SIM_ENV_NAMES:
        if name == "MHS_SIM_RUNTIME":
            continue
        value = os.environ.get(name, "").strip()
        if value:
            env[name] = value
    return env


def _command_missing(version: str) -> str:
    return (
        f"This OpenMHS version ({version}) has no mhs sim; use an OpenMHS SDK "
        "that provides it, or install with --backend fake."
    )


def _env_not_built(package: str) -> str:
    return (
        f"The simulator environment for {package} is not built or does not match "
        f"its record; run `python3 -m mhs sim build {package}`."
    )


def _package_dir(package_id: str) -> Path | None:
    from openai4s.mhs_lab.supervisor import drivers_root

    root = drivers_root()
    if root is None:
        return None
    return root / package_id


def _probe_env() -> dict[str, str]:
    """The SDK probe sees the same interpreter path the tests stub, and no provider key."""
    from openai4s.mhs_lab.runtime import child_environment

    env = child_environment()
    entries = [entry for entry in sys.path if entry]
    current = env.get("PYTHONPATH", "")
    parts = [*entries]
    if current:
        parts.append(current)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(parts))
    for name in SIM_ENV_NAMES:
        # ``find_runtime`` resolves ``MHS_SIM_RUNTIME`` for the stored device.
        # The probe still forwards it so ``mhs sim list`` sees the same runtime.
        value = os.environ.get(name, "").strip()
        if value:
            env[name] = value
    return env


def _run_mhs(
    args: list[str], env: dict[str, str]
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(  # noqa: S603 - fixed interpreter, fixed module args
            [sys.executable, "-m", "mhs", *args],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


#: Whether the SDK the lab runs takes ``--artifacts``, per serve mode and probe environment.
_ARTIFACT_SUPPORT: dict[tuple[bool, tuple[tuple[str, str], ...]], bool] = {}


def serve_takes_artifacts(*, sim: bool) -> bool:
    """True when the SDK this lab will run accepts ``--artifacts`` for that serve command.

    ``sim`` asks about ``mhs sim serve``; otherwise about ``mhs serve --stdio``. The
    pinned SDK takes both. An SDK from before that pin has no such option on
    ``mhs sim serve`` and refuses it with ``--stdio`` (its help names ``--mcp`` only),
    and the endpoint would not start, so the lab then serves the device as before.
    Read from the command's own help, once per environment.
    """
    env = _probe_env()
    key = (sim, tuple(sorted(env.items())))
    if key not in _ARTIFACT_SUPPORT:
        completed = _run_mhs(
            ["sim", "serve", "--help"] if sim else ["serve", "--help"], env
        )
        text = (
            completed.stdout
            if completed is not None and completed.returncode == 0
            else ""
        )
        _ARTIFACT_SUPPORT[key] = "--artifacts" in text and (
            sim or "--stdio or --mcp" in text
        )
    return _ARTIFACT_SUPPORT[key]


def _sim_command_available(env: dict[str, str]) -> bool:
    completed = _run_mhs(["sim", "--help"], env)
    return completed is not None and completed.returncode == 0


def _sdk_version(env: dict[str, str]) -> str:
    """Version of the ``mhs`` the probe just ran, from the same ``PYTHONPATH``.

    A subprocess, not ``import mhs`` here: this process may already have loaded
    a different copy.
    """
    try:
        completed = subprocess.run(  # noqa: S603 - fixed interpreter and snippet
            [
                sys.executable,
                "-c",
                "import mhs; print(getattr(mhs, '__version__', '') or 'unknown')",
            ],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if completed.returncode != 0:
        return "unknown"
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else "unknown"


def _environment_ready(
    env: dict[str, str], package_id: str, package_dir: Path | None
) -> bool:
    completed = _run_mhs(["sim", "list", "--json"], env)
    if completed is None or completed.returncode != 0:
        return False
    try:
        rows = json.loads(completed.stdout)
    except ValueError:
        return False
    # ``mhs sim list --json`` prints {"environments": [{"package", "ok", "matches", ...}]}:
    # ``ok`` is the build's verdict, ``matches`` says the build is for the package's current record.
    if isinstance(rows, dict):
        rows = rows.get("environments")
    if not isinstance(rows, list):
        return False
    names = _package_names(package_id, package_dir)
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("ok") is not True or row.get("matches") is not True:
            continue
        if _row_names_package(row.get("package"), names, package_dir):
            return True
    return False


def _package_names(package_id: str, package_dir: Path | None) -> set[str]:
    names = {package_id, package_id.split("/")[-1]}
    if package_dir is None:
        return names
    names.add(str(package_dir))
    names.add(package_dir.name)
    try:
        names.add(str(package_dir.resolve()))
    except OSError:
        pass
    return names


def _row_names_package(
    label: object, names: set[str], package_dir: Path | None
) -> bool:
    if not isinstance(label, str) or not label:
        return False
    if label in names:
        return True
    if package_dir is None:
        return False
    try:
        return Path(label).expanduser().resolve() == package_dir.resolve()
    except OSError:
        return False


def _sim_state_dirs(devices: list[dict[str, Any]]) -> list[str]:
    from openai4s.mhs_lab import lab_dir

    found: list[str] = []
    root = lab_dir() / "state"
    for device in devices:
        if device_backend(device) != "sim" or not device.get("id"):
            continue
        state_dir = root / str(device["id"])
        found.append(str(state_dir))
        try:
            resolved = str(state_dir.resolve())
        except OSError:
            continue
        if resolved not in found:
            found.append(resolved)
    return found


def _contains_dir(command: str, state_dir: str) -> bool:
    start = 0
    while True:
        found = command.find(state_dir, start)
        if found < 0:
            return False
        after = found + len(state_dir)
        # ``:`` ends the directory when it is the source of a container mount
        # (``-v <state dir>:/state``); a longer directory name never matches.
        if after >= len(command) or command[after] in " \t\"':":
            return True
        start = found + 1


def _process_table() -> list[tuple[int, int, str]]:
    """Pid, parent pid, and command line. Empty when no reader works.

    ``ps`` is the portable source. A sandbox or a minimal container can refuse
    that binary while ``/proc`` (Linux) or libproc (macOS) still lists the
    processes the lab itself started. Any failure becomes an empty table so
    stopping the lab still stops its HTTP endpoints.
    """
    rows = _process_table_ps()
    if rows:
        return rows
    rows = _process_table_proc()
    if rows:
        return rows
    try:
        return _process_table_darwin()
    except Exception:  # noqa: BLE001 - a missing libproc is "no table"
        return []


def _process_table_ps() -> list[tuple[int, int, str]]:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed ps invocation, no shell
            ["ps", "-axww", "-o", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    rows: list[tuple[int, int, str]] = []
    for line in completed.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1]), parts[2]))
        except ValueError:
            continue
    return rows


def _process_table_proc() -> list[tuple[int, int, str]]:
    root = Path("/proc")
    if not root.is_dir():
        return []
    rows: list[tuple[int, int, str]] = []
    for entry in root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
            stat = (entry / "stat").read_text(encoding="utf-8")
        except OSError:
            continue
        parts = [part.decode("utf-8", "replace") for part in raw.split(b"\x00") if part]
        if not parts:
            continue
        # ``stat`` is ``pid (comm) state ppid ...`` and ``comm`` may contain spaces.
        marker = stat.rfind(")")
        fields = stat[marker + 2 :].split() if marker >= 0 else []
        if len(fields) < 2:
            continue
        try:
            rows.append((int(entry.name), int(fields[1]), shlex.join(parts)))
        except ValueError:
            continue
    return rows


def _process_table_darwin() -> list[tuple[int, int, str]]:
    if sys.platform != "darwin":
        return []
    import ctypes.util

    library = ctypes.util.find_library("c")
    if not library:
        return []
    libc = ctypes.CDLL(library, use_errno=True)
    needed = int(libc.proc_listpids(1, 0, None, 0))
    if needed <= 0:
        return []
    pid_buf = ctypes.create_string_buffer(needed + 256)
    got = int(libc.proc_listpids(1, 0, pid_buf, ctypes.sizeof(pid_buf)))
    if got <= 0:
        return []
    count = got // ctypes.sizeof(ctypes.c_int)
    raw_pids = ctypes.cast(pid_buf, ctypes.POINTER(ctypes.c_int))
    rows: list[tuple[int, int, str]] = []
    for index in range(count):
        pid = int(raw_pids[index])
        if pid <= 0:
            continue
        ppid = _darwin_ppid(libc, pid)
        command = _darwin_command(libc, pid)
        if ppid is None or not command:
            continue
        rows.append((pid, ppid, command))
    return rows


class _DarwinBsdInfo(ctypes.Structure):
    """``struct proc_bsdinfo`` from xnu's ``proc_info.h`` (136 bytes)."""

    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


def _darwin_ppid(libc: Any, pid: int) -> int | None:
    info = _DarwinBsdInfo()
    size = ctypes.sizeof(info)
    # PROC_PIDTBSDINFO = 3. The call returns 0 unless the buffer is that struct.
    read = int(libc.proc_pidinfo(pid, 3, ctypes.c_uint64(0), ctypes.byref(info), size))
    if read != size:
        return None
    return int(info.pbi_ppid)


def _darwin_command(libc: Any, pid: int) -> str:
    # CTL_KERN=1, KERN_PROCARGS2=49: argc, the executable path, then argv.
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t(0)
    if (
        int(libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0)) != 0
        or not size.value
    ):
        return ""
    buf = ctypes.create_string_buffer(size.value)
    if int(libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0)) != 0:
        return ""
    data = buf.raw[: size.value]
    if len(data) < 4:
        return ""
    nargs = int.from_bytes(data[:4], "little")
    if nargs <= 0 or nargs > 256:
        return ""
    rest = data[4:]
    end = rest.find(b"\x00")
    if end < 0:
        return ""
    rest = rest[end + 1 :].lstrip(b"\x00")
    args: list[str] = []
    for _ in range(nargs):
        end = rest.find(b"\x00")
        if end < 0:
            break
        args.append(rest[:end].decode("utf-8", "replace"))
        rest = rest[end + 1 :]
    if len(args) < 2:
        return ""
    return shlex.join(args)


def _descendants(rows: list[tuple[int, int, str]], roots: set[int]) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, ppid, _command in rows:
        children.setdefault(ppid, []).append(pid)
    found: list[int] = []
    stack = list(roots)
    seen = set(roots)
    while stack:
        parent = stack.pop()
        for child in children.get(parent, []):
            if child in seen:
                continue
            seen.add(child)
            found.append(child)
            stack.append(child)
    return found


def _signal(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except OSError:
        pass


def _alive(pid: int) -> bool:
    """False once the process has exited, including a zombie nobody has reaped.

    ``kill(pid, 0)`` still succeeds for a zombie. The runtime client becomes
    one as soon as it finishes ``--rm``, and the stop wait must not sit out
    the whole grace after that.
    """
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return not _is_zombie(pid)


def _is_zombie(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    try:
        text = stat.read_text(encoding="utf-8")
    except OSError:
        text = ""
    if text:
        marker = text.rfind(")")
        return marker >= 0 and marker + 2 < len(text) and text[marker + 2] == "Z"
    if sys.platform != "darwin":
        return False
    try:
        completed = subprocess.run(  # noqa: S603 - fixed ps invocation, one pid
            ["ps", "-o", "state=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.stdout.strip().startswith("Z")


def _wait_until_dead(pids: list[int], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_alive(pid) for pid in pids):
            return
        time.sleep(0.05)
