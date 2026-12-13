"""No local process is sandboxed in a data directory's credential tree.

`_default_secret_read_denials` builds the read denies both sandbox builders
use (Seatbelt rules, bubblewrap masks). It leaves out any entry that is or
contains the kernel's workspace, so a local kernel started with its
workspace below `<data>/cluster-workspaces` (or `<data>/shares`) lost the
deny on the whole tree and could read every other allocation's credential
file or every share's relay token. The known way there (a local fallback
started inside `cluster-workspaces`) was closed in the gateway; this makes
the sandbox fail closed for any other: `KernelSandbox.wrap_command`, which
every local worker, R kernel, dynamic tool and preinstall goes through,
refuses such a workspace with `SandboxConfigurationError`. Building the
sandbox still succeeds, because the daemon builds one for every *remote*
cluster kernel too, with the workload's directory (inside
`cluster-workspaces`) as its workspace, and never wraps a process with it.
A workspace that is one of the account's own ambient credential paths
(`~/.ssh`) keeps its old carve-out.

Oracle: for every instance credential entry of the configured and the
default data directory, a workspace that is the entry or lies below it is
refused at wrap time on both backends; a workspace beside them is wrapped,
with every entry in the Seatbelt profile and as a bubblewrap mask.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.kernel.manager import Kernel
from openai4s.security import sandbox
from openai4s.security.sandbox import SandboxConfigurationError

_BACKENDS = {"darwin": "/usr/bin/sandbox-exec", "linux": "/usr/bin/bwrap"}


@pytest.fixture
def layout(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    home, data = base / "home", base / "data"
    for tree in ("cluster-workspaces", "shares"):
        for instance in (data, home / ".openai4s"):
            (instance / tree / "alloc-2").mkdir(parents=True)
            (instance / tree / "alloc-2" / "credential").write_text("secret")
    system_temp = base / "system-temp"
    system_temp.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data))
    monkeypatch.setattr(tempfile, "tempdir", str(system_temp))
    monkeypatch.setattr(sandbox.wsl, "is_wsl", lambda: False)
    return base, home, data


def _passing_runner(command, **kwargs):
    checks = {
        "network_blocked": True,
        "outside_write_blocked": True,
        "temp_write": True,
        "workspace_write": True,
    }
    return SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"ok": True, "checks": checks}) + "\n",
        stderr="",
    )


def _sandbox(workspace: Path, platform_name: str) -> sandbox.KernelSandbox:
    built = sandbox.create_kernel_sandbox(
        workspace,
        mode="auto",
        platform_name=platform_name,
        which=lambda name: _BACKENDS[platform_name],
        runner=_passing_runner,
    )
    assert built.status.enforced is True
    return built


@pytest.mark.parametrize("platform_name", sorted(_BACKENDS))
def test_repro_a_workspace_inside_cluster_workspaces_is_never_wrapped(
    layout, platform_name
):
    _base, _home, data = layout
    mine = data / "cluster-workspaces" / "alloc-1" / "ws"
    mine.mkdir(parents=True)

    built = _sandbox(mine, platform_name)
    try:
        with pytest.raises(SandboxConfigurationError, match="credential"):
            built.wrap_command(["/bin/cat", str(data / "cluster-workspaces")])
    finally:
        built.close()


def _instance_entries(instance: Path) -> list[tuple[str, str]]:
    return [
        (kind, str(Path(path).resolve()))
        for kind, path in sandbox._instance_secret_entries(instance)
    ]


def test_sweep_every_instance_entry_at_every_depth_on_both_backends(layout):
    """2 instances x 6 entries: {the entry, a child, a grandchild} for each of
    the 2 subtree entries, {the entry} for each of the 4 file entries (20
    workspaces) x 2 backends (40 sandboxes)."""

    _base, home, data = layout
    runs = 0
    for instance in (data, home / ".openai4s"):
        for kind, path in _instance_entries(instance):
            depths = [Path(path)]
            if kind == "subpath":
                depths += [Path(path) / "alloc-1", Path(path) / "alloc-1" / "ws"]
            for workspace in depths:
                workspace.mkdir(parents=True, exist_ok=True)
                assert sandbox._credential_location_holding(workspace) == path
                for platform_name in _BACKENDS:
                    built = _sandbox(workspace, platform_name)
                    try:
                        with pytest.raises(SandboxConfigurationError):
                            built.wrap_command(["/bin/true"])
                    finally:
                        built.close()
                    runs += 1
                if workspace != Path(path):
                    workspace.rmdir()
            if kind != "subpath":
                Path(path).rmdir()
    assert runs == 40, runs


def test_a_workspace_reached_through_a_link_is_refused_too(layout):
    base, _home, data = layout
    (data / "cluster-workspaces" / "alloc-1").mkdir()
    link = base / "elsewhere"
    link.symlink_to(data / "cluster-workspaces" / "alloc-1", target_is_directory=True)

    holding = sandbox._credential_location_holding(link)
    assert holding == str((data / "cluster-workspaces").resolve())
    built = _sandbox(link, "linux")
    try:
        with pytest.raises(SandboxConfigurationError):
            built.wrap_command(["/bin/true"])
    finally:
        built.close()


@pytest.mark.parametrize("platform_name", sorted(_BACKENDS))
def test_a_workspace_beside_the_trees_is_wrapped_with_every_deny(layout, platform_name):
    base, home, data = layout
    workspace = base / "ws"
    workspace.mkdir()

    assert sandbox._credential_location_holding(workspace) is None
    built = _sandbox(workspace, platform_name)
    try:
        argv = built.wrap_command(["/bin/true"])
    finally:
        built.close()

    entries = sandbox._default_secret_read_denials(workspace)
    temp = base / "tmp"
    profile = sandbox.build_seatbelt_profile(workspace, temp, deny_read=entries)
    for instance in (data, home / ".openai4s"):
        for kind, path in _instance_entries(instance):
            assert (kind, path) in entries, (kind, path)
            rule = f"(deny file-read* ({kind} {sandbox._seatbelt_string(path)}))"
            assert rule in profile
            if platform_name == "darwin":
                assert any(rule in part for part in argv), rule
        if platform_name == "linux":
            for tree in ("cluster-workspaces", "shares"):
                pair = ["--tmpfs", str((instance / tree).resolve())]
                assert any(argv[i : i + 2] == pair for i in range(len(argv))), pair


def test_an_ambient_credential_workspace_keeps_its_old_carve_out(layout):
    _base, home, _data = layout
    ssh = home / ".ssh"
    ssh.mkdir()

    entries = sandbox._default_secret_read_denials(ssh)

    assert sandbox._credential_location_holding(ssh) is None
    assert all(path != str(ssh.resolve()) for _kind, path in entries)
    assert ("subpath", str((home / ".openai4s" / "shares").resolve())) in entries


def test_a_local_kernel_there_is_refused_and_a_remote_one_is_built(layout):
    _base, _home, data = layout
    mine = data / "cluster-workspaces" / "alloc-1"
    mine.mkdir()

    local = _sandbox(mine, "linux")
    with pytest.raises(SandboxConfigurationError):
        Kernel(cwd=str(mine), sandbox=local)
    assert not os.path.exists(local.status.temp_dir)

    remote_sandbox = _sandbox(mine, "linux")
    transport = SimpleNamespace(stderr_tail=None, process=None)
    try:
        remote = Kernel(
            cwd=str(mine),
            argv=["remote-worker"],
            sandbox=remote_sandbox,
            transport_factory=lambda: transport,
        )
        assert remote._transport is transport
    finally:
        remote_sandbox.close()
