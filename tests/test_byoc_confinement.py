"""The provider helper's OS boundary, asserted by running it.

The helper was designed to be confined and shipped unconfined: it carries a
self-check (`expect_confined`) and an exit code for failing it, and nothing on
the host ever wrapped it in anything. `confinement_status()` said
`enforced: False` and `enforce` refused every op — honest, and still a
designed-but-not-built boundary.

What makes a claim about a sandbox worth anything is that something inside it
tried the forbidden thing and was stopped. So the tests below execute a real
probe under the real profile rather than inspecting the profile text: a
profile that reads correctly and denies nothing is the failure mode, and only
execution can tell the two apart.

One such failure was found exactly this way. Denying `file-read*` over the home
directory also denies the *metadata* reads `execvp` and dyld perform on the
interpreter, so `sandbox-exec` died with "Operation not permitted" before the
helper started — a profile that looked stricter and confined nothing, because
nothing ran. `file-read-data` is the correct granularity, and the difference is
invisible without running it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from openai4s.security import byoc_confinement as bc

_PROBE = r"""
import json, os, sys
out = {}


def t(key, fn):
    try:
        out[key] = fn() or "OK"
    except PermissionError:
        out[key] = "DENIED"
    except FileNotFoundError:
        out[key] = "ABSENT"
    except Exception as exc:
        out[key] = "ERR:" + type(exc).__name__


home = os.path.expanduser("~")
t("home_list", lambda: os.listdir(home) and "READABLE")
t("home_file", lambda: open(os.path.join(home, sys.argv[2]), "rb").read() and "READABLE")
t("stage_write", lambda: open(os.path.join(sys.argv[1], "w.txt"), "w").write("x") and "OK")
t("home_write", lambda: open(os.path.join(home, ".o4s-probe"), "w").write("x") and "ALLOWED")
print(json.dumps(out))
"""

macos_only = pytest.mark.skipif(
    sys.platform != "darwin" or not bc.available()[0],
    reason="the confinement backend implemented so far is macOS Seatbelt",
)


@pytest.fixture
def confined_probe(tmp_path, monkeypatch):
    """Run the probe under the real profile, with a fake home holding a secret."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "secret.txt").write_text("an-api-key", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))

    def run(*, wrapped: bool = True) -> dict:
        with tempfile.TemporaryDirectory() as stage:
            argv = [sys.executable, "-I", "-c", _PROBE, stage, "secret.txt"]
            if wrapped:
                argv = bc.wrap(argv, stage)
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=90)
            assert proc.returncode == 0, proc.stderr
            return json.loads(proc.stdout.strip().splitlines()[-1])

    return run


# --------------------------------------------------------------------------
# the boundary, tried from inside
# --------------------------------------------------------------------------


@macos_only
def test_the_home_directory_is_unreadable_from_inside(confined_probe):
    """The invariant the helper itself probes for before it reads a
    credential. Without it, a compromised provider shim reads every key, token
    and ssh identity the user owns."""
    result = confined_probe()
    assert result["home_list"] == "DENIED"
    assert result["home_file"] == "DENIED"


@macos_only
def test_the_same_probe_succeeds_unconfined(confined_probe):
    """The control. Without it, a profile that fails to apply at all — or a
    probe that was wrong about where it looked — reads as a passing test."""
    result = confined_probe(wrapped=False)
    assert result["home_list"] == "READABLE"
    assert result["home_file"] == "READABLE"


@macos_only
def test_the_stage_directory_is_the_only_place_it_may_write(confined_probe):
    """A helper that cannot write its reply cannot answer at all, and one that
    can write anywhere is not confined."""
    result = confined_probe()
    assert result["stage_write"] == "OK"
    assert result["home_write"] == "DENIED"


@macos_only
def test_the_interpreter_can_still_start(confined_probe):
    """The failure this file was written after: `file-read*` over the home
    directory denies the metadata reads execvp needs, so the exec fails and
    nothing runs — a profile that confines nothing because it confines
    everything."""
    assert confined_probe()["stage_write"] == "OK"


@macos_only
def test_the_stage_path_is_canonicalised():
    """macOS temp directories live under /var/folders, where /var is a symlink
    to /private/var. The kernel resolves before it evaluates the profile, so a
    rule written with the unresolved path matches nothing and the helper cannot
    write its reply."""
    with tempfile.TemporaryDirectory() as stage:
        profile = bc.build_profile(stage)
        assert os.path.realpath(stage) in profile


# --------------------------------------------------------------------------
# the keychain, which the filesystem invariant does not cover
# --------------------------------------------------------------------------


def test_the_profile_denies_the_keychain_services():
    """Codex P1, stated in the profile itself so it is reviewable off-macOS.

    `~/Library/Keychains/login.keychain-db` is under the denied home, but
    nothing reads it directly: `security find-generic-password` asks securityd,
    and `allow default` left every Mach service that reaches securityd open.
    """
    profile = bc.build_profile("/tmp/stage-x", home="/tmp/home-x")
    assert "(deny mach-lookup" in profile
    for service in (
        "com.apple.SecurityServer",
        "com.apple.securityd",
        "com.apple.securityd.xpc",
        "com.apple.security.agent",
    ):
        assert f'(global-name "{service}")' in profile, service
    # The stores outside $HOME the home denial says nothing about...
    assert '(subpath "/Library/Keychains")' in profile
    # ...but not the system roots, which TLS trust validation reads.
    assert '(subpath "/System/Library/Keychains")' not in profile
    # The denial must come after `allow default`, or it never matches.
    assert profile.index("(allow default)") < profile.index("(deny mach-lookup")


