"""A sandbox provider that runs in Docker finds it from behind the macOS boundary.

The boundary hides the home folder, and Docker Desktop keeps what its command needs
in there: often the command itself, and always the configuration that says where the
daemon listens. So with the shipped settings the nvidia provider said that Docker is
not installed, or that nothing answers at the address where Docker Desktop is not.
Where both were found, the image could not be pulled: a command that sees no
configuration asks the keychain for a password, and that is closed in there as well.

Who can talk to Docker can have it mount the home folder. So only the helper of that
provider can, and nobody else can read the password that a `docker login` leaves in
its settings.

The manager, the helper, the provider and the boundary are the shipped ones here.
Docker is a stand-in that takes its settings the way the real command does, and
listens where the real one does. Where the real one is installed, it is asked too.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute import docker_cli, states
from openai4s.compute.manager import ComputeError, _exchange_dir
from openai4s.security import byoc_confinement, sandbox
from tests.test_compute_exchange_dir import (  # noqa: F401  (fixture reuse)
    _Docker,
    _Request,
    _submit,
    _wait_for_the_end,
    agent,
    confinement,
    home,
)

macos_only = pytest.mark.skipif(
    sys.platform != "darwin" or not byoc_confinement.available()[0],
    reason="needs the macOS boundary",
)

#: The command, in what matters here: where it finds the daemon, and whom it asks for
#: a password before it pulls an image. What it says is what Docker's says.
_COMMAND = """\
#!{python}
import hashlib, json, os, shutil, socket, subprocess, sys
from pathlib import Path

