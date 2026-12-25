"""G-76: the kernel sandbox hands a local worker the Host egress proxy.

The offline half drives ``create_kernel_sandbox`` with an injected runner and
lease factory, on both platform branches. The macOS half runs a real worker
under the real Seatbelt profile: a Cell reaches an allowlisted host through
the proxy and is still refused a direct connection, on loopback and outside.
No real network: the proxy's resolver and connector route the allowlisted
name to a listener on this machine.
"""

from __future__ import annotations

import http.server
import json
import shutil
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

import openai4s.security.sandbox as sandbox_module
from openai4s import egress
from openai4s.security import egress_proxy as ep
from openai4s.security.sandbox import (
    build_seatbelt_profile,
    create_kernel_sandbox,
    egress_proxy_rule,
)

PUBLIC = "93.184.216.34"


@pytest.fixture(autouse=True)
def _posture(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    monkeypatch.setattr(sandbox_module.wsl, "is_wsl", lambda: False)
    sandbox_module._warned_details.clear()
    egress.reset_grants()
    yield
    egress.reset_grants()


# --------------------------------------------------------------------------- #
#  Profile text (no platform branch, so no platform guard)
# --------------------------------------------------------------------------- #


def test_the_profile_reopens_only_the_proxy_port_right_after_the_network_deny():
    lines = build_seatbelt_profile("/w", "/t", proxy_port=4242).splitlines()
    deny = lines.index("(deny network*)")
    assert lines[deny + 1] == '(allow network-outbound (remote tcp "localhost:4242"))'
    network_rules = [line for line in lines if "network" in line]
    # A specific deny after the allow would survive it; there is none, and
    # there is no second allowance.
    assert network_rules == [lines[deny], lines[deny + 1]]


def test_no_proxy_port_means_no_allowance_and_raw_network_needs_none():
    assert "network-outbound" not in build_seatbelt_profile("/w", "/t")
    raw = build_seatbelt_profile("/w", "/t", allow_raw_network=True, proxy_port=4242)
    assert "network" not in raw


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_an_out_of_range_proxy_port_is_refused(port):
    with pytest.raises(sandbox_module.SandboxConfigurationError):
        egress_proxy_rule(port)


# --------------------------------------------------------------------------- #
#  create_kernel_sandbox, both branches, injected runner
# --------------------------------------------------------------------------- #


class _Lease:
    def __init__(self, port=4242, token="tok-secret"):
        self.port = port
        self.token = token
        self.closed = False
        self.scope = None

    @property
    def url(self):
        return f"http://openai4s:{self.token}@127.0.0.1:{self.port}"

    def unix_socket(self):
        return "/run/openai4s-egress-test/proxy.sock"

    def close(self):
        self.closed = True


def _runner(calls, *, probe_ok=True):
    def run(command, **kwargs):
        calls.append((list(command), kwargs))
        source = " ".join(str(part) for part in command)
        if "proxy_answered" in source:
            checks = {
                "proxy_answered": probe_ok,
                "other_loopback_port_blocked": True,
                "external_tcp_blocked": True,
            }
        else:
            checks = {
                "network_blocked": True,
                "outside_write_blocked": True,
                "temp_write": True,
                "workspace_write": True,
            }
        ok = all(checks.values())
        return SimpleNamespace(
            returncode=0 if ok else 23,
            stdout=json.dumps({"ok": ok, "checks": checks}) + "\n",
            stderr="",
        )

    return run


def _seatbelt(tmp_path, calls, **kwargs):
    leases = []

    def factory(*, scope=None):
        lease = _Lease()
        lease.scope = scope
        leases.append(lease)
        return lease

    sandbox = create_kernel_sandbox(
        tmp_path,
        mode="enforce",
        platform_name="darwin",
        which=lambda name: "/usr/bin/sandbox-exec",
        runner=_runner(calls, probe_ok=kwargs.pop("probe_ok", True)),
        egress_lease_factory=factory,
        **kwargs,
    )
    return sandbox, leases


def test_a_seatbelt_kernel_that_asks_gets_a_measured_proxy(tmp_path):
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls, egress_proxy=True)
    try:
        assert sandbox.status.egress_proxy == "on"
        assert sandbox.status.network_policy == "blocked"
        assert "127.0.0.1:4242" in sandbox.status.detail
        assert "tok-secret" not in json.dumps(sandbox.status.to_dict())
        # Both the boundary self-test and the proxy probe ran under the
        # profile with the allowance, and the token never rode in argv.
        assert len(calls) == 2
        rule = egress_proxy_rule(4242)
        for command, kwargs in calls:
            profile = command[command.index("-p") + 1]
            assert rule in profile
            assert all("tok-secret" not in str(part) for part in command)
        assert "tok-secret" in calls[1][1]["input"]
        wrapped = sandbox.wrap_command(["python", "worker.py"])
        assert rule in wrapped[2]
        env = sandbox.apply_environment({"PATH": "/usr/bin"})
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            assert env[name] == leases[0].url
        assert "127.0.0.1" in env["NO_PROXY"]
    finally:
        sandbox.close()
    assert leases[0].closed