@macos_only
def test_the_keychain_cannot_be_read_from_inside(tmp_path):
    """The exfiltration, tried for real against a scratch keychain.

    Unconfined, `security find-generic-password -w` prints the secret — which
    is exactly how `KeychainBackend` stores and retrieves the LLM API key. The
    helper has the network by design, so a provider shim that could still reach
    securityd could read the key and send it out. Never the user's own login
    keychain: this creates, reads and deletes its own file.
    """
    keychain = str(tmp_path / "probe.keychain-db")
    canary = "CANARY-not-a-real-key"

    def security(*args, wrapped: bool = False):
        argv = ["/usr/bin/security", *args]
        if wrapped:
            with tempfile.TemporaryDirectory() as stage:
                argv = bc.wrap(argv, stage)
                return subprocess.run(argv, capture_output=True, text=True, timeout=90)
        return subprocess.run(argv, capture_output=True, text=True, timeout=90)

    assert security("create-keychain", "-p", "probe-pw", keychain).returncode == 0
    try:
        assert security("unlock-keychain", "-p", "probe-pw", keychain).returncode == 0
        assert (
            security(
                "add-generic-password",
                "-a",
                "llm/llm_api_key",
                "-s",
                "openai4s",
                "-w",
                canary,
                keychain,
            ).returncode
            == 0
        )
        find = (
            "find-generic-password",
            "-a",
            "llm/llm_api_key",
            "-s",
            "openai4s",
            "-w",
            keychain,
        )

        # The control: without the boundary the secret comes straight back.
        plain = security(*find)
        assert plain.returncode == 0 and canary in plain.stdout

        confined = security(*find, wrapped=True)
        assert confined.returncode != 0, "the confined helper read the credential"
        assert canary not in confined.stdout
        assert canary not in confined.stderr
    finally:
        security("delete-keychain", keychain)


@macos_only
def test_the_self_test_probes_the_keychain_too():
    """A boundary the self-test does not check is one that can regress in
    silence — and `available()` is what `enforce` gates on."""
    argv = bc._probe_argv("sandbox-exec", "/tmp/stage-x", "/tmp/home-x")
    script = argv[-1]
    assert "list-keychains" in script
    # One-directional: only a *successful* keychain read fails the probe, so a
    # host without `security` is not misreported as unconfined. This used to
    # read `&& exit 82` — the probe was a `/bin/sh` script then. It runs under
    # `sys.executable` now, deliberately: the shell lives outside `$HOME` and
    # starts under any profile this module emits, so a shell probe stayed green
    # on hosts where the *interpreter* could not start, which is the one way the
    # home denial's metadata allowances can be wrong. The assertion follows the
    # mechanism; the property it pins is unchanged.
    assert sys.executable in argv, argv
    assert f"sys.exit({bc._PROBE_KEYCHAIN_REACHABLE} if reachable else 0)" in script
    # ...and the verdict codes must not collide with the small exit codes
    # `sandbox-exec` uses when it fails to apply the profile at all, or "the
    # backend never ran" would be reported as "the boundary does not hold".
    assert bc._PROBE_KEYCHAIN_REACHABLE > 2 and bc._PROBE_HOME_READABLE > 2
    assert "keychain" in bc._PROBE_FAILURES[bc._PROBE_KEYCHAIN_REACHABLE]
    ok, reason = bc.self_test(force=True)
    assert ok, f"the hardened profile no longer self-tests: {reason}"


# --------------------------------------------------------------------------
# what the host says about it
# --------------------------------------------------------------------------


def test_an_unavailable_backend_says_why():
    """`unavailable` with no reason is what makes a gap look like an
    oversight. Linux is a stated open decision, not an omission."""
    ok, reason = bc.available()
    assert isinstance(ok, bool)
    assert reason, "availability must always carry its reason"
    if not ok:
        assert len(reason) > 20


def test_wrapping_refuses_rather_than_returning_a_bare_argv(monkeypatch):
    """A wrap that silently returned the unwrapped command would be the worst
    possible failure: every caller would believe it was confined."""
    monkeypatch.setattr(bc, "available", lambda: (False, "no backend here"))
    with pytest.raises(bc.ConfinementUnavailable, match="no backend here"):
        bc.wrap([sys.executable, "-c", "pass"], "/tmp")


def test_the_manager_reports_the_boundary_it_actually_applies(tmp_path):
    """`confinement_status()` is what the UI and the release gate read."""
    import types

    from openai4s.compute.manager import ComputeManager

    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    status = ComputeManager(cfg).confinement_status()

    available, _reason = bc.available()
    assert status["enforced"] is available
    assert status["state"] == ("active" if available else "unavailable")
    assert status["detail"]


def test_confinement_off_is_reported_as_a_deliberate_choice(tmp_path, monkeypatch):
    import types

    from openai4s.compute.manager import ComputeManager

    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    status = ComputeManager(cfg).confinement_status()

    assert status["state"] == "disabled"
    assert status["enforced"] is False
    assert "explicit configuration" in status["detail"]


