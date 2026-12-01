"""G-76: the in-namespace bridge a bubblewrap kernel reaches the proxy through.

`security/egress_bridge.py` runs inside the sandbox in front of the worker:
it binds a loopback port in the (private) network namespace, forks one
forwarder to the proxy's unix socket, and execs the worker in place. These
tests run it on the host itself, with no sandbox, so they hold on macOS and
Linux alike; the last one runs a real kernel under real bubblewrap where the
host has one, and skips otherwise. No real network: the proxy's resolver and
connector route the allowlisted name to a local listener.
"""

from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from openai4s import egress
from openai4s.security import egress_proxy as ep
from openai4s.security.sandbox import egress_bridge_prefix

PUBLIC = "93.184.216.34"


@pytest.fixture(autouse=True)
def _ask(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    yield
    egress.reset_grants()


class _Origin:
    def __init__(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = b"hello from upstream"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return None

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def proxy():
    origin = _Origin()

    def resolver(host, port):
        if host == "pypi.org":
            return [PUBLIC]
        raise socket.gaierror("unknown in test")

    def connector(address, timeout):
        return socket.create_connection(("127.0.0.1", origin.port), timeout=timeout)

    server = ep.EgressProxy(resolver=resolver, connector=connector)
    lease = server.issue()
    try:
        yield server, lease, server.unix_socket()
    finally:
        server.close()
        origin.close()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _env(lease, port):
    url = f"http://openai4s:{lease.token}@127.0.0.1:{port}"
    return {"PATH": os.defpath, "HTTP_PROXY": url, "http_proxy": url}


_CLIENT = (
    "import os, urllib.request\n"
    "print(os.getpid())\n"
    "print(urllib.request.urlopen('http://pypi.org/x', timeout=15).read().decode())\n"
)


def test_the_unix_socket_is_private_and_still_needs_the_token(proxy):
    server, lease, path = proxy
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(path)
        sock.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
        assert sock.recv(64).startswith(b"HTTP/1.1 407")


def test_the_bridge_relays_to_the_proxy_and_execs_the_worker_in_place(proxy):
    _server, lease, path = proxy
    port = _free_port()
    process = subprocess.Popen(
        [*egress_bridge_prefix(path, port), sys.executable, "-I", "-c", _CLIENT],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(lease, port),
        text=True,
    )
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0, err
    lines = out.split()
    # The worker kept the PID its parent started: the single-user interrupt
    # path pins exactly that process.
    assert int(lines[0]) == process.pid
    assert "hello from upstream" in out


def test_the_forwarder_dies_with_the_worker(proxy):
    _server, lease, path = proxy
    port = _free_port()
    subprocess.run(
        [*egress_bridge_prefix(path, port), sys.executable, "-I", "-c", "pass"],
        env=_env(lease, port),
        capture_output=True,
        timeout=60,
        check=True,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return
        time.sleep(0.2)
    pytest.fail("the forwarder outlived its worker")


def test_a_bridge_that_cannot_bind_still_starts_the_worker(proxy):
    _server, lease, path = proxy
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        done = subprocess.run(
            [
                *egress_bridge_prefix(path, port),
                sys.executable,
                "-I",
                "-c",
                "print('worker ran')",
            ],
            env=_env(lease, port),
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert done.returncode == 0
    assert "worker ran" in done.stdout
    assert "egress bridge unavailable" in done.stderr


def test_a_malformed_bridge_command_is_refused():
    bridge = egress_bridge_prefix("/nonexistent.sock", 1)[:4]
    done = subprocess.run(
        [*bridge, "only-one-arg", "--", "true"], capture_output=True, timeout=60
    )
    assert done.returncode == 64


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs procfs")
def test_the_forwarder_holds_none_of_the_workers_pipes(proxy):
    """A protocol pipe kept open by the forwarder would hide the worker's
    exit from the Host's reader. Read the forwarder's descriptors directly."""

    _server, lease, path = proxy
    port = _free_port()
    probe = (
        "import os\n"
        "me = os.getpid()\n"
        "children = open(f'/proc/{me}/task/{me}/children').read().split()\n"
        "target = os.readlink('/proc/self/fd/1')\n"
        "fds = os.listdir(f'/proc/{children[0]}/fd')\n"
        "links = [os.readlink(f'/proc/{children[0]}/fd/{fd}') for fd in fds]\n"
        "print(len(children), target in links)\n"
    )
    done = subprocess.run(
        [*egress_bridge_prefix(path, port), sys.executable, "-I", "-c", probe],
        env=_env(lease, port),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["1", "False"]


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("bwrap"),
    reason="needs Linux bubblewrap",
)
def test_a_real_bubblewrap_cell_reaches_an_allowlisted_host_and_nothing_else(
    tmp_path, monkeypatch
):
    from openai4s.kernel import Kernel
    from openai4s.security.sandbox import SandboxUnavailableError

    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    origin = _Origin()

    def resolver(host, port):
        if host == "pypi.org":
            return [PUBLIC]
        raise socket.gaierror("unknown in test")

    def connector(address, timeout):
        return socket.create_connection(("127.0.0.1", origin.port), timeout=timeout)

    server = ep.EgressProxy(resolver=resolver, connector=connector)
    monkeypatch.setattr(ep, "_SHARED", server)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cell = (
        "import errno, json, os, socket, urllib.error, urllib.request\n"
        "out = {}\n"
        "out['allowed'] = urllib.request.urlopen('http://pypi.org/x', timeout=15)"
        ".read().decode()\n"
        "try:\n"
        "    urllib.request.urlopen('http://evil.example/', timeout=15)\n"
        "    out['denied'] = None\n"
        "except urllib.error.HTTPError as exc:\n"
        "    out['denied'] = exc.code\n"
        "sock = socket.socket()\n"
        "sock.settimeout(2)\n"
        "try:\n"
        "    sock.connect(('192.0.2.1', 443))\n"
        "    out['outside'] = 'connected'\n"
        "except OSError as exc:\n"
        "    out['outside'] = errno.errorcode.get(exc.errno, str(exc.errno))\n"
        "print(json.dumps(out))\n"
    )
    try:
        try:
            kernel = Kernel(cwd=str(workspace))
        except SandboxUnavailableError as exc:
            pytest.skip(f"bubblewrap cannot establish a boundary here: {exc}")
        with kernel:
            status = kernel.sandbox_status
            assert status["backend"] == "bubblewrap"
            assert status["network_policy"] == "blocked"
            assert status["egress_proxy"] == "on", status["detail"]
            result = kernel.execute(cell, origin="system")
            assert not result.get("error"), result
            import json

            out = json.loads(str(result.get("stdout")).strip().splitlines()[-1])
            assert out["allowed"] == "hello from upstream"
            assert out["denied"] == 403
            assert out["outside"] in {"ENETUNREACH", "EHOSTUNREACH", "ENETDOWN"}
    finally:
        server.close()
        origin.close()
