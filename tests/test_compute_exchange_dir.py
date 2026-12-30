"""The directory through which the host and a provider's helper exchange files.

Every operation on a sandbox has one of its own. The request, the answer, the packed
inputs and the packed outputs go through it. The host makes it where the daemon
keeps its temporary files, but the helper took one only under ``/tmp``. On macOS, and
wherever ``TMPDIR`` is set, it refused every one: no sandbox job could be submitted,
and each attempt had paid for a sandbox before it failed.

The manager, the helper, the nvidia provider and the OS boundary are the shipped
ones here. Docker is a stand-in, in two halves like the real one: the command runs
inside the boundary, and the daemon it talks to does not.
"""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import openai4s_compute_provider
from openai4s.compute import states
from openai4s.compute.manager import (
    ComputeError,
    ComputeManager,
    _exchange_dir,
    _stage_open,
    _stage_write,
)
from openai4s.compute.safe_archive import UnsafeArchiveError
from openai4s.security import byoc_confinement
from openai4s_compute_provider import STAGE_PREFIX
from tests import test_compute_time_limits
from tests.test_compute_cancel_ended_job import _until
from tests.test_compute_warm_sandbox import _rows

#: Sandboxes that are folders of this computer, with the shipped manager and helper.
folders = test_compute_time_limits.folders

_HELPER_MAIN = Path(openai4s_compute_provider.__file__).with_name("__main__.py")
_NVIDIA = Path(__file__).resolve().parents[1] / "skills" / "remote-compute-nvidia"
#: What a helper of 1.0.4 asks the name to begin with.
_FORMER = "openai4s-byoc-stage-"

#: The command. It hands its arguments and its input to the daemon.
_DOCKER = """\
#!{python}
import json, socket, sys

args = sys.argv[1:]
sent = sys.stdin.buffer.read() if "tar -x" in args[-1] else b""
with socket.create_connection(("127.0.0.1", {port})) as daemon:
    daemon.sendall(json.dumps(args).encode() + b"\\n" + sent)
    daemon.shutdown(socket.SHUT_WR)
    answer = daemon.makefile("rb")
    code, says = json.loads(answer.readline())
    sys.stdout.buffer.write(answer.read())
sys.stderr.write(says)
sys.exit(code)
"""

#: What is in every Linux container, and not on every Mac.
_TOOLS = {
    "setsid": "os.setsid()\nos.execvp(sys.argv[1], sys.argv[1:])",
    "timeout": "command = [a for a in sys.argv[1:] if a[:2] != '--'][1:]\n"
    "os.execvp(command[0], command)",
}


class _Docker(socketserver.ThreadingTCPServer):
    """The daemon. A container is a directory, and what runs in it runs for real."""

    def __init__(self, root: Path):
        super().__init__(("127.0.0.1", 0), _Request)
        self.containers, self.removed = root / "containers", root / "removed"
        tools = root / "tools"
        for folder in (self.containers, self.removed, tools):
            folder.mkdir()
        # The helper looks for the end of a job every two seconds.
        scripts = {"sleep": "#!/bin/sh\nexec /bin/sleep 0.1\n"}
        for name, does in _TOOLS.items():
            if shutil.which(name) is None:
                scripts[name] = f"#!{sys.executable}\nimport os, sys\n{does}\n"
        for name, script in scripts.items():
            (tools / name).write_text(script, encoding="utf-8")
            (tools / name).chmod(0o755)
        self.env = {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "HOME": "/nonexistent",
            "COPYFILE_DISABLE": "1",  # or a Mac's tar adds files of its own
        }
        self.asked: list[str] = []

    def answer(self, args: list[str], sent: bytes) -> tuple[int, str, bytes]:
        self.asked.append(args[0])
        if args[0] == "version":
            return 0, "", b""
        if args[0] == "run":
            name = args[args.index("--name") + 1]
            owner = next(a for a in args if a.startswith("openai4s-install-id="))
            (self.containers / name).mkdir()
            (self.containers / name / "owner").write_text(owner.partition("=")[2])
            return 0, "", name.encode()
        at = 1 if args[0] == "exec" else len(args) - 1
        while args[at].startswith("-"):
            at += 1 + (args[at] == "-e")
        container = self.containers / args[at]
        if not container.is_dir():
            return 1, f"Error response from daemon: No such container: {args[at]}", b""
        if args[0] == "inspect":
            running = "State.Running" in args[args.index("-f") + 1]
            return 0, "", b"true" if running else (container / "owner").read_bytes()
        if args[0] == "rm":
            # Renamed first: what runs in there may be writing a file.
            gone = container.rename(self.removed / args[at])
            shutil.rmtree(gone, ignore_errors=True)
            return 0, "", b""
        done = subprocess.run(
            [part.replace("/work", f"{container}/work") for part in args[at + 1 :]],
            input=sent,
            capture_output=True,
            env=self.env,
        )
        return done.returncode, done.stderr.decode(), done.stdout