# --------------------------------------------------------------------------
# Linux: the same filesystem invariant, and an honest answer about the network
# --------------------------------------------------------------------------


def test_the_linux_wrapper_replaces_the_home_directory():
    """The invariant, by owner decision, is the filesystem one on both
    platforms. `--tmpfs $HOME` is what makes the user's files not be there."""
    argv = bc.build_bwrap_argv(
        ["python", "-c", "pass"],
        "/tmp/stage",
        executable="/usr/bin/bwrap",
        home="/home/researcher",
        read_paths=("/opt/py",),
    )
    assert "--tmpfs" in argv
    # Canonicalised, like every other path in the boundary: the kernel
    # resolves before it evaluates the mount, so an unresolved path is a
    # rule against a directory that does not exist.
    assert argv[argv.index("--tmpfs") + 1] == os.path.realpath("/home/researcher")


def test_the_linux_wrapper_binds_the_runtime_back_over_the_tmpfs():
    """bwrap applies mounts in order, so the interpreter's own paths have to
    come *after* the tmpfs or nothing can start — the Linux form of the same
    failure the macOS profile hit."""
    argv = bc.build_bwrap_argv(
        ["python"],
        "/tmp/stage",
        executable="/usr/bin/bwrap",
        home="/home/researcher",
        read_paths=("/opt/py",),
    )
    assert argv.index("--tmpfs") < argv.index("--ro-bind", argv.index("--tmpfs"))
    assert "/opt/py" in argv


def test_the_linux_wrapper_makes_only_the_stage_writable():
    argv = bc.build_bwrap_argv(
        ["python"],
        "/tmp/stage",
        executable="/usr/bin/bwrap",
        home="/home/researcher",
        read_paths=("/opt/py",),
    )
    binds = [argv[i + 1] for i, part in enumerate(argv) if part == "--bind"]
    assert binds == [os.path.realpath("/tmp/stage")]


def test_the_linux_wrapper_isolates_the_pid_namespace():
    """Codex P1: `--proc /proc` without a private PID namespace shows the host's
    namespace, so the shim could traverse /proc/<daemon-pid>/root to reach the
    daemon's files behind the $HOME tmpfs."""
    argv = bc.build_bwrap_argv(
        ["python"], "/tmp/stage", executable="/usr/bin/bwrap", home="/home/r"
    )
    assert "--unshare-pid" in argv, "the helper shares the host PID namespace"
    # It must precede the --proc mount so that /proc reflects the new namespace.
    assert argv.index("--unshare-pid") < argv.index("--proc")


def test_the_linux_wrapper_masks_host_control_sockets():
    """Codex P1: the whole-root ro-bind exposes Docker/Podman/credential sockets
    under /run, and a read-only mount does not stop connect(2). An empty tmpfs
    over /run hides them — placed after the root bind so it wins, and after the
    $HOME tmpfs so the home mask stays first."""
    argv = bc.build_bwrap_argv(
        ["python"],
        "/tmp/stage",
        executable="/usr/bin/bwrap",
        home="/home/researcher",
        read_paths=("/opt/py",),
    )
    tmpfs_targets = [argv[i + 1] for i, part in enumerate(argv) if part == "--tmpfs"]
    assert "/run" in tmpfs_targets, "host runtime sockets under /run are exposed"
    # The /run tmpfs overlays the whole-root bind that would otherwise expose it.
    run_at = argv.index("/run", argv.index("--tmpfs"))
    assert argv.index("/", argv.index("--ro-bind")) < run_at
    # ...and the home mask is still the first tmpfs (a contract other tests rely
    # on), so masking /run did not displace it.
    assert argv[argv.index("--tmpfs") + 1] == os.path.realpath("/home/researcher")


def test_the_linux_wrapper_rebinds_dns_config_hidden_by_the_run_tmpfs(monkeypatch):
    """The /run mask (which hides the control sockets) also hides the DNS
    resolver config, since /etc/resolv.conf symlinks under /run on
    systemd-resolved hosts — and the helper's whole job is reaching a provider
    API. The resolved target must be rebound back over the tmpfs."""
    resolv = "/run/systemd/resolve/stub-resolv.conf"
    real_realpath = os.path.realpath

    def fake_realpath(p, **kw):
        # os.path.realpath is shared (pathlib.resolve calls it with strict=), so
        # forward everything but the one path this test cares about.
        return resolv if str(p) == "/etc/resolv.conf" else real_realpath(p, **kw)

    monkeypatch.setattr(bc.os.path, "realpath", fake_realpath)
    argv = bc.build_bwrap_argv(
        ["python"], "/tmp/stage", executable="/usr/bin/bwrap", home="/home/r"
    )
    assert "--ro-bind-try" in argv
    assert resolv in argv
    # It is rebound *after* the /run tmpfs so it survives the mask.
    assert argv.index("/run", argv.index("--tmpfs")) < argv.index(resolv)


def test_the_linux_wrapper_does_not_claim_network_isolation():
    """Network isolation is a separate capability and it is not enabled.
    Adding `--unshare-net` here would cut the helper off from the API that is
    its entire purpose — and claiming it without adding it would be worse."""
    argv = bc.build_bwrap_argv(
        ["python"], "/tmp/stage", executable="/usr/bin/bwrap", home="/home/r"
    )
    assert "--unshare-net" not in argv
    assert bc.network_isolated() is False