def test_a_failed_proxy_probe_leaves_todays_posture(tmp_path):
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls, egress_proxy=True, probe_ok=False)
    try:
        assert sandbox.status.egress_proxy == "unavailable"
        assert sandbox.status.enforced and sandbox.status.network_policy == "blocked"
        assert "Cells have no network" in sandbox.status.detail
        assert leases[0].closed
        assert "network-outbound" not in sandbox.wrap_command(["python"])[2]
        assert "HTTPS_PROXY" not in sandbox.apply_environment({})
    finally:
        sandbox.close()


def test_a_kernel_that_does_not_ask_is_unchanged(tmp_path):
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls)
    try:
        assert sandbox.status.egress_proxy == "off"
        assert leases == [] and len(calls) == 1
        assert "network-outbound" not in sandbox.wrap_command(["python"])[2]
        assert "cell network" not in sandbox.status.detail
    finally:
        sandbox.close()


def test_off_mode_starts_no_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls, egress_proxy=True)
    try:
        assert sandbox.status.egress_proxy == "off"
        assert "egress mode is off" in sandbox.status.detail
        assert leases == [] and len(calls) == 1
        assert "HTTPS_PROXY" not in sandbox.apply_environment({})
    finally:
        sandbox.close()


def test_raw_network_allowed_needs_no_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", "1")
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls, egress_proxy=True)
    try:
        assert sandbox.status.egress_proxy == "off"
        assert sandbox.status.network_policy == "raw_allowed"
        assert leases == []
    finally:
        sandbox.close()


def test_team_mode_gets_no_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    calls: list = []
    sandbox, leases = _seatbelt(tmp_path, calls, egress_proxy=True)
    try:
        assert sandbox.status.egress_proxy == "unsupported"
        assert "team mode" in sandbox.status.detail
        assert leases == []
    finally:
        sandbox.close()


def test_team_read_isolation_gets_no_proxy():
    state, reason = sandbox_module._egress_proxy_plan(
        requested=True,
        backend="seatbelt",
        allow_network=False,
        read_isolation=sandbox_module.KernelReadIsolation(roots=("/x",)),
    )
    assert state == "unsupported" and "team mode" in reason


def _bubblewrap(tmp_path, calls, *, probe_ok=True):
    leases: list = []

    def factory(*, scope=None):
        lease = _Lease()
        leases.append(lease)
        return lease

    sandbox = create_kernel_sandbox(
        tmp_path,
        mode="enforce",
        platform_name="linux",
        which=lambda name: "/usr/bin/bwrap",
        runner=_runner(calls, probe_ok=probe_ok),
        egress_proxy=True,
        egress_lease_factory=factory,
    )
    return sandbox, leases


def _after_separator(argv):
    return argv[argv.index("--") + 1 :]