args, folder = sys.argv[1:], Path(os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker")
try:
    config = json.loads((folder / "config.json").read_text())
except OSError as error:
    config = {{}}
    if not isinstance(error, FileNotFoundError):
        print("WARNING: Error loading config file:", error, file=sys.stderr)

address = os.environ.get("DOCKER_HOST")
context = os.environ.get("DOCKER_CONTEXT") or config.get("currentContext")
if not address and context:
    meta = folder / "contexts/meta" / hashlib.sha256(context.encode()).hexdigest() / "meta.json"
    try:
        address = json.loads(meta.read_text())["Endpoints"]["docker"]["Host"]
    except OSError as error:
        sys.exit(f"Failed to initialize: unable to resolve docker endpoint: {{error}}")
address = address or {default!r}
daemon = socket.socket(socket.AF_UNIX)
try:
    if address == {nowhere!r}:
        raise FileNotFoundError(2, "No such file or directory")
    daemon.connect(address.removeprefix("unix://"))
except OSError as error:
    sys.exit(f"failed to connect to the docker API at {{address}}: {{error}}")

store = config.get("credsStore")
if not (store or config.get("auths") or config.get("credHelpers")):
    store = "osxkeychain"
if args[0] == "run" and shutil.which(f"docker-credential-{{store}}"):
    asked = subprocess.run([f"docker-credential-{{store}}", "get"], capture_output=True)
    if asked.stdout != b"credentials not found in native keychain\\n":
        sys.exit(f"docker: error getting credentials - err: exit status 1, out: {{asked.stdout}}")

sent = sys.stdin.buffer.read() if "tar -x" in args[-1] else b""
with daemon:
    daemon.sendall(json.dumps(args).encode() + b"\\n" + sent)
    daemon.shutdown(socket.SHUT_WR)
    answer = daemon.makefile("rb")
    code, says = json.loads(answer.readline())
    sys.stdout.buffer.write(answer.read())
sys.stderr.write(says)
sys.exit(code)
"""

#: Where the command looks for a daemon that nothing else leads to. Not in these tests:
#: there may be a real one.
_NOWHERE = "unix:///var/run/docker.sock"

#: The keychain. It is in the home folder, and it knows no password.
_KEYCHAIN = """\
#!/bin/sh
if [ -r "$HOME/Library/Keychains/login.keychain-db" ]; then
  echo "credentials not found in native keychain"
else
  echo "One or more parameters passed to the function were not valid. (-50)"
fi
exit 1
"""


def _add_context(folder: Path, name: str, content: str) -> None:
    """The way the command stores one: in a folder that is named by a hash."""
    kept = folder / "contexts" / "meta" / hashlib.sha256(name.encode()).hexdigest()
    kept.mkdir(parents=True)
    (kept / "meta.json").write_text(content, encoding="utf-8")


def _add_tls(folder: Path, name: str, files: dict[str, str]) -> None:
    kept = folder / "contexts" / "tls" / hashlib.sha256(name.encode()).hexdigest()
    (kept / "docker").mkdir(parents=True)
    for file, content in files.items():
        (kept / "docker" / file).write_text(content)


def _context(name: str, address: str) -> str:
    docker = {"Host": address, "SkipTLSVerify": False}
    metadata = {"Description": "Docker Desktop", "GODEBUG": "x509negativeserial=1"}
    return json.dumps(
        {"Name": name, "Metadata": metadata, "Endpoints": {"docker": docker}}
    )


# --------------------------------------------------------------------------
# a job
# --------------------------------------------------------------------------


@pytest.fixture
def installed():
    """How Docker Desktop is installed."""
    return "for the user"


@pytest.fixture
def folder_for_sockets():
    """The path of a socket can have about a hundred bytes. `tmp_path` leaves too few."""
    with tempfile.TemporaryDirectory(dir="/tmp") as made:
        yield Path(made).resolve()


@pytest.fixture
def docker(tmp_path, home, installed, folder_for_sockets, monkeypatch):  # noqa: F811
    """Docker Desktop, with the daemon started."""
    listens = folder_for_sockets / "docker.sock"
    with (
        _Docker(tmp_path) as daemon,
        socketserver.ThreadingUnixStreamServer(str(listens), _Request) as server,
    ):
        server.answer = daemon.answer
        serving = threading.Thread(target=server.serve_forever)
        serving.start()
        address = f"unix://{listens}"
        default = None
        found_in = home / ".docker" / "bin"
        if installed == "for everyone":
            # With a password, it also puts a link to the socket where every client
            # looks for one.
            found_in, default = tmp_path / "usr" / "local" / "bin", address
        found_in.mkdir(parents=True)
        application = tmp_path / "Docker.app" / "Contents" / "Resources" / "bin"
        application.mkdir(parents=True)
        command = _COMMAND.format(
            python=sys.executable, default=default or _NOWHERE, nowhere=_NOWHERE
        )
        for name, script in {
            "docker": command,
            "docker-credential-desktop": _KEYCHAIN,
            "docker-credential-osxkeychain": _KEYCHAIN,
        }.items():
            (application / name).write_text(script, encoding="utf-8")
            (application / name).chmod(0o755)
            (found_in / name).symlink_to(application / name)
        keychain = home / "Library" / "Keychains" / "login.keychain-db"
        keychain.parent.mkdir(parents=True)
        keychain.touch()
        settings = home / ".docker"
        settings.mkdir(exist_ok=True)
        (settings / "config.json").write_text(
            '{"auths": {}, "credsStore": "desktop", "currentContext": "desktop-linux"}'
        )
        _add_context(settings, "desktop-linux", _context("desktop-linux", address))
        # And nothing after it: whoever does not find this one must not find a real one.
        monkeypatch.setenv("PATH", f"{found_in}:/usr/bin:/bin")
        for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"):
            monkeypatch.delenv(name, raising=False)
        yield daemon
        server.shutdown()
        serving.join()


@pytest.mark.parametrize(
    "installed, confinement",
    [
        ("for the user", "off"),
        pytest.param("for the user", "enforce", marks=macos_only),
        pytest.param("for everyone", "enforce", marks=macos_only),
    ],
)
def test_a_job_runs_in_docker_desktop(agent, docker):  # noqa: F811
    job = _submit(agent, "echo 42 > out/answer.txt")
    _wait_for_the_end(docker, job)
    result = agent.result({"job_id": job})
    assert result["status"] == states.SUCCEEDED
    [answer] = [p for p in result["output_files"] if p.endswith("answer.txt")]
    assert Path(answer).read_text() == "42\n"

    runs = "for i in $(seq 600); do [ -e run.sh ] && sleep 0.1; done"
    assert agent.cancel({"job_id": _submit(agent, runs)}) == {"status": "cancelled"}
    assert list(docker.containers.iterdir()) == []


# --------------------------------------------------------------------------
# what the helper is told
# --------------------------------------------------------------------------


@pytest.fixture
def stage(tmp_path):
    """The directory of one operation."""
    made = tmp_path / "stage"
    made.mkdir()
    return made


def _write(folder: Path, config: str | bytes | None, contexts: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if config is not None:
        content = config.encode() if isinstance(config, str) else config
        (folder / "config.json").write_bytes(content)
    for name, content in contexts.items():
        _add_context(folder, name, content)


def _files(folder: Path) -> dict[str, str]:
    return {
        str(path.relative_to(folder)): path.read_text("utf-8")
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_the_helper_learns_of_the_context_in_use_and_of_no_secret(
    home,  # noqa: F811
    stage,
):
    settings = home / ".docker"
    config = {
        "auths": {"nvcr.io": {"auth": "SECRET-auth"}},
        "credHelpers": {"ghcr.io": "SECRET-helper"},
        "credsStore": "desktop",
        "currentContext": "cluster",
        "HttpHeaders": {"X-Meta-Token": "SECRET-header"},
        "proxies": {"default": {"httpProxy": "http://me:SECRET-proxy@proxy.invalid"}},
    }
    needed = {
        "Name": "cluster",
        "Metadata": {"GODEBUG": "x509negativeserial=1"},
        "Endpoints": {
            "docker": {"Host": "tcp://cluster.invalid:2376", "SkipTLSVerify": True}
        },
    }
    in_use = json.loads(json.dumps(needed))
    in_use["Metadata"]["Description"] = "SECRET-note"
    # What the command of 20.10 made of `--kubernetes`.
    in_use["Endpoints"]["kubernetes"] = {
        "Host": "https://cluster.invalid:6443",
        "SkipTLSVerify": False,
        "AuthProvider": {"name": "oidc", "config": {"id-token": "SECRET-token"}},
        "usernamePassword": {"username": "me", "password": "SECRET-password"},
    }
    other = _context("other", "ssh://SECRET-user@other.invalid")
    contexts = {"cluster": json.dumps(in_use), "other": other}
    _write(settings, json.dumps(config), contexts)
    named = hashlib.sha256(b"cluster").hexdigest()
    _add_tls(
        settings,
        "cluster",
        {"ca.pem": "an authority", "cert.pem": "SECRET-name", "key.pem": "SECRET-key"},
    )

    told = docker_cli.confined_settings({"PATH": "/usr/bin"}, stage)

    assert set(told) == {"DOCKER_CONFIG"}
    assert Path(told["DOCKER_CONFIG"]).parent == stage
    files = _files(Path(told["DOCKER_CONFIG"]))
    assert json.loads(files.pop("config.json")) == {
        # Any address in here keeps the command from the keychain. This one is nobody's.
        "auths": {"none.invalid": {}},
        "currentContext": "cluster",
    }
    assert json.loads(files.pop(f"contexts/meta/{named}/meta.json")) == needed
    assert files == {f"contexts/tls/{named}/docker/ca.pem": "an authority"}


#: What can be in a configuration, and in the environment beside it. Then the context
#: that this leads to and the address, or None if the command refuses it.
_ONE, _OTHER, _THIRD = (f"tcp://127.0.0.1:{port}" for port in (1, 2, 3))
_TWO = {
    "desktop-linux": _context("desktop-linux", _ONE),
    "other": _context("other", _OTHER),
}
_CURRENT = '{"currentContext": "desktop-linux"}'
_FIRST, _SECOND = f"desktop-linux {_ONE}", f"other {_OTHER}"
_DEFAULT = f"default {_NOWHERE}"
_NESTED = "[" * 100_000
_CONFIGURATIONS = {
    "the current context": (_CURRENT, _TWO, {}, _FIRST),
    "another by its name": (_CURRENT, _TWO, {"DOCKER_CONTEXT": "other"}, _SECOND),
    "an address": (_CURRENT, _TWO, {"DOCKER_HOST": _THIRD}, f"default {_THIRD}"),
    "both": (
        _CURRENT,
        _TWO,
        {"DOCKER_HOST": _THIRD, "DOCKER_CONTEXT": "other"},
        f"default {_THIRD}",
    ),
    "both, but empty": (
        _CURRENT,
        _TWO,
        {"DOCKER_HOST": "", "DOCKER_CONTEXT": ""},
        _FIRST,
    ),
    "the default by its name": (
        _CURRENT,
        _TWO,
        {"DOCKER_CONTEXT": "default"},
        _DEFAULT,
    ),
    "no current one": ("{}", _TWO, {}, _DEFAULT),
    "no configuration": (None, {}, {}, _DEFAULT),
    "no configuration, but a name": (None, _TWO, {"DOCKER_CONTEXT": "other"}, _SECOND),
    "a name that is not in ASCII": (
        '{"currentContext": "本机"}',
        {"本机": _context("本机", _OTHER)},
        {},
        f"本机 {_OTHER}",
    ),
    "a current one that is gone": ('{"currentContext": "gone"}', _TWO, {}, None),
    "the name of one that is gone": (_CURRENT, _TWO, {"DOCKER_CONTEXT": "gone"}, None),
    "a broken context": ('{"currentContext": "b"}', {"b": "{"}, {}, None),
    # As a person may have written it. The command is not strict.
    "a name in lower case": (_CURRENT.lower(), _TWO, {}, _FIRST),
    "something after it": (f"\n{_CURRENT} // mine", _TWO, {}, _FIRST),
    "a byte that is not UTF-8": (
        b'{"title": "\xfc", "currentContext": "desktop-linux"}',
        _TWO,
        {},
        _FIRST,
    ),
    "null": ('{"currentContext": null}', _TWO, {}, _DEFAULT),
    "null in a context": (
        _CURRENT,
        {"desktop-linux": _TWO["desktop-linux"].replace("false", "null")},
        {},
        _FIRST,
    ),
    "a broken configuration": ("{", _TWO, {}, _DEFAULT),
    "a configuration that is a list": ("[]", _TWO, {}, _DEFAULT),
    "a current one that is a number": ('{"currentContext": 5}', _TWO, {}, _DEFAULT),
    "one that never ends": (_CURRENT[:-1] + f', "x": {_NESTED}', _TWO, {}, _DEFAULT),
}


@pytest.fixture(scope="module")
def real_docker():
    """The command, where it is installed. No test here needs its daemon."""
    found = shutil.which("docker")
    asked = [found, "--version"] if found else ["echo"]
    says = subprocess.run(asked, capture_output=True, text=True).stdout
    if not says.startswith("Docker version"):  # podman has one of this name too
        pytest.skip("needs the docker command")
    return found


@pytest.mark.parametrize("which", _CONFIGURATIONS)
def test_the_real_command_takes_the_same_daemon_as_in_a_terminal(
    real_docker,
    home,  # noqa: F811
    stage,
    which,
):
    config, contexts, variables, expected = _CONFIGURATIONS[which]
    _write(home / ".docker", config, contexts)
    terminal = {"PATH": os.environ["PATH"], "HOME": str(home), **variables}

    def takes(env: dict[str, str]) -> str | None:
        done = subprocess.run(
            [real_docker, "context", "inspect", "--format"]
            + ["{{.Name}} {{.Endpoints.docker.Host}}"],
            env=env,
            capture_output=True,
            text=True,
        )
        if done.returncode:
            assert "context" in done.stderr
            return None
        return done.stdout.strip()

    assert takes(terminal) == expected
    helper = {**terminal, **docker_cli.confined_settings(terminal, stage)}
    # A home folder that cannot be read has nothing to say.
    shutil.rmtree(home / ".docker")
    assert takes(helper) == expected


@pytest.mark.parametrize(
    "files, begins",
    [
        (["ca.pem", "cert.pem", "key.pem"], b"\x16\x03"),
        (["cert.pem", "key.pem"], b"\x16\x03"),
        (None, b"HE"),  # of `HEAD /_ping`
    ],
    ids=["with an authority", "without one", "no TLS"],
)
@pytest.mark.parametrize("who", ["the user", "the helper"])
def test_the_real_command_keeps_to_tls(
    real_docker,
    home,  # noqa: F811
    stage,
    tmp_path,
    files,
    begins,
    who,
):
    """The key stays in the home folder, so the daemon may refuse. But the command must
    not go on without TLS: anybody on the way could then take the daemon's place."""
    if (openssl := shutil.which("openssl")) is None:
        pytest.skip("needs openssl for a certificate")
    with socket.create_server(("127.0.0.1", 0)) as daemon:
        daemon.settimeout(20)
        address = f"tcp://127.0.0.1:{daemon.getsockname()[1]}"
        contexts = {"cluster": _context("cluster", address)}
        _write(home / ".docker", '{"currentContext": "cluster"}', contexts)
        if files is not None:
            subprocess.run(
                [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
                + ["-subj", "/CN=127.0.0.1", "-keyout", "key.pem", "-out", "cert.pem"],
                cwd=tmp_path,
                check=True,
                capture_output=True,
            )
            shutil.copy(tmp_path / "cert.pem", tmp_path / "ca.pem")
            _add_tls(
                home / ".docker",
                "cluster",
                {name: (tmp_path / name).read_text() for name in files},
            )
        env = {"PATH": os.environ["PATH"], "HOME": str(home)}
        if who == "the helper":
            env |= docker_cli.confined_settings(env, stage)
        nowhere = subprocess.DEVNULL
        command = subprocess.Popen(
            [real_docker, "version"], env=env, stdout=nowhere, stderr=nowhere
        )
        try:
            connection, _ = daemon.accept()
            with connection:
                assert connection.recv(2) == begins
        finally:
            command.kill()
            command.wait()


@pytest.mark.parametrize("variables", [{}, {"DOCKER_HOST": _THIRD}], ids=str)
@pytest.mark.parametrize("who", ["the user", "the helper"])
def test_the_real_command_asks_no_keychain(
    real_docker,
    home,  # noqa: F811
    stage,
    tmp_path,
    variables,
    who,
):
    """`docker logout` needs no daemon, and asks where a password would be kept."""
    programs = tmp_path / "programs"
    programs.mkdir()
    for store in ("osxkeychain", "secretservice", "pass"):
        program = programs / f"docker-credential-{store}"
        program.write_text(f'#!/bin/sh\necho "$1" >> "{tmp_path}/asked"\n')
        program.chmod(0o755)
    env = {"PATH": f"{programs}:/usr/bin:/bin", "HOME": str(home), **variables}
    if who == "the helper":
        env |= docker_cli.confined_settings(env, stage)

    subprocess.run([real_docker, "logout", "nvcr.io"], env=env, capture_output=True)

    assert (tmp_path / "asked").exists() is (who == "the user")


def test_tls_files_that_cannot_be_read_are_not_taken_for_none(
    home,  # noqa: F811
    stage,
):
    """A context that was made with `sudo`, say. In plain text the command would trust
    whoever answers. With the folder there and nothing in it, it trusts nobody."""
    settings = home / ".docker"
    _write(settings, _CURRENT, _TWO)
    _add_tls(settings, "desktop-linux", {"ca.pem": "an authority"})
    [kept] = (settings / "contexts" / "tls").iterdir()
    kept.chmod(0)
    try:
        told = docker_cli.confined_settings({}, stage)
    finally:
        kept.chmod(0o700)
    own = Path(told["DOCKER_CONFIG"])
    assert (own / "contexts" / "tls" / kept.name / "docker").is_dir()


def test_a_configuration_that_cannot_be_read_costs_no_job(home, stage):  # noqa: F811
    """In a terminal the command warns, and goes on without one."""
    (home / ".docker" / "config.json").mkdir(parents=True)
    own = docker_cli.confined_settings({}, stage)["DOCKER_CONFIG"]
    assert list(_files(Path(own))) == ["config.json"]


def test_a_configuration_that_can_be_read_is_left_alone(
    home,  # noqa: F811
    stage,
    tmp_path,
):
    """Somebody has put it outside of the home folder, with the passwords and keys
    that a provider is meant to have."""
    _write(tmp_path / "elsewhere", _CURRENT, _TWO)
    env = {"PATH": "/usr/bin", "DOCKER_CONFIG": str(tmp_path / "elsewhere")}
    assert docker_cli.confined_settings(env, stage) == {}
    assert list(stage.iterdir()) == []


@pytest.mark.parametrize(
    "where", ["in the home folder", "by a link", "by a link in it"]
)
def test_a_configuration_kept_somewhere_else(
    home,  # noqa: F811
    stage,
    tmp_path,
    where,
):
    folder = named = home / "settings"
    if where == "by a link":
        named = tmp_path / "link"
        named.symlink_to(folder)
    elif where == "by a link in it":
        folder = tmp_path / "elsewhere"
        named.symlink_to(folder)
    _write(folder, _CURRENT, _TWO)

    told = docker_cli.confined_settings({"DOCKER_CONFIG": str(named)}, stage)

    made = json.loads((Path(told["DOCKER_CONFIG"]) / "config.json").read_text())
    assert made["currentContext"] == "desktop-linux"


def test_the_next_operation_starts_afresh(home, stage):  # noqa: F811
    """It can have the same directory. What a `docker login` of the one before has
    left there is not used, and what the user has changed since is seen."""
    _write(home / ".docker", _CURRENT, _TWO)
    before = Path(docker_cli.confined_settings({}, stage)["DOCKER_CONFIG"])
    (before / "config.json").write_text('{"auths": {"nvcr.io": {"auth": "SECRET"}}}')
    (home / ".docker" / "config.json").write_text('{"currentContext": "other"}')

    made = Path(docker_cli.confined_settings({}, stage)["DOCKER_CONFIG"])

    files = _files(made)
    assert "SECRET" not in files["config.json"]
    assert json.loads(files.pop("config.json"))["currentContext"] == "other"
    assert [json.loads(text)["Name"] for text in files.values()] == ["other"]


def test_no_link_of_an_earlier_helper_is_followed(
    home,  # noqa: F811
    stage,
    monkeypatch,
):
    """What it has left running can write in the directory of the operation as well.
    Here it is as quick as can be: every folder has its links from the start."""
    _write(home / ".docker", _CURRENT, _TWO)
    _add_tls(home / ".docker", "desktop-linux", {"ca.pem": "an authority"})
    mine = home / "mine"
    mine.write_text("of the user")
    make = os.mkdir

    def make_with_links(path, *args, **kwargs):
        make(path, *args, **kwargs)
        if Path(path).is_relative_to(stage):
            for name in ("config.json", "meta.json", "ca.pem"):
                Path(path, name).symlink_to(mine)

    monkeypatch.setattr(os, "mkdir", make_with_links)
    told = docker_cli.confined_settings({}, stage)

    assert mine.read_text() == "of the user"
    assert len(_files(Path(told["DOCKER_CONFIG"]))) == 3
    assert list(stage.parent.glob("docker-*")) == []


# --------------------------------------------------------------------------
# where the command is
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "links, then",
    [
        # Docker Desktop for one user, OrbStack and Rancher Desktop.
        (["home/.docker/bin/docker", "app/docker"], ["app"]),
        (["home/bin/docker", "home/.docker/bin/docker", "app/docker"], ["app"]),
        (["bin/docker", "home/.docker/bin/docker", "app/docker"], ["app"]),
        # It is found without help.
        (["bin/docker", "app/docker"], []),
        (["bin/docker"], []),
        # Nothing helps: the file itself is hidden, or it has another name.
        (["home/bin/docker"], []),
        (["home/bin/docker", "home/app/docker"], []),
        (["home/bin/docker", "app/podman"], []),
    ],
    ids=" to ".join,
)
def test_the_folder_that_the_command_is_really_in(
    home,  # noqa: F811
    stage,
    tmp_path,
    links,
    then,
):
    """Each is a link to the next one, and the last one is the command."""
    for name in links:
        (tmp_path / name).parent.mkdir(parents=True)
    for name, to in zip(links, links[1:]):
        (tmp_path / name).symlink_to(tmp_path / to)
    command = tmp_path / links[-1]
    command.write_text("#!/bin/sh\n")
    command.chmod(0o755)
    for folder in ("first", "last"):
        (tmp_path / folder).mkdir()
    (tmp_path / "last" / "docker").symlink_to(command)  # not the one that is run
    before = [str(tmp_path / "first"), "", str((tmp_path / links[0]).parent)]
    after = [str(tmp_path / "last")]
    path = os.pathsep.join(before + after)

    told = docker_cli.confined_settings({"PATH": path}, stage)

    expected = before + [str(tmp_path / folder) for folder in then] + after
    assert told.get("PATH", path).split(os.pathsep) == expected


def test_a_script_in_the_home_folder_does_not_hide_docker_desktop(
    home,  # noqa: F811
    stage,
    tmp_path,
):
    """The helper cannot start the script, and goes on along `PATH`."""
    for command in (home / "bin" / "docker", tmp_path / "app" / "docker"):
        command.parent.mkdir()
        command.write_text("#!/bin/sh\n")
        command.chmod(0o755)
    (home / ".docker" / "bin").mkdir(parents=True)
    (home / ".docker" / "bin" / "docker").symlink_to(command)
    path = f"{home}/bin:{home}/.docker/bin"

    told = docker_cli.confined_settings({"PATH": f"{path}:/usr/bin"}, stage)

    assert told["PATH"] == f"{path}:{tmp_path}/app:/usr/bin"


@pytest.mark.parametrize("env", [{}, {"PATH": ""}, {"PATH": "/nonexistent"}])
def test_no_command_no_change(home, stage, env):  # noqa: F811
    assert set(docker_cli.confined_settings(env, stage)) == {"DOCKER_CONFIG"}


def test_the_application_looks_where_docker_desktop_puts_it(
    home,  # noqa: F811
    tmp_path,
):
    """The Finder starts it with a bare `PATH`. This is its launcher, with a
    stand-in for the Python in the bundle, which says what `PATH` it was given."""
    build = Path(__file__).resolve().parents[1] / "scripts" / "build_macos_dmg.sh"
    text = build.read_text("utf-8").split("<<'LAUNCHER'\n")[1].split("\nLAUNCHER\n")[0]
    contents = tmp_path / "OpenAI4S.app" / "Contents"
    python = contents / "Resources" / "runtime" / "bin" / "python3"
    launcher = contents / "MacOS" / "OpenAI4S"
    for file, script in {
        launcher: text,
        # The first question is whether it is already running.
        python: '#!/bin/sh\n[ "$1" = - ] && exit 1\necho "$PATH"\n',
    }.items():
        file.parent.mkdir(parents=True)
        file.write_text(script, encoding="utf-8")
        file.chmod(0o755)
    data = tmp_path / "data"
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "OPENAI4S_DATA_DIR": str(data)}

    subprocess.run([launcher], env=env, check=True, timeout=30)

    folders = (data / "logs" / "app.out").read_text().strip().split(":")
    assert folders[0] == str(python.parent)
    found = folders.index(str(home / ".docker" / "bin"))
    assert folders.index("/usr/local/bin") < folders.index("/opt/homebrew/bin") < found