class _Request(socketserver.StreamRequestHandler):
    def handle(self):
        args = json.loads(self.rfile.readline())
        code, says, out = self.server.answer(args, self.rfile.read())
        self.wfile.write(json.dumps([code, says]).encode() + b"\n" + out)


@pytest.fixture
def docker(tmp_path, monkeypatch):
    with _Docker(tmp_path) as daemon:
        serving = threading.Thread(target=daemon.serve_forever)
        serving.start()
        command = tmp_path / "bin" / "docker"
        command.parent.mkdir()
        command.write_text(
            _DOCKER.format(python=sys.executable, port=daemon.server_address[1]),
            encoding="utf-8",
        )
        command.chmod(0o755)
        monkeypatch.setenv("PATH", f"{command.parent}{os.pathsep}{os.environ['PATH']}")
        yield daemon
        daemon.shutdown()
        serving.join()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The home folder that the boundary hides."""
    made = tmp_path / "home"
    made.mkdir()
    monkeypatch.setenv("HOME", str(made))
    return made


@pytest.fixture
def confinement():
    """The shipped setting."""
    return "auto"


@pytest.fixture
def agent(tmp_path, docker, home, confinement, monkeypatch):
    """The manager of one session."""
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", confinement)
    # A copy, because an unconfined helper leaves its bytecode beside the provider.
    shutil.copytree(_NVIDIA, tmp_path / "skills" / _NVIDIA.name)
    (tmp_path / "ws").mkdir()
    cfg = SimpleNamespace(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        db_path=tmp_path / "compute.db",
    )
    return ComputeManager(cfg, workspace=tmp_path / "ws")


@pytest.fixture
def temporary_files(tmp_path, home, monkeypatch, place):
    """Where `TMPDIR` points."""
    disk = tmp_path / "große Platte"
    disk.mkdir()
    where = home / "tmp"
    if place == "elsewhere":
        where = disk
    elif place == "in the home folder":
        where.mkdir()
    else:
        where.symlink_to(disk)
    monkeypatch.setenv("TMPDIR", str(where))
    monkeypatch.setattr(tempfile, "tempdir", None)  # Python asks once, and keeps it
    return where


def _submit(agent, command: str) -> str:
    reply = agent.submit({"provider": "byoc:nvidia", "command": command})
    assert reply["status"] == states.RUNNING
    return reply["job_id"]


def _wait_for_the_end(docker, job_id) -> None:
    """Of this job, in the only container. The wrapper writes this file last."""
    [container] = docker.containers.iterdir()
    patience = time.monotonic() + 30
    while not (container / "work" / job_id / ".phase").exists():
        assert time.monotonic() < patience, "the job does not end"
        time.sleep(0.05)


def _writable_under_bubblewrap(path: Path, home: Path) -> bool:
    """Whether the Linux boundary shows this path to a helper that is started on it.

    By the mounts it is made of, for a machine that has no bubblewrap: the last one
    that covers a path decides. Of a link in the path they say nothing."""
    argv = byoc_confinement.build_bwrap_argv(
        ["helper"], path, executable="bwrap", home=home
    )
    takes = {"--bind": 2, "--ro-bind": 2, "--tmpfs": 1, "--dev": 1, "--proc": 1}
    mounts = [(o, argv[at + takes[o]]) for at, o in enumerate(argv) if o in takes]
    covering = [option for option, where in mounts if path.is_relative_to(where)]
    return covering[-1] == "--bind" and path == path.resolve()


# --------------------------------------------------------------------------
# where the host makes it
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "place, confinement",
    [
        ("elsewhere", "off"),
        ("elsewhere", "auto"),
        ("in the home folder", "auto"),
        ("a link in the home folder", "auto"),
    ],
)
def test_sandbox_jobs_work_wherever_temporary_files_are_kept(
    agent, docker, home, temporary_files, monkeypatch, confinement
):
    started = []
    spawn = agent._spawn_helper

    def spawned(argv, creds, env, deadline, op, stage):
        started.append((op, stage, argv[-1]))
        return spawn(argv, creds, env, deadline, op, stage)

    monkeypatch.setattr(agent, "_spawn_helper", spawned)

    # The files of a job are collected by asking for its result,
    collected = _submit(agent, "echo 42 > out/answer.txt")
    _wait_for_the_end(docker, collected)
    result = agent.result({"job_id": collected})
    assert result["status"] == states.SUCCEEDED
    [answer] = [p for p in result["output_files"] if p.endswith("answer.txt")]
    assert Path(answer).read_text() == "42\n"

    # or by a cancel that finds it over.
    ended = _submit(agent, "echo 43 > out/answer.txt")
    _wait_for_the_end(docker, ended)
    assert agent.cancel({"job_id": ended})["status"] == states.SUCCEEDED
    [answer] = agent._hpc_root.glob(f"{ended}/**/answer.txt")
    assert answer.read_text() == "43\n"
    assert list(docker.containers.iterdir()) == []

    # One that still runs is ended by a cancel, or by a close.
    runs = "for i in $(seq 600); do [ -e run.sh ] && sleep 0.1; done"
    assert agent.cancel({"job_id": _submit(agent, runs)}) == {"status": "cancelled"}
    last = _submit(agent, runs)
    closed = agent.close({"provider": "byoc:nvidia", "job_ids": [last]})
    assert (closed["sandbox_released"], closed["released"]) == (True, [last])
    assert list(docker.containers.iterdir()) == []
    assert docker.asked.count("run") == 3
    assert agent.status({})["live"] == 0

    # Every helper ran inside the boundary, if this machine has one. None was
    # started a second time without it.
    confined = confinement == "auto" and byoc_confinement.available()[0]
    assert {flag for _, _, flag in started} == {"1" if confined else "0"}
    assert {op for op, _, _ in started} == {"create", "submit", "wait", "terminate"}
    for op, stage, _ in started:
        assert _writable_under_bubblewrap(stage, home), op
        # Nowhere but here, because a team's Cells cannot see in there.
        assert stage.parent == temporary_files.resolve(), op
    assert list(temporary_files.iterdir()) == [], "something was left behind"


#: What a provider may do with files of its own. All of it looks at each folder on the way
#: to them. And then two looks at a file that is not its own.
_OWN_FILES = """\
import os, sqlite3, subprocess, sys