def test_linux_bubblewrap_bridges_into_a_still_private_namespace(tmp_path):
    calls: list = []
    sandbox, leases = _bubblewrap(tmp_path, calls)
    try:
        assert sandbox.status.backend == "bubblewrap"
        assert sandbox.status.egress_proxy == "on"
        assert sandbox.status.network_policy == "blocked"
        assert "unix-socket bridge" in sandbox.status.detail
        # The probe ran behind the same bridge, in the same kind of private
        # namespace, before the worker was given it; the token stayed off argv.
        probe_argv, probe_kwargs = calls[1]
        assert "--unshare-net" in probe_argv
        inner = _after_separator(probe_argv)
        assert inner[1:3] == ["-I", "-S"]
        assert inner[3].endswith("egress_bridge.py")
        assert inner[4:7] == ["/run/openai4s-egress-test/proxy.sock", "4242", "--"]
        assert inner[-1] == "netns"
        assert all("tok-secret" not in str(part) for part in probe_argv)
        assert "tok-secret" in probe_kwargs["input"]
        argv = sandbox.wrap_command(["python", "worker.py"])
        assert "--unshare-net" in argv and "--share-net" not in argv
        command = _after_separator(argv)
        assert command[3].endswith("egress_bridge.py")
        assert command[-2:] == ["python", "worker.py"]
        env = sandbox.apply_environment({})
        assert env["HTTPS_PROXY"] == leases[0].url
    finally:
        sandbox.close()
    assert leases[0].closed


def test_a_failed_bridge_probe_leaves_linux_as_it_was(tmp_path):
    calls: list = []
    sandbox, leases = _bubblewrap(tmp_path, calls, probe_ok=False)
    try:
        assert sandbox.status.egress_proxy == "unavailable"
        assert "Cells have no network" in sandbox.status.detail
        assert leases[0].closed
        command = _after_separator(sandbox.wrap_command(["python", "worker.py"]))
        assert command == ["python", "worker.py"]
        assert not any("PROXY" in key for key in sandbox.apply_environment({}))
    finally:
        sandbox.close()


def test_wsl_gets_no_bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_module.wsl, "is_wsl", lambda: True)
    state, reason = sandbox_module._egress_proxy_plan(
        requested=True, backend="bubblewrap", allow_network=False, read_isolation=None
    )
    assert state == "unsupported" and "WSL" in reason
    assert ep.expected_cell_network(
        {"mode": "auto", "backend": "bubblewrap", "raw_network": False}
    ) == {
        "state": "none",
        "reason": "wsl_no_bridge",
        "if_self_test_fails": "open",
    }


def test_a_proxy_that_cannot_start_leaves_todays_posture(tmp_path):
    calls: list = []

    def broken(**_kwargs):
        raise OSError("no loopback")

    sandbox = create_kernel_sandbox(
        tmp_path,
        mode="enforce",
        platform_name="darwin",
        which=lambda name: "/usr/bin/sandbox-exec",
        runner=_runner(calls),
        egress_proxy=True,
        egress_lease_factory=broken,
    )
    try:
        assert sandbox.status.enforced
        assert sandbox.status.egress_proxy == "unavailable"
        assert "network-outbound" not in sandbox.wrap_command(["python"])[2]
    finally:
        sandbox.close()


def test_the_lease_scope_reads_the_kernels_dispatcher_late():
    class _Dispatcher:
        frame_id = None

    class _Kernel:
        dispatcher = _Dispatcher()

    kernel = _Kernel()
    scope = ep.owner_frame_scope(kernel)
    assert scope() is None
    kernel.dispatcher.frame_id = "root-1"
    assert scope() == "root-1"
    del kernel
    assert scope() is None


# --------------------------------------------------------------------------- #
#  The real Seatbelt boundary
# --------------------------------------------------------------------------- #


class _Origin:
    """HTTP on one port (stands in for an allowlisted host), echo on another."""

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

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.echo = socket.socket()
        self.echo.bind(("127.0.0.1", 0))
        self.echo.listen(8)
        self.echo_port = self.echo.getsockname()[1]
        threading.Thread(target=self._echo_loop, daemon=True).start()

    def _echo_loop(self):
        while True:
            try:
                conn, _ = self.echo.accept()
            except OSError:
                return
            conn.sendall(b"echo:" + conn.recv(1024))
            conn.close()

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.echo.close()