def test_the_status_says_out_loud_that_the_network_is_not_isolated(
    tmp_path, monkeypatch
):
    """ "The helper is confined" is read as "the helper cannot phone home"."""
    import types

    from openai4s.compute.manager import ComputeManager

    monkeypatch.setattr(bc, "available", lambda: (True, "Linux bubblewrap"))
    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    status = ComputeManager(cfg).confinement_status()

    assert status["enforced"] is True
    assert status["network_isolated"] is False
    assert "NOT isolated" in status["detail"]


def test_the_host_supplies_the_anchor_the_probe_needs():
    """A confined process cannot obtain the device id of the real home, which
    is exactly why the comparison value has to be handed in from outside."""
    env = bc.probe_environment()
    assert env["OPENAI4S_HOST_HOME_DEV"].isdigit()


def test_the_helper_probe_reads_that_anchor(monkeypatch, tmp_path):
    """Drive the helper's own check rather than restating it: a host that
    supplies an anchor the helper ignores is confinement theatre."""
    import openai4s_compute_provider._resident as resident

    if sys.platform == "darwin":
        pytest.skip("the anchor path is the Linux branch of the probe")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OPENAI4S_HOST_HOME_DEV", str(os.stat(tmp_path).st_dev))
    probe = resident.ByocResident.__dict__["_probe_confined"]
    assert probe(object()) is False, "same device: not confined"

    monkeypatch.setenv("OPENAI4S_HOST_HOME_DEV", "999999")
    assert probe(object()) is True, "a different device means the tmpfs is in place"


class _FakeStat:
    def __init__(self, ino: int) -> None:
        self.st_ino = ino


def _stat_seeing(present: dict, real=os.stat):
    """`os.stat` that knows only `present` under /proc, and defers elsewhere.

    macOS has no /proc, so the netns fallback cannot be reached here without
    standing one up; deferring every other path keeps pytest's own stat calls
    working while the patch is installed.
    """

    def fake(path, *a, **kw):
        key = str(path)
        if key in present:
            return _FakeStat(present[key])
        if key.startswith("/proc/"):
            raise PermissionError(13, "Permission denied", key)
        return real(path, *a, **kw)

    return fake


def test_the_probe_fails_closed_when_it_cannot_verify_the_boundary(monkeypatch):
    """A check that could not run must not answer "the boundary is there".

    Both OSError paths in the no-anchor netns fallback used to `return True`.
    `run_oneshot` only calls this when the caller passed `expect_confined`, so
    that True let an unconfined helper go on to read the credential and call
    the provider having verified nothing — the confinement theatre the anchor
    exists to prevent, reached by the one route no test covered.

    The `/proc/1/ns/net` case is not hypothetical: an unprivileged helper whose
    PID 1 belongs to root routinely cannot stat it.
    """
    import openai4s_compute_provider._resident as resident

    probe = resident.ByocResident.__dict__["_probe_confined"]
    monkeypatch.setattr(resident.sys, "platform", "linux")
    monkeypatch.delenv("OPENAI4S_HOST_HOME_DEV", raising=False)
    monkeypatch.delenv("OPENAI4S_HOST_NETNS_INO", raising=False)

    # No /proc/self/ns/net: somewhere unexpected, not somewhere confined.
    monkeypatch.setattr(resident.os, "stat", _stat_seeing({}))
    assert probe(object()) is False, "unverifiable must not report confined"

    # Our own netns readable, PID 1's not.
    monkeypatch.setattr(resident.os, "stat", _stat_seeing({"/proc/self/ns/net": 111}))
    assert probe(object()) is False, "an unreadable PID 1 netns verifies nothing"

    # A malformed anchor must fail closed rather than crash the helper.
    monkeypatch.setenv("OPENAI4S_HOST_NETNS_INO", "not-a-number")
    assert probe(object()) is False, "a garbage anchor is not a passed check"

    # Positive control: a real, differing netns anchor still reports confined,
    # so the assertions above are not passing on a probe that only says False.
    monkeypatch.setenv("OPENAI4S_HOST_NETNS_INO", "222")
    assert probe(object()) is True, "a differing netns is a genuine boundary"


def test_the_macos_probe_is_already_fail_closed(monkeypatch, tmp_path):
    """The darwin branch returns early and never reaches the netns fallback.

    Worth pinning rather than assuming: it is the branch that actually runs on
    the platform whose boundary is proven here, and its `except Exception` must
    keep meaning "not confined" rather than "could not tell, assume yes".
    """
    import openai4s_compute_provider._resident as resident

    probe = resident.ByocResident.__dict__["_probe_confined"]
    monkeypatch.setattr(resident.sys, "platform", "darwin")
    # A home that cannot be listed for a reason that is *not* the sandbox.
    monkeypatch.setenv("HOME", str(tmp_path / "absent"))
    assert probe(object()) is False, "a failed listdir is not evidence of a sandbox"
    # And a readable home is plainly unconfined.
    monkeypatch.setenv("HOME", str(tmp_path))
    assert probe(object()) is False