stage, beside = sys.argv[1:]
os.path.realpath(stage, strict=True)
sqlite3.connect(f"{stage}/own.db").execute("create table t (c)")
subprocess.run(["/bin/sh", "-c", 'cd "$1" && : > here', "sh", stage], check=True)
print(*sorted(os.listdir(stage)))
for look in (os.stat, open):
    try:
        look(beside)
        print("seen")
    except OSError:
        print("hidden")
"""


@pytest.mark.parametrize(
    "place, beside", [("elsewhere", "seen"), ("in the home folder", "hidden")]
)
def test_a_helper_can_use_its_own_directory(temporary_files, beside):
    if not byoc_confinement.available()[0]:
        pytest.skip("this machine has no boundary")
    other = temporary_files / "a file of the user"
    other.touch()
    with _exchange_dir() as stage:
        look = [sys.executable, "-I", "-c", _OWN_FILES, str(stage), str(other)]
        done = subprocess.run(
            byoc_confinement.wrap(look, stage),
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert done.stdout.splitlines() == ["here own.db", beside, beside], done.stderr


def test_no_directory_no_job(agent, docker, tmp_path, monkeypatch):
    """The folder of temporary files is gone, say. Nothing has begun yet, and there
    is no record that somebody would have to clear up."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))

    with pytest.raises(ComputeError, match="No such file") as refused:
        _submit(agent, "true")

    assert refused.value.indeterminate is False
    assert agent._store.compute_jobs_for_owner(agent._owner_key) == []
    assert docker.asked == []


