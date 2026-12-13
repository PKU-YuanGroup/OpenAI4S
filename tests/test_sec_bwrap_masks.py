"""A bubblewrap Cell cannot read a data directory's credentials, whenever they appear.

bubblewrap masks a credential with an empty ``--tmpfs`` (a folder) or
``--ro-bind /dev/null`` (a file). It can only mount over a path that exists
when the Cell starts: under the read-only root bind it cannot create the
mount point, so `_bwrap_read_masks` skipped a missing one.

The first half of this was the ``shares`` and ``cluster-workspaces`` folders,
which appear the first time a daemon uses them: a Linux Cell started before
that read every share token and allocation credential written there
afterwards. The bubblewrap sandbox now creates each missing credential folder
(owner-only, empty) before it builds the masks.

The second half is the files, and the data directory itself (Cursor's
security review of PR #336). A data directory that does not exist yet -- the
default ``~/.openai4s`` while ``OPENAI4S_DATA_DIR`` points elsewhere -- got no
mask at all, so a Cell saw that daemon's access token, database and signing
secret as soon as it first started; and a credential file written into an
existing data directory after the Cell started (the database's WAL, the
signing secret) had no mask either. Now a missing data directory is created
(owner-only, empty), and the Cell sees each data directory through an empty
``--tmpfs`` with only the entries that are not credentials bound back
(`_bwrap_data_directory_view`), so a credential is not there whenever it is
written.

Oracle: `_Cell` reads the argv the way bubblewrap applies it -- the last mount
at a path or above it decides what the path shows, a bind shows the real path
live, and a mount point can only be made where the Cell's view is writable at
that moment -- and the tests ask it what the Cell sees after the host writes
the credentials. It knows nothing of how the argv was built.
"""

from __future__ import annotations

import itertools
import json
import os
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.security import sandbox
from openai4s.security.sandbox import KernelReadIsolation

_BACKENDS = {"darwin": "/usr/bin/sandbox-exec", "linux": "/usr/bin/bwrap"}
_FOLDERS = ("cluster-workspaces", "shares")
#: Every credential of a data directory, as the daemon writes them: the
#: database with its WAL, journal and an upgrade's copy, the access token, the
#: signing secret and its fence (and the fence's temporary copy), and a file
#: in each credential folder.
_CREDENTIALS = (
    "openai4s.db",
    "openai4s.db-wal",
    "openai4s.db-journal",
    "openai4s.db.pre-upgrade.bak",
    "access-token",
    "worker-bootstrap-secret",
    "worker-bootstrap-state.json",
    "worker-bootstrap-state.tmp",
    "shares/share-1/share-token",
    "cluster-workspaces/alloc-1/credential",
)

_BINDS = {
    "--bind": True,
    "--bind-try": True,
    "--ro-bind": False,
    "--ro-bind-try": False,
}
_ONE_VALUE = {"--tmpfs", "--remount-ro", "--dev", "--proc", "--info-fd", "--seccomp"}
_NO_VALUE = {
    "--die-with-parent",
    "--new-session",
    "--unshare-ipc",
    "--unshare-uts",
    "--unshare-pid",
    "--unshare-net",
}


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