# --------------------------------------------------------------------------
# which helper is told
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "platform, provider, confinement, outcomes, told",
    [
        ("darwin", "nvidia", "auto", [0], [True]),
        ("darwin", "nvidia", "enforce", [0], [True]),
        # It reads the user's own configuration.
        ("darwin", "nvidia", "off", [0], [False]),
        # So does one that is started again because the boundary did not hold.
        ("darwin", "nvidia", "auto", [71, 0], [True, False]),
        # No Docker, nothing to know about the user's.
        ("darwin", "modal", "auto", [0], [False]),
        # It says of itself that it is the one, and that it needs Docker.
        ("darwin", "mine", "auto", [0], [False]),
        # Here the boundary hides the daemon on purpose.
        ("linux", "nvidia", "auto", [0], [False]),
    ],
)
def test_which_helper_is_told(
    agent,  # noqa: F811
    docker,
    home,  # noqa: F811
    stage,
    monkeypatch,
    platform,
    provider,
    confinement,  # noqa: F811
    outcomes,
    told,
):
    skills = Path(__file__).resolve().parents[1] / "skills"
    folder = skills / f"remote-compute-{provider}"
    meta = {"id": "nvidia", "needs_docker": True, "docker": True}
    if provider != "mine":
        meta = json.loads((folder / "provider.json").read_text("utf-8"))
    started, left, open_to_docker = [], list(outcomes), []

    def spawn(argv, creds, env, deadline, op, stage):
        started.append(env)
        if "DOCKER_CONFIG" in env:
            (Path(env["DOCKER_CONFIG"]) / "config.json").write_text("a password")
        (stage / "reply.json").write_text('{"ok": true}')
        return SimpleNamespace(returncode=left.pop(0))

    def wrap(argv, stage, *, read_paths, docker):
        open_to_docker.append(docker)
        return argv

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(byoc_confinement, "wrap", wrap)
    monkeypatch.setattr(agent, "_spawn_helper", spawn)
    prov = {"provider_py": str(folder / "provider.py"), "meta": meta}
    assert agent._run_helper(prov, "probe", {}, {}, stage) == {"ok": True}

    assert open_to_docker == ([] if confinement == "off" else told[:1])
    # A login does not outlive the helper, though its directory may.
    assert sorted(file.name for file in stage.iterdir()) == ["reply.json", "req.json"]
    application = str(Path(shutil.which("docker")).resolve().parent)
    for env, was_told in zip(started, told, strict=True):
        assert ("DOCKER_CONFIG" in env) is was_told
        assert (application in env["PATH"].split(os.pathsep)) is was_told
        if not was_told:
            assert env["PATH"] == os.environ["PATH"]


