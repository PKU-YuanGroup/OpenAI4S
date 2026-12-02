"""G-80: LLVM OpenMP must not warn into every sandboxed Cell and Rscript.

libomp registers itself in ``/tmp/__KMP_REGISTERED_LIB_<pid>`` on macOS (it
has no ``/dev/shm`` there and ignores ``TMPDIR``). The kernel's Seatbelt write
deny refused that file, so every Cell that loaded libomp -- and every
``Rscript`` a Cell ran through ``host.bash`` -- printed
``OMP: Warning #179: Function Can't set size of /tmp file failed``.
"""

from __future__ import annotations

import ctypes.util
import glob
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s.security.sandbox import (
    KernelReadIsolation,
    SandboxUnavailableError,
    build_seatbelt_profile,
    create_kernel_sandbox,
)

_ALLOWANCE = (
    "(allow file-write* "
    '(regex #"^/private/tmp/__KMP_REGISTERED_LIB_[0-9]+(_[0-9]+)?$"))'
)


def test_the_single_user_profile_allows_exactly_the_openmp_registration_file(
    tmp_path,
):
    profile = build_seatbelt_profile(tmp_path / "ws", tmp_path / "tmp")

    lines = profile.splitlines()
    assert _ALLOWANCE in lines
    # After the write deny, or the deny would win (SBPL is last-match-wins).
    assert lines.index(_ALLOWANCE) > lines.index("(deny file-write*)")
    # Never the directory itself.
    for blanket in ('(subpath "/tmp")', '(subpath "/private/tmp")'):
        assert blanket not in profile


def test_a_team_profile_does_not_gain_a_write_into_the_shared_temp(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / "member"
    workspace.mkdir(parents=True)

    profile = build_seatbelt_profile(
        workspace,
        tmp_path / "tmp",
        read_isolation=KernelReadIsolation(roots=(str(root),)),
    )

    assert "__KMP_REGISTERED_LIB_" not in profile


def _llvm_openmp_with_tmp_fallback() -> str | None:
    """A libomp whose registration falls back to /tmp (LLVM 17 and later)."""

    candidates = [
        "/opt/homebrew/opt/libomp/lib/libomp.dylib",
        "/usr/local/opt/libomp/lib/libomp.dylib",
        *sorted(glob.glob("/usr/lib/llvm-*/lib/libomp.so*")),
        *sorted(glob.glob("/usr/lib/*-linux-gnu/libomp.so*")),
    ]
    found = ctypes.util.find_library("omp")
    if found:
        candidates.append(found)
    for candidate in candidates:
        path = Path(candidate)
        try:
            if path.is_file() and b"set size of /tmp file" in path.read_bytes():
                return str(path)
        except OSError:
            continue
    return None


def test_libomp_starts_silently_in_a_real_enforced_kernel_sandbox(tmp_path):
    library = _llvm_openmp_with_tmp_fallback()
    if library is None:
        pytest.skip("no LLVM libomp with the /tmp registration fallback here")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        sandbox = create_kernel_sandbox(workspace, mode="enforce")
    except SandboxUnavailableError as exc:
        pytest.skip(f"no real OS sandbox here: {exc}")
    code = (
        "import ctypes\n"
        f"lib = ctypes.CDLL({library!r})\n"
        "print('threads', lib.omp_get_max_threads())\n"
    )
    try:
        env = sandbox.apply_environment(
            {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}
        )
        completed = subprocess.run(
            sandbox.wrap_command([sys.executable, "-c", code]),
            env=env,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        sandbox.close()

    assert completed.returncode == 0, completed.stderr
    assert "threads" in completed.stdout
    assert "OMP: Warning" not in completed.stderr, completed.stderr