def test_a_directory_that_the_helper_refuses_costs_nothing(agent, docker, monkeypatch):
    """The container came first. It was billed, and the job that had never started
    held a slot until the handle was closed."""
    make = tempfile.TemporaryDirectory
    monkeypatch.setattr(
        tempfile, "TemporaryDirectory", lambda prefix, **kw: make(prefix="any", **kw)
    )

    with pytest.raises(ComputeError, match="bad stage path") as refused:
        _submit(agent, "true")

    assert refused.value.indeterminate is False
    assert "run" not in docker.asked
    [row] = agent._store.compute_jobs_for_owner(agent._owner_key)
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, None)
    assert agent.status({})["live"] == 0


# --------------------------------------------------------------------------
# a disk that is full
# --------------------------------------------------------------------------

_JOB = {"provider": "byoc:folders", "command": "true"}

#: The disk fills up while a sandbox is created. What is in a file can still be written
#: over then. But a file that is emptied first has given its room away.
_FILLS_THE_DISK = """

import errno

_open = os.open


def _on_a_full_disk(path, flags, *args, **options):
    if flags & os.O_TRUNC or (flags & os.O_CREAT and not os.path.exists(path)):
        raise OSError(errno.ENOSPC, "No space left on device", str(path))
    return _open(path, flags, *args, **options)


class PROVIDER(PROVIDER):
    def create_sandbox(self, spec, install_id, tags=None):
        made = super().create_sandbox(spec, install_id, tags)
        os.open = _on_a_full_disk
        return made
"""


def test_a_new_sandbox_is_not_lost_on_a_disk_that_is_full_by_then(folders):
    """It was there and was billed. Neither its id nor the answer could be written down,
    so nobody knew of it, and nothing could stop it."""
    provider = folders.sandboxes.with_name("provider.py")
    provider.write_text(provider.read_text() + _FILLS_THE_DISK)
    session = folders("ws")

    job = session.submit(_JOB)

    [made] = folders.sandboxes.iterdir()
    [row] = _rows(session)
    assert (job["status"], row["sandbox_id"]) == (states.RUNNING, made.name)
    _until((made / "work" / job["job_id"] / ".phase").exists, "the job to end")
    session.close({"provider": "byoc:folders"})
    assert not made.exists()


@pytest.mark.parametrize("no_room_for", ["sandbox_id", "reply.json"])
def test_no_sandbox_is_created_on_a_disk_that_is_full(
    folders, monkeypatch, no_room_for
):
    from openai4s.compute import manager as manager_module

    write = _stage_write

    def stage_write(stage, name, data):
        if name == no_room_for:
            raise OSError(errno.ENOSPC, "No space left on device", name)
        return write(stage, name, data)

    monkeypatch.setattr(manager_module, "_stage_write", stage_write)
    session = folders("ws")

    with pytest.raises(ComputeError, match="No space left") as refused:
        session.submit(_JOB)

    assert refused.value.indeterminate is False
    assert not folders.sandboxes.exists()
    [row] = _rows(session)
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, None)


# --------------------------------------------------------------------------
# which one the helper takes
# --------------------------------------------------------------------------