# --------------------------------------------------------------------------
# what the boundary closes to everybody else
# --------------------------------------------------------------------------

#: Listens on the first path, connects to each of them, and says which of them took it.
_CONNECT = """\
import socket, sys
own = socket.socket(socket.AF_UNIX)
own.bind(sys.argv[1])
own.listen()
for path in sys.argv[1:]:
    with socket.socket(socket.AF_UNIX) as client:
        try:
            client.connect(path)
            print("connected")
        except PermissionError:
            print("refused")
"""


@macos_only
@pytest.mark.parametrize("given, then", [(True, "connected"), (False, "refused")])
def test_only_who_is_given_docker_can_connect_to_it(
    folder_for_sockets, monkeypatch, given, then
):
    """Docker Desktop listens in the home folder, others elsewhere, and there may be a
    link. The system's own socket, for the address of a host, is open to every helper,
    and so is what it listens on itself.
    """
    home = folder_for_sockets / "home"  # noqa: F811
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(folder_for_sockets))
    paths = [home / "docker.sock", folder_for_sockets / "docker.sock"]
    link = folder_for_sockets / "link.sock"
    link.symlink_to(paths[0])
    listening = [socket.socket(socket.AF_UNIX) for _ in paths]
    try:
        for each, path in zip(listening, paths, strict=True):
            each.bind(str(path))
            each.listen()
        with _exchange_dir() as stage:  # noqa: F811
            system = "/var/run/mDNSResponder"
            names = [str(p) for p in (stage / "own.sock", system, *paths, link)]
            done = subprocess.run(
                byoc_confinement.wrap(
                    [sys.executable, "-I", "-c", _CONNECT, *names], stage, docker=given
                ),
                capture_output=True,
                text=True,
                timeout=60,
            )
    finally:
        for each in listening:
            each.close()
    assert done.stdout.split() == ["connected"] * 2 + [then] * 3, done.stderr


