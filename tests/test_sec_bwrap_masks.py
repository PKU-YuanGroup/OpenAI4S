"""A bubblewrap Cell cannot read a credential folder that appears after it started.

bubblewrap hides a credential folder with an empty ``--tmpfs``. It can only
mount over a folder that exists when the Cell starts: under the read-only
root bind it cannot create the mount point, so `_bwrap_read_masks` skipped a
missing one. A data directory's ``shares`` and ``cluster-workspaces``
folders appear the first time a daemon uses them, so a Linux Cell started
before that -- a kernel of one data directory while the default
``~/.openai4s`` daemon starts for the first time, or any Cell started before
its own daemon's share or cluster service did -- read every share token and
allocation credential written there afterwards. Reproduced in a Linux
container with the product's own deny list and argv builder.

Now the bubblewrap sandbox creates each missing credential folder (owner-only,
empty) of every data directory that exists before it builds the masks, so the
Cell starts with the folder hidden. Folders that already exist are left as
they are; a data directory that does not exist is not created; Seatbelt,
whose subpath deny already covers a folder created later, touches nothing.

Oracle: for every layout of the two data directories (absent, or present with
any subset of the two folders), a bubblewrap sandbox leaves each folder of a
present data directory as a directory masked by ``--tmpfs`` in the argv the
Cell is started with, keeps what was in it, and creates nothing else.
"""

from __future__ import annotations

import itertools
import json
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.security import sandbox

_BACKENDS = {"darwin": "/usr/bin/sandbox-exec", "linux": "/usr/bin/bwrap"}
_FOLDERS = ("cluster-workspaces", "shares")


@pytest.fixture
def layout(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    home, data = base / "home", base / "data"
    home.mkdir()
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


def _wrapped(workspace: Path, platform_name: str) -> list[str]:
    built = sandbox.create_kernel_sandbox(
        workspace,
        mode="auto",
        platform_name=platform_name,
        which=lambda name: _BACKENDS[platform_name],
        runner=_passing_runner,
    )
    try:
        assert built.status.enforced is True
        return built.wrap_command(["/bin/true"])
    finally:
        built.close()


def _has_pair(argv: list[str], pair: list[str]) -> bool:
    return any(argv[i : i + 2] == pair for i in range(len(argv) - 1))


def _tree(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def test_repro_a_share_folder_made_after_the_cell_started_is_masked(layout):
    base, _home, data = layout
    data.mkdir()
    workspace = base / "ws"
    workspace.mkdir()

    argv = _wrapped(workspace, "linux")

    for name in _FOLDERS:
        folder = data / name
        assert folder.is_dir(), folder
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert _has_pair(argv, ["--tmpfs", str(folder)]), (name, argv)


def test_an_existing_folder_keeps_its_mode_and_content(layout):
    base, _home, data = layout
    shares = data / "shares"
    (shares / "share-1").mkdir(parents=True)
    (shares / "share-1" / "share-token").write_text("token")
    shares.chmod(0o755)
    workspace = base / "ws"
    workspace.mkdir()

    argv = _wrapped(workspace, "linux")

    assert stat.S_IMODE(shares.stat().st_mode) == 0o755
    assert (shares / "share-1" / "share-token").read_text() == "token"
    assert _has_pair(argv, ["--tmpfs", str(shares)])


def test_seatbelt_creates_nothing(layout):
    base, home, data = layout
    data.mkdir()
    (home / ".openai4s").mkdir()
    workspace = base / "ws"
    workspace.mkdir()

    argv = _wrapped(workspace, "darwin")

    for instance in (data, home / ".openai4s"):
        assert _tree(instance) == set(), instance
        rule = f"(deny file-read* (subpath {sandbox._seatbelt_string(str(instance / 'shares'))}))"
        assert any(rule in part for part in argv)


def test_sweep_every_layout_of_both_data_directories(layout):
    """Each data directory absent, or present with any subset of the two
    folders: (1 + 4) x (1 + 4) = 25 layouts."""

    base, home, data = layout
    instances = (data, home / ".openai4s")
    states: list[tuple[str, ...] | None] = [None]
    for size in range(len(_FOLDERS) + 1):
        states.extend(itertools.combinations(_FOLDERS, size))
    runs = 0
    for case, chosen in enumerate(itertools.product(states, repeat=2)):
        workspace = base / f"ws-{case}"
        workspace.mkdir()
        before: dict[Path, set[str]] = {}
        for instance, present in zip(instances, chosen):
            if instance.exists():
                for path in sorted(instance.rglob("*"), reverse=True):
                    path.rmdir() if path.is_dir() else path.unlink()
                instance.rmdir()
            if present is None:
                continue
            instance.mkdir()
            for name in present:
                (instance / name / "held").mkdir(parents=True)
                (instance / name / "held" / "credential").write_text(name)
            before[instance] = _tree(instance)

        argv = _wrapped(workspace, "linux")

        for instance, present in zip(instances, chosen):
            if present is None:
                assert not instance.exists(), (chosen, instance)
                assert not any(str(instance) in part for part in argv), chosen
                continue
            expected = before[instance] | set(_FOLDERS)
            assert _tree(instance) == expected, (chosen, instance)
            for name in _FOLDERS:
                folder = instance / name
                assert folder.is_dir(), (chosen, folder)
                assert _has_pair(argv, ["--tmpfs", str(folder)]), (chosen, folder)
                if name in present:
                    assert (folder / "held" / "credential").read_text() == name
        runs += 1
    assert runs == 25, runs