#: A provider that notes beside itself what it is asked for.
_NOTING = """\
import re
from pathlib import Path
from types import SimpleNamespace


class PROVIDER:
    secret_env_prefixes = ()
    token_scrub_regex = re.compile("(?!)")

    def __init__(self, *, repl=False):
        pass

    def apply_auth(self, creds):
        pass

    def import_and_patch(self):
        pass

    def _note(self, what):
        with open(Path(__file__).with_name("asked"), "a") as notes:
            notes.write(what + "\\n")

    def create_sandbox(self, spec, install_id, tags=None):
        self._note("create")
        return "sbx"

    def read_owner(self, sandbox_id):
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        self._note("exec")
        says = b"done:0:1"
        if "tar -x" in argv[-1]:
            says = b"openai4s-unpacked"
        elif "_fired" in argv[-1]:
            says = b"."
        elif "wc -c" in argv[-1]:
            says = b"%d" % len(says)
        return SimpleNamespace(stdout=[says], wait=lambda: 0)

    def read_file(self, root, path):
        self._note("read")
        return [b"its content"]
"""

_OPERATIONS = ["create", "submit", "wait", "read_file"]


@pytest.fixture
def helper(tmp_path):
    """Runs one operation of the shipped helper."""
    provider = tmp_path / "provider" / "provider.py"
    provider.parent.mkdir()
    provider.write_text(_NOTING, encoding="utf-8")

    def run(op: str, started_on: Path, named) -> tuple[dict, list[str]]:
        """Its answer, and what the provider was asked for."""
        request = {"stage": named, "install_id": "this install", "sandbox_id": "sbx"}
        request |= {"spec": {}, "root": "volume", "path": "/file"}
        (started_on / "req.json").write_text(json.dumps(request), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-IB", _HELPER_MAIN, "oneshot", provider, op]
            + [started_on, "0"],
            input=b'{"op": "auth"}\n',
            capture_output=True,
            timeout=60,
            check=True,
        )
        notes = provider.with_name("asked")
        asked = notes.read_text().split() if notes.exists() else []
        return json.loads((started_on / "reply.json").read_text()), asked

    return run


@pytest.fixture
def stage(tmp_path):
    """The directory of one operation."""
    made = tmp_path / "temporary files" / f"{STAGE_PREFIX}this-one"
    made.mkdir(parents=True)
    (made / "in.tar.gz").write_bytes(b"")
    return made


def _refused(reply: dict) -> bool:
    says = {"ok": False, "kind": "invalid_request", "msg": "bad stage path"}
    return {key: reply.get(key) for key in says} == says


@pytest.mark.parametrize("op", _OPERATIONS)
def test_the_helper_takes_the_directory_it_is_started_on(helper, stage, op):
    reply, asked = helper(op, stage, str(stage))
    assert reply["ok"] is True, reply
    assert asked != []


def test_a_host_from_before_is_still_served(helper, stage):
    """After an upgrade in place it stays in memory, while the helper is read from disk
    for every operation."""
    before = stage.rename(stage.with_name(f"{_FORMER}this-one"))
    reply, asked = helper("submit", before, str(before))
    assert reply["ok"] is True, reply
    assert asked != []


def test_a_helper_from_before_serves_no_host_of_now():
    """After a downgrade in place it is the other way round. That helper knows of no
    directory for each job and runs them all in the one they shared once. The host would
    take what the last one left there for the results of each."""
    with _exchange_dir() as made:
        assert not made.name.startswith(_FORMER)


def test_a_service_that_was_set_back_under_it_keeps_its_own_name(tmp_path):
    """An installation of 1.0.4 has taken the place of its files, and the service that
    was running did not have to look the name up until then. With the former one the
    helper of 1.0.4 would serve it, and each submit would delete what the jobs before
    it had left."""
    root = Path(openai4s_compute_provider.__file__).parents[1]
    installed = tmp_path / "installed"
    for package in ("openai4s", "openai4s_compute_provider"):
        shutil.copytree(
            root / package,
            installed / package,
            ignore=shutil.ignore_patterns("__pycache__", "webui"),
        )
    script = f"""
import pathlib, sys
sys.dont_write_bytecode = True
from openai4s.compute import manager
assert manager.__file__.startswith({str(installed)!r}), manager.__file__
names = pathlib.Path({str(installed)!r}, "openai4s_compute_provider", "_constants.py")
names.write_text('WORK = "/work"\\nSTAGE_PREFIX = "{_FORMER}"\\n')
with manager._exchange_dir() as stage:
    print(stage.name)
"""
    env = {**os.environ, "PYTHONPATH": str(installed), "TMPDIR": str(tmp_path)}
    ran = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert ran.stdout.startswith(STAGE_PREFIX), ran.stderr