class _Cell:
    """What a Cell started with ``argv`` sees, read the way bubblewrap
    applies the argv. Built when the Cell starts; asked after the host wrote
    more files, since a bind shows the real folder live."""

    def __init__(self, argv: list[str]) -> None:
        self.ops: list[tuple[str, str | None, str]] = []
        index = 1
        while index < len(argv):
            option = argv[index]
            if option in _NO_VALUE:
                index += 1
            elif option in _ONE_VALUE:
                if option not in ("--info-fd", "--seccomp"):
                    self.ops.append((option, None, argv[index + 1]))
                index += 2
            elif option in _BINDS or option == "--symlink":
                source, dest = argv[index + 1], argv[index + 2]
                missing = option in _BINDS and not os.path.lexists(source)
                # A `-try` bind whose source is gone when the Cell starts is
                # skipped, mount point and all; any other one fails it.
                assert not missing or option.endswith(
                    "-try"
                ), f"bubblewrap cannot find {source}"
                if not missing:
                    self.ops.append((option, source, dest))
                index += 3
            else:
                break  # the command
        for at, (option, _source, dest) in enumerate(self.ops):
            if dest == "/" or option in ("--dev", "--proc"):
                continue  # bubblewrap's own root, /dev and /proc
            if option == "--remount-ro":
                # It remounts the mount at that path: there has to be one.
                assert (
                    self.ops[self._covering(dest, at)][2] == dest
                ), f"bubblewrap cannot remount {dest}: nothing is mounted there"
            elif not self._there(dest, at):
                made = dest
                while not self._there(made, at):
                    made = os.path.dirname(made)
                assert self._writable(made, at), (
                    f"bubblewrap cannot make the mount point {dest}: {made} is "
                    "read-only there"
                )

    def _covering(self, path: str, upto: int) -> int:
        for at in range(upto - 1, -1, -1):
            option, _source, dest = self.ops[at]
            if option != "--remount-ro" and _within(path, dest):
                return at
        raise AssertionError(f"nothing is mounted at or above {path}")

    def shows(self, path: str, upto: int | None = None) -> tuple:
        """``("host", real path, writable)``, ``("empty",)`` for a folder
        bubblewrap made, ``("null",)``, ``("link", target)`` or ``("none",)``."""

        upto = len(self.ops) if upto is None else upto
        at = self._covering(path, upto)
        option, source, dest = self.ops[at]
        if option in _BINDS:
            if source == "/dev/null":
                return ("null",) if path == dest else ("none",)
            real = source.rstrip("/") + path[len(dest.rstrip("/")) :]
            if source == "/" and dest == "/":
                real = path
            return (
                ("host", real, _BINDS[option]) if os.path.lexists(real) else ("none",)
            )
        if option == "--symlink":
            return ("link", source) if path == dest else ("none",)
        if option in ("--dev", "--proc"):
            return ("special",)
        # A tmpfs: its own folder, and the folders bubblewrap made in it for
        # the mount points after it.
        if path == dest or any(
            _within(later, path)
            for made_by, _s, later in self.ops[at + 1 : upto]
            if made_by != "--remount-ro"
        ):
            return ("empty",)
        return ("none",)

    def _there(self, path: str, upto: int) -> bool:
        return self.shows(path, upto=upto)[0] != "none"

    def _writable(self, path: str, upto: int) -> bool:
        at = self._covering(path, upto)
        option, _source, dest = self.ops[at]
        if option in _BINDS:
            return _BINDS[option]
        if option != "--tmpfs":
            return False
        return not any(
            later == ("--remount-ro", None, dest) for later in self.ops[at + 1 : upto]
        )

    def reads(self, path: Path) -> bool:
        """The Cell reads the real ``path`` there."""
        shown = self.shows(str(path))
        return shown[0] == "host" and shown[1] == str(path)

    def writes(self, path: Path) -> bool:
        shown = self.shows(str(path))
        return shown[0] == "host" and shown[1] == str(path) and shown[2]

    def can_create_in(self, folder: Path) -> bool:
        return self.shows(str(folder))[0] != "none" and self._writable(
            str(folder), len(self.ops)
        )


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
        # What a team self-test asks for as well; a single-user one ignores it.
        "allowed_roots_readable": True,
        "sibling_read_blocked": True,
        "sibling_symlink_read_blocked": True,
        "sibling_hardlink_read_blocked": True,
    }
    return SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"ok": True, "checks": checks}) + "\n",
        stderr="",
    )


def _started(
    workspace: Path,
    platform_name: str,
    read_isolation: KernelReadIsolation | None = None,
) -> tuple[list[str], _Cell | None]:
    """The argv a Cell starts with, and (for bubblewrap) what it sees, read
    while the sandbox's private temp still exists."""
    built = sandbox.create_kernel_sandbox(
        workspace,
        mode="auto",
        platform_name=platform_name,
        which=lambda name: _BACKENDS[platform_name],
        runner=_passing_runner,
        read_isolation=read_isolation,
    )
    try:
        assert built.status.enforced is True
        argv = built.wrap_command(["/bin/true"])
        return argv, (_Cell(argv) if platform_name == "linux" else None)
    finally:
        built.close()


def _wrapped(workspace: Path, platform_name: str) -> list[str]:
    return _started(workspace, platform_name)[0]


def _cell(workspace: Path) -> _Cell:
    cell = _started(workspace, "linux")[1]
    assert cell is not None
    return cell


def _has_pair(argv: list[str], pair: list[str]) -> bool:
    return any(argv[i : i + 2] == pair for i in range(len(argv) - 1))


def _tree(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def _write(path: Path, text: str = "secret") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _write_credentials(data_dir: Path) -> list[Path]:
    paths = [data_dir / name for name in _CREDENTIALS]
    for path in paths:
        _write(path)
    return paths


def test_repro_a_share_folder_made_after_the_cell_started_is_masked(layout):
    base, _home, data = layout
    data.mkdir()
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)

    for name in _FOLDERS:
        folder = data / name
        assert folder.is_dir(), folder
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        _write(folder / "later" / "token")
        assert not cell.reads(folder / "later" / "token"), name