#: Reads a file: as it is, after the folder that is named has another name, and after the
#: folder around that has one. Then everything is as before.
_READ = """\
import os, sys

def look(file):
    try:
        print(open(file).read())
    except PermissionError:
        print("refused")

file, folder = sys.argv[1:]
look(file)
for old in (folder, os.path.dirname(folder)):
    new = os.path.join(os.path.dirname(old), "renamed")
    try:
        os.rename(old, new)
    except PermissionError:
        print("refused")
    else:
        look(new + file.removeprefix(old))
        os.rename(new, old)
"""


@macos_only
@pytest.mark.parametrize("temporary", ["elsewhere", "ws/tmp", "tree/tmp"])
def test_nobody_else_reads_what_a_login_has_saved(
    home, tmp_path, monkeypatch, temporary  # noqa: F811
):
    """No Cell, also if the daemon keeps its temporary files in the workspace, where a
    Cell may rename. And not the helper of another operation, also if they are in a tree
    that it may read."""
    folder = tmp_path / temporary
    folder.mkdir(parents=True)
    (tmp_path / "ws").mkdir(exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    readable = (*byoc_confinement.runtime_read_paths(), str(tmp_path / "tree"))
    cell = sandbox.create_kernel_sandbox(tmp_path / "ws", mode="enforce")
    try:
        with _exchange_dir() as own, _exchange_dir() as other:
            told = docker_cli.confined_settings({}, own)
            config = Path(told["DOCKER_CONFIG"], "config.json")
            config.write_text("a password")
            look = [sys.executable, "-I", "-c", _READ, str(config), str(own)]
            says = {
                who: subprocess.run(argv, capture_output=True, text=True, timeout=60)
                for who, argv in {
                    "its own helper": byoc_confinement.wrap(look, own),
                    "another": byoc_confinement.wrap(look, other, read_paths=readable),
                    "a Cell": cell.wrap_command(look),
                }.items()
            }
            assert config.read_text() == "a password"
    finally:
        cell.close()
    assert says.pop("its own helper").stdout.splitlines()[0] == "a password"
    for who, done in says.items():
        assert done.stdout.split() == ["refused"] * 3, (who, done.stderr)


def test_no_room_for_the_configuration_no_job(agent, docker, monkeypatch):  # noqa: F811
    """Nothing has begun yet, so there is nothing that could be running."""

    def full(env, stage):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(byoc_confinement, "wrap", lambda argv, stage, **kw: argv)
    monkeypatch.setattr(docker_cli, "confined_settings", full)

    with pytest.raises(ComputeError, match="could not be started.*No space") as refused:
        _submit(agent, "true")

    assert refused.value.indeterminate is False
    assert docker.asked == []
    [row] = agent._store.compute_jobs_for_owner(agent._owner_key)
    assert row["status"] == states.FAILED
    assert agent.status({})["live"] == 0