@pytest.mark.parametrize("op", _OPERATIONS)
def test_the_helper_does_not_take_the_directory_of_another_operation(helper, stage, op):
    """It took any under ``/tmp`` that had the name."""
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX, dir="/tmp") as other:
        reply, asked = helper(op, stage, other)
        assert os.listdir(other) == []
    assert _refused(reply), reply
    assert asked == []


@pytest.mark.parametrize(
    "named",
    [
        "{stage}/work",
        "{stage}/..",
        "{stage}/../../documents",
        "{stage}/link",
        "{stage}-beside-it",
        "{stage}-that-is-not-there",
        "{documents}",
        "/",
        "",
        None,
        5,
    ],
)
def test_the_helper_takes_no_other_path(helper, stage, tmp_path, named):
    """Whatever went wrong between the two: for a request that names some other place
    no sandbox is made, and nothing is written there."""
    documents = tmp_path / "documents"
    for folder in (documents, stage / "work", Path(f"{stage}-beside-it")):
        folder.mkdir()
    (stage / "link").symlink_to(documents)
    before = set(tmp_path.rglob("*"))
    if isinstance(named, str):
        named = named.format(stage=stage, documents=documents)

    reply, asked = helper("create", stage, named)

    assert _refused(reply), reply
    assert reply["indeterminate"] is False
    assert asked == [], "it had been paid for"
    written = set(tmp_path.rglob("*")) - before
    assert written == {stage / "req.json", stage / "reply.json"}


@pytest.mark.parametrize("how", ["folder", "link with the name"])
def test_a_helper_started_on_another_folder_takes_none(helper, tmp_path, how):
    """Two mistakes that agree with each other are still mistakes."""
    started_on = documents = tmp_path / "documents"
    documents.mkdir()
    if how == "link with the name":
        started_on = tmp_path / f"{STAGE_PREFIX}link"
        started_on.symlink_to(documents)

    reply, asked = helper("create", started_on, str(started_on))

    assert _refused(reply), reply
    assert asked == []


def test_no_sandbox_without_a_place_for_its_id(helper, stage):
    """From that file the host learns what a helper that died has left running. It
    was opened after the create, and an error in opening it was passed over."""
    (stage / "sandbox_id").mkdir()

    reply, asked = helper("create", stage, str(stage))

    assert (reply["ok"], reply["indeterminate"]) == (False, False), reply
    assert asked == []


# --------------------------------------------------------------------------
# what the host itself reads and writes there, not through the helper at all
# --------------------------------------------------------------------------
#
# A confined operation's own helper is one thing it can leave in the stage
# directory; a process it forked before exiting is another, still confined
# by the same profile, free to act once the host believes the operation is
# over. `_spawn_helper` stands in for either: from the host's own reads and
# writes, the two are the same question -- is whatever is at a given name,
# right now, still what `_exchange_dir` put there.


@pytest.fixture
def host_side(tmp_path):
    """A manager with no real provider. Every test below calls `_run_helper`
    directly, the way the direct-call tests above it in this file do, with
    `_spawn_helper` replaced by whatever the test needs the confined side to
    have done to the stage directory before the host next reads or writes it."""
    (tmp_path / "skills").mkdir()
    (tmp_path / "ws").mkdir()
    cfg = SimpleNamespace(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        db_path=tmp_path / "host-side.db",
    )
    manager = ComputeManager(cfg, workspace=tmp_path / "ws")
    prov = {"provider_py": str(tmp_path / "provider" / "provider.py"), "meta": {}}
    made = tmp_path / "stage"
    made.mkdir()
    return manager, prov, made