_CELL = r"""
import base64, errno, json, os, socket, subprocess, sys, urllib.error, urllib.parse, urllib.request
out = {"proxy_env": bool(os.environ.get("HTTPS_PROXY"))}
with urllib.request.urlopen("http://pypi.org/simple/", timeout=15) as response:
    out["allowed"] = response.read().decode()
try:
    urllib.request.urlopen("http://evil.example/collect", timeout=15)
    out["denied"] = None
except urllib.error.HTTPError as exc:
    out["denied"] = [exc.code, "request_network_access" in exc.read().decode()]
proxy = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
tunnel = socket.create_connection((proxy.hostname, proxy.port), timeout=15)
credential = base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
tunnel.sendall(
    f"CONNECT pypi.org:443 HTTP/1.1\r\nProxy-Authorization: Basic {credential}\r\n\r\nping".encode()
)
data = b""
while b"echo:" not in data:
    chunk = tunnel.recv(4096)
    if not chunk:
        break
    data += chunk
tunnel.close()
out["tunnel"] = data.split(b"\r\n", 1)[0].decode() + "|" + data.rsplit(b"\r\n", 1)[-1].decode()
def refused(address):
    sock = socket.socket()
    sock.settimeout(3)
    try:
        sock.connect(address)
        return "connected"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))
    finally:
        sock.close()
out["direct_loopback"] = refused(("127.0.0.1", ORIGIN_PORT))
out["direct_outside"] = refused(("192.0.2.1", 443))
child = subprocess.run(
    [sys.executable, "-c", "import urllib.request;print(urllib.request.urlopen('http://pypi.org/x', timeout=15).read().decode())"],
    capture_output=True, text=True, timeout=60,
)
out["child"] = child.stdout.strip()
print(json.dumps(out))
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS-only")
def test_a_real_seatbelt_cell_reaches_an_allowlisted_host_and_nothing_else(
    tmp_path, monkeypatch
):
    if not shutil.which("sandbox-exec"):
        pytest.skip("sandbox-exec is not available")
    from openai4s.kernel import Kernel

    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    origin = _Origin()
    dialled: list = []

    def resolver(host, port):
        if host == "pypi.org":
            return [PUBLIC]
        raise socket.gaierror("unknown in test")

    def connector(address, timeout):
        dialled.append(address)
        target = origin.http_port if address[1] == 80 else origin.echo_port
        return socket.create_connection(("127.0.0.1", target), timeout=timeout)

    proxy = ep.EgressProxy(resolver=resolver, connector=connector)
    monkeypatch.setattr(ep, "_SHARED", proxy)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        with Kernel(cwd=str(workspace)) as kernel:
            status = kernel.sandbox_status
            assert status["enforced"] and status["backend"] == "seatbelt"
            assert status["network_policy"] == "blocked"
            assert status["egress_proxy"] == "on", status["detail"]
            assert proxy.active_leases() == 1

            result = kernel.execute(
                _CELL.replace("ORIGIN_PORT", str(origin.http_port)), origin="system"
            )
            assert not result.get("error"), result
            lines = [line for line in str(result.get("stdout") or "").splitlines()]
            out = json.loads(lines[-1])
            assert out["proxy_env"] is True
            assert out["allowed"] == "hello from upstream"
            assert out["denied"] == [403, True]
            assert out["tunnel"] == "HTTP/1.1 200 Connection Established|echo:ping"
            # The sandbox, not the absent listener, refuses the direct paths.
            assert out["direct_loopback"] == "EPERM"
            assert out["direct_outside"] == "EPERM"
            assert out["child"] == "hello from upstream"
            assert all(address[0] == PUBLIC for address in dialled)

            # Switching the egress mode to off takes effect at the next request.
            monkeypatch.setenv("OPENAI4S_EGRESS", "off")
            off = kernel.execute(
                "import urllib.request, urllib.error\n"
                "try:\n"
                "    urllib.request.urlopen('http://pypi.org/simple/', timeout=15)\n"
                "    print('reached')\n"
                "except urllib.error.HTTPError as exc:\n"
                "    print('refused', exc.code)\n",
                origin="system",
            )
            assert "refused 403" in str(off.get("stdout")), off
        # Closing the kernel revoked its token.
        assert proxy.active_leases() == 0
    finally:
        proxy.close()
        origin.close()