# --------------------------------------------------------------------------
# other processes' environments, and the helper's own
# --------------------------------------------------------------------------
#
# The kernel profile closed `sysctl(KERN_PROCARGS2, <daemon pid>)` -- the macOS
# read of another process's exec-time argument and environment block, where a
# daemon whose LLM key is configured by environment variable or `.env` holds it
# in cleartext. This profile is the second Seatbelt builder and had no such
# deny, while the helper also has the network by design. The Linux form closes
# the same read with `--unshare-pid`.
#
# Two further halves, both measured:
#
#   * the gate on that read depends on whether reader and target share a
#     *session*. A same-session reader is let through even with both denies in
#     place, and `_spawn_helper` started the helper in the daemon's session;
#   * the helper's *own* exec-time block is readable to itself on both
#     platforms (KERN_PROCARGS2 on its own pid, `/proc/self/environ`) and no
#     profile can refuse that. `scrub_secret_env` only edits `os.environ`, the
#     in-process copy, so a key the host passed at exec was still one read away
#     from provider code.

_PROCARGS_READER = r"""
import ctypes, ctypes.util, json, os, re, sys

MARKER = b"SANDBOX_MARKER_API_KEY="
libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)


def read(pid):
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not size.value:
        return "BLOCKED", ctypes.get_errno()
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return "BLOCKED", ctypes.get_errno()
    names = [p for p in buf.raw[: size.value].split(b"\0")
             if re.match(rb"^[A-Za-z_][A-Za-z0-9_]*=", p)]
    found = any(p.startswith(MARKER) for p in names)
    return ("RECOVERED" if found else "ABSENT"), len(names)


# Invoked exactly as the helper entrypoint is: oneshot <provider.py> <op> <stage> <flag>.
stage = sys.argv[4]
reply = {"ok": True, "parent": read(os.getppid()), "self": read(os.getpid())}
with open(os.path.join(stage, "reply.json"), "w") as fh:
    json.dump(reply, fh)
"""

# The daemon stand-in: an ordinary (non-setsid) process holding the marker in
# its exec-time environment, running the real `_run_helper` -> `_spawn_helper`
# path with only the helper entrypoint swapped for the reader above.
_DAEMON = r"""
import json, sys, types
from pathlib import Path

import openai4s.compute.manager as manager

reader, root = sys.argv[1], Path(sys.argv[2])
manager._HELPER_MAIN = reader
(root / "skills").mkdir(parents=True, exist_ok=True)
stage = root / "stage"
stage.mkdir(exist_ok=True)
provider = root / "provider.py"
provider.write_text("PROVIDER = None\n", encoding="utf-8")
cfg = types.SimpleNamespace(data_dir=root, skills_dir=root / "skills")
reply = manager.ComputeManager(cfg)._run_helper(
    {"provider_py": str(provider), "meta": {}}, "probe", {}, {}, stage
)
print("REPLY" + json.dumps(reply))
"""


def _run_the_real_helper_path(tmp_path, mode: str) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    reader = tmp_path / "reader.py"
    reader.write_text(_PROCARGS_READER, encoding="utf-8")
    daemon = tmp_path / "daemon.py"
    daemon.write_text(_DAEMON, encoding="utf-8")
    env = {
        **os.environ,
        "SANDBOX_MARKER_API_KEY": "sandbox-marker-value",
        "OPENAI4S_COMPUTE_CONFINEMENT": mode,
    }
    proc = subprocess.run(
        [sys.executable, str(daemon), str(reader), str(tmp_path / "root")],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("REPLY")]
    assert proc.returncode == 0 and lines, (
        f"the helper path did not produce a reply: rc={proc.returncode} "
        f"stdout={proc.stdout[-300:]!r} stderr={proc.stderr[-600:]!r}"
    )
    return json.loads(lines[-1][len("REPLY") :])


def test_the_profile_keeps_the_helper_out_of_other_processes():
    """Stated in the profile so it is reviewable off-macOS, like the keychain."""
    lines = bc.build_profile("/tmp/stage-x", home="/tmp/home-x").splitlines()
    allow_default = lines.index("(allow default)")
    for rule in (
        "(deny process-info* (target others))",
        '(deny sysctl-read (sysctl-name-prefix "kern.proc"))',
    ):
        assert rule in lines, f"the helper profile is missing {rule}"
        # SBPL is last-match-wins: before `allow default` it would never match.
        assert lines.index(rule) > allow_default, f"{rule} precedes allow default"


def test_the_helper_is_started_in_its_own_session(tmp_path, monkeypatch):
    """The other half of the macOS gate, pinned where CI can see it.

    With both denies in place a reader in the *daemon's* session still recovered
    the daemon's environment; only a different session is refused. bubblewrap's
    `--new-session` covers the sandboxed child on Linux, but the Popen flag is
    what the Seatbelt path relies on.
    """
    import types

    from openai4s.compute import manager as manager_module

    seen: dict = {}

    class _Proc:
        returncode = 0

        def __init__(self) -> None:
            import io

            self.stdin = io.BytesIO()

        def wait(self, timeout=None):
            return 0

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _Proc()

    monkeypatch.setattr(manager_module.subprocess, "Popen", fake_popen)
    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    manager = manager_module.ComputeManager(cfg)
    manager._spawn_helper(["helper"], {}, {}, 5.0, "probe", tmp_path)

    assert seen.get("start_new_session") is True, (
        "the provider helper shares the daemon's session, where the macOS "
        "process-info gate lets it read the daemon's environment"
    )