def _fake_spawn_writing_ok(argv, creds, env, deadline, op, stage):
    (stage / "reply.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    return SimpleNamespace(returncode=0)


@pytest.mark.parametrize("name", ["req.json", "reply.json", "sandbox_id"])
def test_the_host_writes_through_no_link_left_in_the_stage(
    host_side, tmp_path, monkeypatch, name
):
    """A ``Path.write_text`` there follows a link and puts the request -- JSON, with a
    ``sandbox_id`` the provider chose -- into whatever that names."""
    manager, prov, stage = host_side
    outside = tmp_path / "outside.txt"
    outside.write_text("the user's own file, untouched")
    (stage / name).symlink_to(outside)

    monkeypatch.setattr(manager, "_spawn_helper", _fake_spawn_writing_ok)
    manager._run_helper(prov, "create", {}, {}, stage)

    assert outside.read_text() == "the user's own file, untouched"
    assert not (stage / name).is_symlink()
    assert json.loads((stage / "req.json").read_text())["stage"] == str(stage)


def test_a_request_is_written_whole_or_not_at_all(tmp_path):
    """On a disk that is nearly full a write takes what still fits, and to the system
    that is no error. The helper would be started on half a request."""
    script = """
import resource, sys
from pathlib import Path
from openai4s.compute.manager import _stage_write

_, most = resource.getrlimit(resource.RLIMIT_FSIZE)
resource.setrlimit(resource.RLIMIT_FSIZE, (100, most))
try:
    _stage_write(Path(sys.argv[1]), "req.json", b"x" * 1000)
    print("written")
except OSError:
    print("refused")
"""
    ran = subprocess.run(
        [sys.executable, "-c", script, tmp_path], capture_output=True, text=True
    )
    assert ran.stdout == "refused\n", ran.stderr


def _archive(holding: str) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        member = tarfile.TarInfo("answer.txt")
        member.size = len(holding)
        archive.addfile(member, io.BytesIO(holding.encode()))
    return packed.getvalue()


#: What the host would take, if it took it.
_WOULD_DO = {
    "reply.json": b'{"ok": true}',
    "sandbox_id": b"not-really-created",
    "out.tar.gz": _archive("not from the job"),
}


@pytest.mark.parametrize("instead", ["a link", "another name", "a pipe"])
@pytest.mark.parametrize("name", list(_WOULD_DO))
def test_the_host_reads_only_plain_files_there(
    host_side, tmp_path, monkeypatch, name, instead
):
    """What a link or a second name leads to is some other file of the user. And a pipe
    that nobody writes to held the host up for good."""
    manager, prov, stage = host_side
    outside = tmp_path / "outside"
    outside.write_bytes(_WOULD_DO[name])

    def leave_it(*_args):
        if instead == "a link":
            (stage / name).symlink_to(outside)
        elif instead == "another name":
            os.link(outside, stage / name)
        else:
            os.mkfifo(stage / name)
        return SimpleNamespace(returncode=0)

    raised: list[Exception] = []

    def ask():
        try:
            if name == "out.tar.gz":
                leave_it()
                manager._harvest("job-1", stage)
            else:
                manager._run_helper(prov, "probe", {}, {}, stage)
        except Exception as error:  # noqa: BLE001 - looked at below
            raised.append(error)

    monkeypatch.setattr(manager, "_spawn_helper", leave_it)
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(20)

    assert not asking.is_alive(), "the host waits for good"
    [error] = raised
    if name == "out.tar.gz":
        # Which puts the job on record as failed, and not as one without any files.
        assert isinstance(error, UnsafeArchiveError)
        assert list(tmp_path.glob("data/hpc-staging/*")) == []
    else:
        assert (error.error_kind, error.sandbox_id) == ("unknown_state", None)


def test_an_id_that_is_no_text_does_not_hide_what_happened(host_side, monkeypatch):
    """Whoever called got a ``UnicodeDecodeError``, and not that a sandbox may be there."""
    manager, prov, stage = host_side

    def spawn(*_args):
        (stage / "sandbox_id").write_bytes(b"\xff")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(manager, "_spawn_helper", spawn)
    with pytest.raises(ComputeError, match="without a reply") as told:
        manager._run_helper(prov, "create", {}, {}, stage)
    assert told.value.indeterminate


def _with_a_job_that_is_over(folders):
    session = folders("ws")
    job_id = session.submit({**_JOB, "command": "echo 42 > out/answer.txt"})["job_id"]
    [made] = folders.sandboxes.iterdir()
    _until((made / "work" / job_id / ".phase").exists, "the job to end")
    return session, job_id


def test_results_that_cannot_be_opened_now_are_collected_later(folders, monkeypatch):
    """Too many files are open at the moment, say. The job went on record as one that had
    succeeded without any files, and nobody looked for them again."""
    session, job_id = _with_a_job_that_is_over(folders)
    open_ = os.open

    def too_many(path, *args, **how):
        if str(path).endswith("out.tar.gz"):
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), path)
        return open_(path, *args, **how)

    with monkeypatch.context() as patched:
        patched.setattr(os, "open", too_many)
        with pytest.raises(OSError, match=os.strerror(errno.EMFILE)):
            session.result({"job_id": job_id})

    result = session.result({"job_id": job_id})
    assert result["status"] == states.SUCCEEDED
    assert "answer.txt" in {Path(path).name for path in result["output_files"]}
    session.close({"provider": "byoc:folders"})