def test_repro_credentials_written_after_the_cell_started_are_not_there(layout):
    """Cursor's case: a Cell of one data directory, while the default
    ``~/.openai4s`` does not exist yet and its daemon then starts, and while
    its own daemon writes more credentials."""

    base, home, data = layout
    default = home / ".openai4s"
    (data / "agent-workspaces" / "session-1").mkdir(parents=True)
    (data / "agent-workspaces" / "session-2").mkdir()
    (data / "logs").mkdir()
    (data / "logs" / "events.log").write_text("before")
    (data / "daemon.json").write_text("{}")
    _write(data / "access-token", "own token")
    _write(data / "openai4s.db", "own database")
    workspace = data / "agent-workspaces" / "session-1"

    cell = _cell(workspace)

    assert default.is_dir()
    assert stat.S_IMODE(default.stat().st_mode) == 0o700
    written = [*_write_credentials(default), *_write_credentials(data)]
    for path in written:
        assert not cell.reads(path), path
    # What is not a credential is there as before, including what is
    # written into it later.
    (data / "logs" / "later.log").write_text("after")
    for path in (
        data / "logs" / "events.log",
        data / "logs" / "later.log",
        data / "daemon.json",
        data / "agent-workspaces" / "session-2",
    ):
        assert cell.reads(path), path
    assert cell.writes(workspace)
    assert not cell.writes(data / "agent-workspaces" / "session-2")
    # The Cell writes nothing of its own into a data directory.
    assert not cell.can_create_in(data)
    assert not cell.can_create_in(default)


def test_an_entry_made_after_the_cell_started_is_not_there_until_the_next_kernel(
    layout,
):
    base, _home, data = layout
    data.mkdir()
    workspace = base / "ws"
    workspace.mkdir()
    cell = _cell(workspace)

    (data / "uploads").mkdir()
    (data / "uploads" / "table.csv").write_text("a,b")

    assert not cell.reads(data / "uploads" / "table.csv")
    assert _cell(workspace).reads(data / "uploads" / "table.csv")


def test_a_hidden_copy_beside_a_credential_is_not_there_either(layout):
    base, _home, data = layout
    data.mkdir()
    for name in (".access-token.swp", ".openai4s.db.swp"):
        (data / name).write_text("copy")
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)

    assert not cell.reads(data / ".access-token.swp")
    assert not cell.reads(data / ".openai4s.db.swp")


def test_an_entry_deleted_before_the_cell_starts_does_not_stop_it(layout):
    base, _home, data = layout
    (data / "logs").mkdir(parents=True)
    (data / "openai4s_tape.json").write_text("{}")
    workspace = base / "ws"
    workspace.mkdir()
    built = sandbox.create_kernel_sandbox(
        workspace,
        mode="auto",
        platform_name="linux",
        which=lambda name: _BACKENDS["linux"],
        runner=_passing_runner,
    )
    try:
        argv = built.wrap_command(["/bin/true"])
        (data / "openai4s_tape.json").unlink()
        cell = _Cell(argv)
    finally:
        built.close()

    assert cell.reads(data / "logs")
    assert not cell.reads(data / "openai4s_tape.json")


def test_a_symlink_in_the_data_directory_stays_a_symlink(layout):
    base, _home, data = layout
    (data / "elsewhere").mkdir(parents=True)
    (data / "environments").symlink_to("elsewhere")
    (data / "dangling").symlink_to("missing")
    (data / "token-link").symlink_to("access-token")
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)
    _write(data / "access-token")

    assert cell.shows(str(data / "environments")) == ("link", "elsewhere")
    assert cell.shows(str(data / "dangling")) == ("link", "missing")
    assert cell.shows(str(data / "token-link")) == ("link", "access-token")
    assert not cell.reads(data / "access-token")


def test_a_workspace_holding_a_data_directory_still_hides_its_credentials(layout):
    """A CLI kernel whose workspace is the home folder holds ``~/.openai4s``:
    the workspace bind brings the real folder back, so it is hidden again
    after it, with its entries as writable as the workspace makes them."""

    base, home, data = layout
    data.mkdir()
    default = home / ".openai4s"
    (default / "user-skills").mkdir(parents=True)

    cell = _cell(home)
    written = _write_credentials(default)

    for path in written:
        assert not cell.reads(path), path
    assert cell.writes(default / "user-skills")
    assert cell.writes(home)


def test_the_workspace_as_the_data_directory_keeps_its_masks(layout):
    _base, _home, data = layout
    data.mkdir()
    _write(data / "access-token")

    argv, cell = _started(data, "linux")

    assert cell is not None
    assert not _has_pair(argv, ["--tmpfs", str(data)])
    assert _has_pair(argv, ["/dev/null", str(data / "access-token")])
    assert not cell.reads(data / "access-token")