@macos_only
def test_a_confined_helper_cannot_read_the_daemons_environment(tmp_path):
    """The exfiltration, through the real `_run_helper` spawn path.

    The control runs the same path with confinement off, so a later non-RECOVERED
    verdict is about the boundary rather than about a marker that was never in
    the daemon's environment or a reader that cannot read.
    """
    control = _run_the_real_helper_path(tmp_path / "off", "off")
    assert (
        control["parent"][0] == "RECOVERED"
    ), f"the unconfined control could not read the daemon; vacuous: {control}"

    confined = _run_the_real_helper_path(tmp_path / "enforce", "enforce")
    assert confined["parent"][0] == "BLOCKED", (
        "a confined provider helper recovered the daemon's exec-time "
        f"environment via KERN_PROCARGS2: {confined}"
    )


@macos_only
def test_the_helper_is_not_execd_with_the_daemons_credentials(tmp_path):
    """Its own exec-time block is readable to itself whatever the profile says.

    `(target others)` rightly leaves a process its own arguments, so the only
    way to keep a credential out of that read is to not put it there.
    """
    for mode in ("off", "enforce"):
        reply = _run_the_real_helper_path(tmp_path / mode, mode)
        verdict, count = reply["self"]
        assert verdict == "ABSENT", (
            f"[{mode}] the helper was exec'd with the daemon's credential in its "
            f"own environment block: {reply}"
        )
        assert count > 0, f"[{mode}] the self-read returned no environment: {reply}"


# --------------------------------------------------------------------------
# what the helper is exec'd with: an allowlist, on every spawn path
# --------------------------------------------------------------------------
#
# The helper's exec environment used to be the daemon's own minus every name a
# rule recognised, and a rule recognises only what it was written for. The
# marker below is the case that settles it: a sensitive setting a deployer put
# under an ordinary name, which no name rule can see. Only an allowlist keeps
# it out, and it has to keep it out of every path that spawns the helper --
# the plain launch, the wrapped one, `auto`'s degraded fallback and the rerun
# after the helper's own probe refuses with exit 71.

#: Not credential-shaped and under no secret prefix: every name rule passes it.
_MARKER_NAME = "SYNTHETIC_CORP_DATABASE_URL"
_MARKER_VALUE = (
    "postgres://synthetic-user:synthetic-pass@db.invalid:5432/synthetic-marker"
)
#: The provider's declared credential: its carrier is stdin, never the env.
_DECLARED_NAME = "ACMECLOUD_SESSION"
_DECLARED_VALUE = "synthetic-declared-session-value"
#: An authenticated proxy, passed whole (decision D3): userinfo intact.
_PROXY = "http://synthetic-proxy-user:synthetic-proxy-pass@proxy.invalid:3128"

#: The daemon variables a helper must not be exec'd with, under synthetic values
#: a failure message may name. The names are the assertion.
_MUST_NOT_ARRIVE = {
    _MARKER_NAME: _MARKER_VALUE,
    _DECLARED_NAME: _DECLARED_VALUE,
    "PGPASSWORD": "synthetic-pg-password",
    "PYTHONPATH": "/synthetic/pythonpath",
    "KUBECONFIG": "/synthetic/kubeconfig",
    # An inherited confinement anchor: only `probe_environment` may supply one.
    "OPENAI4S_HOST_HOME_DEV": "424242",
    "OPENAI4S_HOST_NETNS_INO": "434343",
    "OPENAI4S_DATA_DIR": "/synthetic/data-dir",
    "OPENAI4S_LLM_API_KEY": "synthetic-llm-key",
    "OPENAI4S_ARK_API_KEY": "marker-ark",
    "SOMETHING_ACCESS_TOKEN": "marker-token",
    "AWS_REGION": "marker-region",
}
#: Loader injection. Kept out of the real-spawn tests, which would load them.
_LOADER_INJECTION = {
    "LD_PRELOAD": "/synthetic/preload.so",
    "DYLD_INSERT_LIBRARIES": "/synthetic/insert.dylib",
}


def _must_arrive(home: Path) -> dict[str, str]:
    """What the helper does need, with values a test can recognise."""
    return {
        "PATH": os.defpath,
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "TMPDIR": str(home.parent / "tmp"),
        "HTTP_PROXY": _PROXY,
        "HTTPS_PROXY": _PROXY,
        "ALL_PROXY": _PROXY,
        "NO_PROXY": "localhost,.synthetic.invalid",
        "http_proxy": _PROXY,
        "https_proxy": _PROXY,
        "all_proxy": _PROXY,
        "no_proxy": "localhost,.synthetic.invalid",
        "SSL_CERT_FILE": "/synthetic/ca/bundle.pem",
        "SSL_CERT_DIR": "/synthetic/ca/certs",
        "REQUESTS_CA_BUNDLE": "/synthetic/ca/bundle.pem",
        "CURL_CA_BUNDLE": "/synthetic/ca/bundle.pem",
        "DOCKER_HOST": "tcp://docker.synthetic.invalid:2376",
        "DOCKER_CONTEXT": "synthetic-context",
        "DOCKER_CONFIG": "/synthetic/docker-config",
        "DOCKER_CERT_PATH": "/synthetic/docker-certs",
        "DOCKER_TLS_VERIFY": "1",
    }