def _is_open_here(file: os.stat_result) -> bool:
    """Whether this process has a descriptor of that file, which may be deleted."""
    for fd in os.listdir("/dev/fd"):
        try:
            if os.path.samestat(os.fstat(int(fd)), file):
                return True
        except OSError:  # the one that they were listed with
            pass
    return False


def test_a_look_that_fails_does_not_keep_the_archive_open(folders, monkeypatch):
    """There is no room for the results, say. The next look tries again, so each would
    take one more descriptor for good. A deleted file that is open keeps its room, too,
    on a disk that is full."""
    session, job_id = _with_a_job_that_is_over(folders)
    files = {}

    def opened(stage, name):
        fd = _stage_open(stage, name)
        files[name] = os.fstat(fd)
        return fd

    def no_room(_job_id):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patched:
        patched.setattr("openai4s.compute.manager._stage_open", opened)
        patched.setattr(session, "_host_staging_dir", no_room)
        with pytest.raises(OSError, match=os.strerror(errno.ENOSPC)):
            session.result({"job_id": job_id})

    assert not _is_open_here(files["out.tar.gz"])
    assert session.result({"job_id": job_id})["status"] == states.SUCCEEDED
    session.close({"provider": "byoc:folders"})


def test_a_stage_directory_swapped_for_a_symlink_is_refused_not_entered(
    host_side, tmp_path, monkeypatch
):
    """Between one operation's helper exiting and the next one's starting, a
    process the first left running can remove the stage directory and put a
    symlink at its name. The second operation must not write where that leads,
    nor delete there."""
    manager, prov, stage = host_side
    sensitive = tmp_path / "Documents"
    sensitive.mkdir()
    names = ("req.json", "reply.json", "sandbox_id")
    mine = {name: f"PRIVATE {name}" for name in names}
    for name, content in mine.items():
        (sensitive / name).write_text(content)

    monkeypatch.setattr(manager, "_spawn_helper", _fake_spawn_writing_ok)
    manager._run_helper(prov, "probe", {}, {}, stage)  # an ordinary first operation

    shutil.rmtree(
        stage
    )  # what a process the first operation's helper left running does
    stage.symlink_to(sensitive)

    with pytest.raises(ComputeError) as refused:
        manager._run_helper(prov, "create", {}, {}, stage)

    assert refused.value.indeterminate is False
    assert {path.name: path.read_text() for path in sensitive.iterdir()} == mine