def test_a_data_directory_inside_another_is_hidden_inside_its_view(layout, monkeypatch):
    base, home, _data = layout
    default = home / ".openai4s"
    inner = default / "second-instance"
    (inner / "logs").mkdir(parents=True)
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(inner))
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)
    written = [*_write_credentials(default), *_write_credentials(inner)]

    for path in written:
        assert not cell.reads(path), path
    assert cell.reads(inner / "logs")


@pytest.mark.parametrize("where", ["inside", "around"])
def test_team_roots_stay_hidden_with_the_data_directory_view(
    layout, monkeypatch, where
):
    """A team root inside a data directory hides its users' folders over the
    view; one around a data directory hides all of it, and the view does not
    bring it back."""

    base, _home, _data = layout
    if where == "inside":
        data = base / "team-data"
        root = data / "users"
    else:
        root = base / "team-root"
        data = root / "data"
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data))
    workspace = root / "alice" / "ws"
    workspace.mkdir(parents=True)
    (root / "bob").mkdir()
    (root / "bob" / "notes").write_text("bob's")
    (data / "logs").mkdir(parents=True)

    _argv, cell = _started(workspace, "linux", KernelReadIsolation((root,)))
    assert cell is not None
    written = _write_credentials(data)

    for path in written:
        assert not cell.reads(path), path
    assert not cell.reads(root / "bob" / "notes")
    assert cell.writes(workspace)
    assert cell.reads(data / "logs") is (where == "inside")


def test_a_data_directory_in_a_masked_folder_is_masked_with_it(layout, monkeypatch):
    """A deny that holds the whole data directory (``~/.ssh`` here) hides it
    at the end of the argv; a view before that would leave nothing there to
    remount."""

    base, home, _data = layout
    data = home / ".ssh" / "openai4s"
    (data / "logs").mkdir(parents=True)
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data))
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)
    written = _write_credentials(data)

    for path in written:
        assert not cell.reads(path), path
    assert not cell.reads(data / "logs")


def test_an_existing_folder_keeps_its_mode_and_content(layout):
    base, _home, data = layout
    shares = data / "shares"
    (shares / "share-1").mkdir(parents=True)
    (shares / "share-1" / "share-token").write_text("token")
    shares.chmod(0o755)
    workspace = base / "ws"
    workspace.mkdir()

    cell = _cell(workspace)

    assert stat.S_IMODE(shares.stat().st_mode) == 0o755
    assert (shares / "share-1" / "share-token").read_text() == "token"
    assert not cell.reads(shares / "share-1" / "share-token")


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
    """Each data directory absent, empty, with the two folders, or with every
    credential and other entries; the workspace outside both, inside the
    configured one, or the home folder: 4 x 4 x 3 = 48 layouts. Whatever the
    layout, every credential written after the Cell started is not there,
    every other entry is, and nothing else is created."""

    base, home, data = layout
    instances = (data, home / ".openai4s")
    states = ("absent", "empty", "folders", "full")
    runs = 0
    for case, (chosen, where) in enumerate(
        itertools.product(
            itertools.product(states, repeat=2), ("outside", "inside", "home")
        )
    ):
        for instance in instances:
            if instance.exists():
                for path in sorted(instance.rglob("*"), reverse=True):
                    (
                        path.rmdir()
                        if path.is_dir() and not path.is_symlink()
                        else path.unlink()
                    )
                instance.rmdir()
        kept: dict[Path, list[Path]] = {}
        for instance, state in zip(instances, chosen):
            if state == "absent":
                continue
            instance.mkdir()
            if state in ("folders", "full"):
                for name in _FOLDERS:
                    (instance / name).mkdir()
            if state == "full":
                _write_credentials(instance)
                (instance / "logs").mkdir()
                (instance / "logs" / "events.log").write_text("log")
                (instance / "daemon.json").write_text("{}")
                kept[instance] = [
                    instance / "logs" / "events.log",
                    instance / "daemon.json",
                ]
        if where == "inside":
            workspace = data / "agent-workspaces" / f"s-{case}"
            workspace.mkdir(parents=True)
        elif where == "home":
            workspace = home
        else:
            workspace = base / f"ws-{case}"
            workspace.mkdir()
        before = {
            instance: _tree(instance) for instance in instances if instance.exists()
        }

        cell = _cell(workspace)

        for instance in instances:
            # Created, owner-only, with only the two folders added to it.
            assert instance.is_dir(), (chosen, where, instance)
            added = _tree(instance) - before.get(instance, set())
            assert added <= set(_FOLDERS), (chosen, where, instance, added)
            for path in _write_credentials(instance):
                assert not cell.reads(path), (chosen, where, path)
            for path in kept.get(instance, ()):
                assert cell.reads(path), (chosen, where, path)
        assert cell.writes(workspace), (chosen, where)
        runs += 1
    assert runs == 48, runs