def _values_in(text: str, values) -> list[str]:
    """Which of `values` occur in `text` -- for a message, the values are synthetic."""
    return [value for value in values if value and value in text]


def test_the_helper_env_is_an_exact_allowlist(tmp_path):
    """The builder, on a mapping, so the whole input is known."""
    from openai4s.compute import manager as manager_module

    keep = _must_arrive(tmp_path / "home")
    source = {**keep, **_MUST_NOT_ARRIVE, **_LOADER_INJECTION}
    before = dict(source)

    env = manager_module._helper_exec_env(source, (_DECLARED_NAME,))

    assert source == before, "building the helper env mutated the daemon's mapping"
    assert env == keep, (
        f"dropped: {sorted(set(keep) - set(env))}; "
        f"admitted: {sorted(set(env) - set(keep))}"
    )
    # The helper reads exactly one OPENAI4S_ name, and `_run_helper` synthesizes
    # it after this filter. An allowlisted one would be an anchor a daemon
    # environment could forge.
    assert not [
        name
        for name in manager_module._HELPER_ENV_ALLOWLIST
        if name.upper().startswith("OPENAI4S_")
    ]


@pytest.mark.parametrize(
    "name, rule",
    [
        ("ACMECLOUD_SESSION", "the provider's declared secret_env"),
        ("NGC_SYNTHETIC_HANDLE", "BASELINE_SECRET_PREFIXES"),
        ("ACME_PAT", "CRED_KEY_RE"),
        ("PGPASSWORD", "name_can_carry_a_secret"),
        ("ACME_APIKEY", "name_can_carry_a_secret"),
        ("LD_PRELOAD", "name_can_carry_a_secret (loader)"),
        ("DYLD_INSERT_LIBRARIES", "name_can_carry_a_secret (loader)"),
        ("PYTHONPATH", "name_can_carry_a_secret (interpreter)"),
    ],
)
def test_every_deny_rule_still_wins_over_an_allowlist_edit(monkeypatch, name, rule):
    """The list is the boundary and the name rules are the layer under it.

    Each name here is refused by exactly one rule, so a rule that stopped
    applying to allowlisted names fails its own case rather than hiding behind
    another rule.
    """
    from openai4s.compute import manager as manager_module

    monkeypatch.setattr(
        manager_module,
        "_HELPER_ENV_ALLOWLIST",
        manager_module._HELPER_ENV_ALLOWLIST | {name},
    )
    env = manager_module._helper_exec_env(
        {name: "synthetic-value", "PATH": os.defpath}, (_DECLARED_NAME,)
    )
    assert env == {"PATH": os.defpath}, f"{rule} let an allowlisted {name} through"


def _wrap_marked(argv, stage, **_kw):
    """A stand-in boundary that marks the argv, so a spawn says which it was."""
    return ["synthetic-wrapper", *argv]


def _wrap_refused(argv, stage, **_kw):
    raise bc.ConfinementUnavailable("synthetic: no boundary on this host")


def _wrap_forbidden(argv, stage, **_kw):
    raise AssertionError("confinement off must not try to wrap")


@pytest.mark.parametrize(
    "mode, wrap, refused_when_wrapped, expected_spawns, error_kind",
    [
        pytest.param("off", _wrap_forbidden, False, ["plain"], None, id="off"),
        pytest.param("auto", _wrap_marked, False, ["wrapped"], None, id="auto"),
        pytest.param("auto", _wrap_refused, False, ["plain"], None, id="auto-degraded"),
        pytest.param(
            "auto",
            _wrap_marked,
            True,
            ["wrapped", "plain"],
            None,
            id="auto-exit-71-rerun",
        ),
        pytest.param("enforce", _wrap_marked, False, ["wrapped"], None, id="enforce"),
        pytest.param(
            "enforce",
            _wrap_refused,
            False,
            [],
            "confinement_unavailable",
            id="enforce-refused",
        ),
        pytest.param(
            "enforce",
            _wrap_marked,
            True,
            ["wrapped"],
            "confinement_unavailable",
            id="enforce-exit-71",
        ),
    ],
)
def test_credential_shaped_variables_never_reach_the_helper_exec(
    tmp_path, monkeypatch, mode, wrap, refused_when_wrapped, expected_spawns, error_kind
):
    """The guarantee at the spawn boundary, on every path `_run_helper` takes.

    The daemon environment is pinned exactly, so "the helper got the allowlist"
    is an equality rather than a list of spot checks: every spawn gets the same
    allowlisted environment, a wrapped spawn gets the anchor
    `probe_environment` synthesizes on top of it and an unwrapped one gets no
    anchor at all, and the declared credential travels only as the stdin
    payload. Exit 71 is the helper's own verdict on a boundary that did not
    hold; `auto` reruns it unconfined and `enforce` refuses.
    """
    import types

    from openai4s.compute import manager as manager_module
    from openai4s.compute.manager import ComputeError

    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "tmp").mkdir()
    keep = _must_arrive(home)
    for name in list(os.environ):
        monkeypatch.delenv(name)
    for name, value in {**keep, **_MUST_NOT_ARRIVE, **_LOADER_INJECTION}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", mode)
    monkeypatch.setattr(bc, "wrap", wrap)

    spawns: list[dict] = []

    def fake_spawn(argv, creds, env, deadline, op, stage):
        wrapped = argv[0] == "synthetic-wrapper"
        spawns.append(
            {"wrapped": wrapped, "flag": argv[-1], "env": dict(env), "creds": creds}
        )
        if wrapped and refused_when_wrapped:
            # What the helper does when its probe disagrees: exit before the
            # credential is read, and before any reply exists.
            return types.SimpleNamespace(returncode=71)
        (Path(stage) / "reply.json").write_text('{"ok": true}', encoding="utf-8")
        return types.SimpleNamespace(returncode=0)

    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    manager = manager_module.ComputeManager(cfg)
    monkeypatch.setattr(manager, "_spawn_helper", fake_spawn)
    audits: list[dict] = []
    monkeypatch.setattr(
        manager, "_audit", lambda event, **fields: audits.append({event: fields})
    )
    provider = tmp_path / "provider.py"
    provider.write_text("PROVIDER = None\n", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    prov = {"provider_py": str(provider), "meta": {"secret_env": [_DECLARED_NAME]}}
    # The real collection step, from the daemon environment.
    creds = manager._provider_creds(prov)
    assert creds == {_DECLARED_NAME: _DECLARED_VALUE}

    surfaced: list[str] = []
    if error_kind:
        with pytest.raises(ComputeError) as caught:
            manager._run_helper(prov, "probe", {}, creds, stage)
        assert caught.value.error_kind == error_kind
        assert caught.value.indeterminate is False
        surfaced.append(str(caught.value))
    else:
        assert manager._run_helper(prov, "probe", {}, creds, stage) == {"ok": True}

    kinds = ["wrapped" if spawn["wrapped"] else "plain" for spawn in spawns]
    assert kinds == expected_spawns
    anchor = bc.probe_environment()
    assert (
        anchor["OPENAI4S_HOST_HOME_DEV"] != _MUST_NOT_ARRIVE["OPENAI4S_HOST_HOME_DEV"]
    )
    secrets = [*_MUST_NOT_ARRIVE.values(), *_LOADER_INJECTION.values()]
    for spawn in spawns:
        env = spawn["env"]
        expected = {**keep, **anchor} if spawn["wrapped"] else keep
        # Every value in this environment is synthetic, so a diff is safe to
        # print; the message says which names moved.
        assert env == expected, (
            f"{'wrapped' if spawn['wrapped'] else 'plain'} spawn: "
            f"admitted {sorted(set(env) - set(expected))}, "
            f"dropped {sorted(set(expected) - set(env))}, "
            f"changed {sorted(k for k in expected if k in env and env[k] != expected[k])}"
        )
        assert spawn["flag"] == ("1" if spawn["wrapped"] else "0")
        # The credential still reaches the helper -- as the stdin payload.
        assert spawn["creds"] == {_DECLARED_NAME: _DECLARED_VALUE}
    # Nothing the host reported about the run carries a value it dropped.
    if refused_when_wrapped and mode == "auto":
        assert [list(record) for record in audits] == [["compute_confinement_degraded"]]
    else:
        assert audits == []
    assert not _values_in(repr(audits) + "".join(surfaced), secrets)


def test_an_inherited_anchor_never_stands_in_for_the_synthesized_one(
    tmp_path, monkeypatch
):
    """Only `probe_environment` may supply the anchor, and when it cannot, the
    helper gets none.

    The helper compares its home's device with the anchor and takes a
    *difference* as proof of the tmpfs. With the anchor unobtainable (the
    daemon's home cannot be stat'd), the subtractive filter let a daemon-side
    `OPENAI4S_HOST_HOME_DEV` through untouched: a forged value differs from any
    real device, so the probe passed on a boundary nobody verified. With none,
    the probe falls back to its netns check, which fails closed.
    """
    import types

    from openai4s.compute import manager as manager_module

    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "auto")
    monkeypatch.setenv("OPENAI4S_HOST_HOME_DEV", "424242")
    monkeypatch.setattr(bc, "wrap", _wrap_marked)
    monkeypatch.setattr(bc, "probe_environment", lambda home=None: {})
    seen: list[dict] = []

    def fake_spawn(argv, creds, env, deadline, op, stage):
        seen.append(dict(env))
        (Path(stage) / "reply.json").write_text('{"ok": true}', encoding="utf-8")
        return types.SimpleNamespace(returncode=0)

    (tmp_path / "skills").mkdir()
    cfg = types.SimpleNamespace(data_dir=tmp_path, skills_dir=tmp_path / "skills")
    manager = manager_module.ComputeManager(cfg)
    monkeypatch.setattr(manager, "_spawn_helper", fake_spawn)
    provider = tmp_path / "provider.py"
    provider.write_text("PROVIDER = None\n", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    manager._run_helper(
        {"provider_py": str(provider), "meta": {}}, "probe", {}, {}, stage
    )

    assert len(seen) == 1
    assert (
        "OPENAI4S_HOST_HOME_DEV" not in seen[0]
    ), "an inherited anchor reached the probe"
