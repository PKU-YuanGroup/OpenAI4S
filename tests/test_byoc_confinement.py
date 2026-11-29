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

import contextlib
import json
import os
import shutil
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


def _route_layout(tmp_path, monkeypatch) -> dict[str, Path]:
    """A uv-style interpreter under a synthetic home, with each kind of link::

        <tmp>/outside/python -> <home>/code/proj/.venv/bin/python  (outside home)
        <home>/code -> work                                         (a symlinked checkout)
        <home>/work/proj/.venv/bin/python -> python3.14             (inside a bound tree)
        <home>/work/proj/.venv/bin/python3.14 -> <home>/py/cpython-3.14-linux/bin/python3.14
        <home>/work/proj/.venv/pyvenv.cfg: home = <home>/py/latest/bin
        <home>/py/latest -> <home>/py/cpython-3.14-linux            (a chained alias, absolute)
        <home>/py/cpython-3.14-linux -> cpython-3.14.7-linux        (uv's alias, relative)
        <home>/py/cpython-3.14.7-linux/bin/python3.14               (the interpreter)

    ``sys.prefix`` and ``sys.base_prefix`` are what Linux reports for that venv:
    unresolved, through the checkout link and the alias.
    """
    root = Path(os.path.realpath(tmp_path))
    home = root / "home"
    versioned = home / "py" / "cpython-3.14.7-linux"
    (versioned / "bin").mkdir(parents=True)
    (versioned / "bin" / "python3.14").write_text("#!/bin/sh\n", encoding="utf-8")
    alias = home / "py" / "cpython-3.14-linux"
    alias.symlink_to("cpython-3.14.7-linux")
    latest = home / "py" / "latest"
    latest.symlink_to(alias)
    venv = home / "work" / "proj" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python3.14").symlink_to(alias / "bin" / "python3.14")
    (venv / "bin" / "python").symlink_to("python3.14")
    (venv / "pyvenv.cfg").write_text(f"home = {latest / 'bin'}\n", encoding="utf-8")
    (home / "code").symlink_to("work")
    (root / "outside").mkdir()
    outside = root / "outside" / "python"
    outside.symlink_to(home / "code" / "proj" / ".venv" / "bin" / "python")
    (root / "stage").mkdir()
    monkeypatch.setattr(bc.sys, "prefix", str(home / "code" / "proj" / ".venv"))
    monkeypatch.setattr(bc.sys, "base_prefix", str(latest))
    return {
        "home": home,
        "stage": root / "stage",
        "argv0": outside,
        "venv": venv,
        "versioned": versioned,
        "alias": alias,
        "latest": latest,
    }


def _symlinks(argv: list[str]) -> list[tuple[str, str]]:
    """The ``--symlink <target text> <link path>`` pairs, in argv order."""
    return [
        (argv[i + 1], argv[i + 2]) for i, part in enumerate(argv) if part == "--symlink"
    ]


def test_the_linux_wrapper_recreates_the_route_the_home_tmpfs_hides(
    tmp_path, monkeypatch
):
    """CI-1: the binds are resolved trees, and nothing reaches them by that path.

    A uv-managed venv reaches its interpreter through an alias symlink, and on
    the CI runner both live under `$HOME`: the tmpfs hid the alias, bwrap's own
    execvp failed with ENOENT and exited 1 before the helper existed, so the
    real-spawn tests saw no spawn at all under `auto` and `enforce`. Every link
    on the route under the masked home is recreated with its own text, after
    the masks and the binds, and only those links: not one the root bind shows
    already, not one inside a bound tree, not the same link reached through a
    parent link.
    """
    layout = _route_layout(tmp_path, monkeypatch)
    home = layout["home"]
    read_paths = (str(layout["venv"]), str(layout["versioned"]))
    argv = bc.build_bwrap_argv(
        [str(layout["argv0"]), "-I", "helper"],
        layout["stage"],
        executable="/usr/bin/bwrap",
        home=home,
        read_paths=read_paths,
    )

    assert _symlinks(argv) == [
        # The checkout link: its target is a directory bwrap creates on its way
        # to the venv's bind, so it resolves in there.
        ("work", str(home / "code")),
        # uv's alias, still relative, and the absolute alias chained onto it.
        ("cpython-3.14.7-linux", str(layout["alias"])),
        (str(layout["alias"]), str(layout["latest"])),
    ], argv
    first = argv.index("--symlink")
    masks = [i for i, part in enumerate(argv) if part == "--tmpfs"]
    assert [argv[i + 1] for i in masks] == [str(home), "/run"]
    binds = [
        i for i, part in enumerate(argv) if part == "--ro-bind" and argv[i + 1] != "/"
    ]
    assert [argv[i + 1] for i in binds] == list(read_paths)
    # Each link lands in the tmpfs and points into a tree already bound back.
    assert max(masks + binds) < first < argv.index("--"), argv
    assert argv[argv.index("--") + 1 :] == [str(layout["argv0"]), "-I", "helper"]


def test_a_route_link_is_only_recreated_where_its_target_is_bound(
    tmp_path, monkeypatch
):
    """A symlink grants nothing a bind did not, so the links follow the binds.

    Bind the venv alone and the interpreter's aliases point at nothing this
    sandbox shows: they would dangle, and nothing is bound to make them resolve,
    so they are not recreated. The checkout link still is, because its target is
    on the way to the venv's bind. And a link that already dangles on the host
    is not recreated even where its target names a bound tree.
    """
    layout = _route_layout(tmp_path, monkeypatch)
    home = layout["home"]
    argv = bc.build_bwrap_argv(
        [str(layout["argv0"])],
        layout["stage"],
        executable="/usr/bin/bwrap",
        home=home,
        read_paths=(str(layout["venv"]),),
    )
    assert _symlinks(argv) == [("work", str(home / "code"))], argv

    gone = home / "py" / "gone"
    gone.symlink_to("cpython-3.14.7-linux/retired")
    argv = bc.build_bwrap_argv(
        [str(gone / "bin" / "python3.14")],
        layout["stage"],
        executable="/usr/bin/bwrap",
        home=home,
        read_paths=(str(layout["versioned"]),),
    )
    links = [link for _text, link in _symlinks(argv)]
    assert str(gone) not in links, argv
    assert links == [str(layout["alias"]), str(layout["latest"])], argv


def test_a_route_link_out_of_the_home_is_recreated_whatever_it_names(
    tmp_path, monkeypatch
):
    """The root bind is a bind too: a link from inside the home to a path under
    no mask resolves in there, even where nothing under that path is bound.

    A directory of links on shared storage is the shape: the home link names it,
    and it names the interpreter back under the home. Nothing binds it, because
    nothing in it is the interpreter, and without the home link the route breaks
    at its first hop."""
    root = Path(os.path.realpath(tmp_path))
    home = root / "home"
    versioned = home / "real" / "cpython-3.14.7"
    (versioned / "bin").mkdir(parents=True)
    (versioned / "bin" / "python3.14").write_text("#!/bin/sh\n", encoding="utf-8")
    shared = root / "shared" / "links"
    shared.mkdir(parents=True)
    (shared / "cpython-3.14").symlink_to(versioned)
    (home / "py").symlink_to(shared)
    (root / "stage").mkdir()
    route = home / "py" / "cpython-3.14"
    monkeypatch.setattr(bc.sys, "prefix", str(route))
    monkeypatch.setattr(bc.sys, "base_prefix", str(route))

    argv = bc.build_bwrap_argv(
        [str(route / "bin" / "python3.14")],
        root / "stage",
        executable="/usr/bin/bwrap",
        home=home,
        read_paths=(str(versioned),),
    )
    # Only the home link: the one in the shared directory the root bind shows.
    assert _symlinks(argv) == [(str(shared), str(home / "py"))], argv


def test_the_route_includes_the_home_pyvenv_cfg_names(tmp_path, monkeypatch):
    """Python's startup resolves pyvenv.cfg's `home` before it knows
    sys.base_prefix. A venv made with `--copies` has a real binary in its bin
    directory, so the exec'd path crosses no link, and where sys.base_prefix
    arrives resolved (macOS reports it that way) the alias the venv was made
    through is named by pyvenv.cfg alone. It is recreated all the same."""
    root = Path(os.path.realpath(tmp_path))
    home = root / "home"
    versioned = home / "py" / "cpython-3.14.7-linux"
    (versioned / "bin").mkdir(parents=True)
    alias = home / "py" / "cpython-3.14-linux"
    alias.symlink_to("cpython-3.14.7-linux")
    venv = home / "proj" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (venv / "pyvenv.cfg").write_text(
        f"home = {alias / 'bin'}\nversion = 3.14.7\n", encoding="utf-8"
    )
    (root / "stage").mkdir()
    monkeypatch.setattr(bc.sys, "prefix", str(venv))
    monkeypatch.setattr(bc.sys, "base_prefix", str(versioned))

    argv = bc.build_bwrap_argv(
        [str(venv / "bin" / "python")],
        root / "stage",
        executable="/usr/bin/bwrap",
        home=home,
        read_paths=(str(venv), str(versioned)),
    )
    assert _symlinks(argv) == [("cpython-3.14.7-linux", str(alias))], argv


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
#
# The reader below reads that block the way provider code could, on both
# platforms, so the Linux CI job exercises the real spawn path too. Every
# value it looks for is synthetic (the markers just below), and it reports
# only whether it saw one, never what.

#: A sensitive setting under an ordinary name: not credential-shaped and under
#: no secret prefix, so every name rule passes it and only an allowlist keeps
#: it out of the helper.
_MARKER_NAME = "SYNTHETIC_CORP_DATABASE_URL"
_MARKER_VALUE = (
    "postgres://synthetic-user:synthetic-pass@db.invalid:5432/synthetic-marker"
)
#: The provider's declared credential: its carrier is stdin, never the env.
_DECLARED_NAME = "ACMECLOUD_SESSION"
_DECLARED_VALUE = "synthetic-declared-session-value"
#: An authenticated proxy. It is passed whole, userinfo included: a proxy that
#: needs a credential has no other channel to it.
_PROXY_USERINFO = "synthetic-proxy-user:synthetic-proxy-pass"
_PROXY = f"http://{_PROXY_USERINFO}@proxy.invalid:3128"

_PROCARGS_READER = r"""
import ctypes, ctypes.util, hashlib, json, os, re, sys

# CONFIG is prepended by the test: the needles to look for, the names whose
# presence to report, and the declared credential's digest.


def block(pid):
    # The exec-time block as the kernel keeps it, not os.environ: the
    # environment strings, and everything else the block holds (argv).
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                env = fh.read().split(b"\0")
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                return env, env + fh.read().split(b"\0"), 0
        except OSError as exc:
            return None, None, exc.errno
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not size.value:
        return None, None, ctypes.get_errno()
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return None, None, ctypes.get_errno()
    parts = buf.raw[: size.value].split(b"\0")
    return parts, parts, 0


def seen_in(chunks):
    text = b"\0".join(chunks).decode("utf-8", "replace")
    # Indices into the needles, never the values.
    return [i for i, needle in enumerate(CONFIG["needles"]) if needle in text]


def read(pid):
    parts, everything, err = block(pid)
    if parts is None:
        return {"verdict": "BLOCKED", "errno": err}
    entries = [p for p in parts if re.match(rb"^[A-Za-z_][A-Za-z0-9_]*=", p)]
    names = {p.split(b"=", 1)[0].decode("ascii", "replace") for p in entries}
    seen = seen_in(entries)
    anchor = [
        p.split(b"=", 1)[1].decode("ascii", "replace")
        for p in entries
        if p.startswith(b"OPENAI4S_HOST_HOME_DEV=")
    ]
    return {
        "verdict": "RECOVERED" if seen else "ABSENT",
        "count": len(entries),
        "seen": seen,
        "seen_anywhere": seen_in(everything),  # argv included
        "present": sorted(n for n in CONFIG["watch"] if n in names),
        "anchor": anchor[0] if anchor else None,  # a device number
    }


# Invoked exactly as the helper entrypoint is: oneshot <provider.py> <op> <stage> <flag>.
stage, flag = sys.argv[4], sys.argv[5]
try:
    auth = json.loads(sys.stdin.readline() or "{}")
except ValueError:
    auth = {}
value = auth.get(CONFIG["declared"])
with open(os.path.join(stage, "req.json"), "rb") as fh:
    request = fh.read()
observed = {
    "flag": flag,
    "parent": read(os.getppid()),
    "self": read(os.getpid()),
    # The request file the host staged is a carrier too.
    "req_seen": seen_in([request]),
    "stdin_names": sorted(auth),
    "stdin_carried_declared": isinstance(value, str)
    and hashlib.sha256(value.encode()).hexdigest() == CONFIG["declared_sha"],
}
# One record per spawn, so a spawn that exits 71 is on file as well.
count = len([f for f in os.listdir(stage) if f.startswith("observed-")])
with open(os.path.join(stage, f"observed-{count}.json"), "w") as fh:
    json.dump(observed, fh)
if flag == "1" and CONFIG["refuse_when_wrapped"]:
    os._exit(71)  # what the real helper does when its own probe disagrees
with open(os.path.join(stage, "reply.json"), "w") as fh:
    json.dump({"ok": True, **observed}, fh)
"""

# The daemon stand-in: an ordinary (non-setsid) process holding the markers in
# its exec-time environment, running the real `_run_helper` -> `_spawn_helper`
# path. Only the helper entrypoint may be swapped (for the reader above), and
# `wrap` may be replaced to reach the degraded and exit-71 paths on any host.
_DAEMON = r"""
import json, sys, types
from pathlib import Path

import openai4s.compute.manager as manager
from openai4s.security import byoc_confinement

config = json.loads(Path(sys.argv[1]).read_text("utf-8"))
root = Path(config["root"])
if config["entrypoint"]:
    manager._HELPER_MAIN = config["entrypoint"]
if config["wrap"] == "noop":
    # A boundary the helper's own probe sees through: exit 71 on demand.
    byoc_confinement.wrap = lambda argv, stage, **_kw: list(argv)
elif config["wrap"] == "refused":

    def _refused(argv, stage, **_kw):
        raise byoc_confinement.ConfinementUnavailable("synthetic: no boundary")

    byoc_confinement.wrap = _refused
for sub in ("skills", "data", "stage"):
    (root / sub).mkdir(parents=True, exist_ok=True)
stage = root / "stage"
cfg = types.SimpleNamespace(data_dir=root / "data", skills_dir=root / "skills")
mgr = manager.ComputeManager(cfg)
audits = []
real_audit = mgr._audit


def audit(event, **fields):
    audits.append({"event": event, **fields})
    real_audit(event, **fields)  # and through the real sink, onto stderr


mgr._audit = audit
prov = {"provider_py": config["provider_py"], "meta": {"secret_env": config["declared"]}}
result = {
    "available": byoc_confinement.available()[0],
    "status": mgr.confinement_status(),
    "anchor": byoc_confinement.probe_environment(),
}
try:
    result["reply"] = mgr._run_helper(
        prov, config["op"], config["req"], mgr._provider_creds(prov), stage
    )
except manager.ComputeError as exc:
    result["error_kind"] = exc.error_kind
    result["error"] = str(exc)
result["audits"] = audits
result["observed"] = [
    json.loads(p.read_text("utf-8")) for p in sorted(stage.glob("observed-*.json"))
]
print("RESULT" + json.dumps(result))
"""

#: The sensitive values no helper may be exec'd with. Each is synthetic, and
#: the reader reports them by index.
_NEEDLES = (
    _MARKER_VALUE,
    _DECLARED_VALUE,
    "sandbox-marker-value",
    "synthetic-pg-password",
    "/synthetic/pythonpath",
    "/synthetic/kubeconfig",
)
#: What the helper needs and the daemon stand-in sets: these must arrive.
_REAL_REQUIRED = (
    "HOME",
    "PATH",
    "TZ",
    "LC_TIME",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CONTENT_TRUST",
    "DOCKER_CONTENT_TRUST_SERVER",
    "CONTAINER_HOST",
)
#: Names in the stand-in's environment (set below, or by conftest) that must not.
_REAL_FORBIDDEN = (
    _MARKER_NAME,
    "SANDBOX_MARKER_API_KEY",
    _DECLARED_NAME,
    "PGPASSWORD",
    "PYTHONPATH",
    "KUBECONFIG",
    "OPENAI4S_HOST_NETNS_INO",
    "OPENAI4S_COMPUTE_CONFINEMENT",
    "OPENAI4S_STRUCTURED_LOGS",
    "OPENAI4S_DATA_DIR",
    "OPENAI4S_LLM_API_KEY",
    "OPENAI4S_DEEPSEEK_API_KEY",
    "OPENAI4S_INSTALL_ID",
    "OPENAI4S_SKIP_DOTENV",
)


def _daemon_environment(mode: str, **overrides: str) -> dict[str, str]:
    """The stand-in daemon's environment: this one, plus every marker."""
    return {
        **os.environ,
        _MARKER_NAME: _NEEDLES[0],
        _DECLARED_NAME: _NEEDLES[1],
        "SANDBOX_MARKER_API_KEY": _NEEDLES[2],
        "PGPASSWORD": _NEEDLES[3],
        "PYTHONPATH": _NEEDLES[4],
        "KUBECONFIG": _NEEDLES[5],
        # A forged confinement anchor: only `probe_environment` may supply one.
        "OPENAI4S_HOST_HOME_DEV": "424242",
        "OPENAI4S_HOST_NETNS_INO": "434343",
        "TZ": "UTC",
        "LC_TIME": "C",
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
        "DOCKER_CONTENT_TRUST": "1",
        "DOCKER_CONTENT_TRUST_SERVER": "https://notary.synthetic.invalid",
        "CONTAINER_HOST": "unix:///synthetic/run/podman/podman.sock",
        "OPENAI4S_COMPUTE_CONFINEMENT": mode,
        # The audit sink writes for real, so its output is checked too.
        "OPENAI4S_STRUCTURED_LOGS": "1",
        **overrides,
    }


def _run_the_real_helper_path(
    tmp_path,
    mode: str,
    *,
    wrap: str = "real",
    refuse_when_wrapped: bool = False,
    provider: str | None = None,
    op: str = "probe",
    env: dict[str, str] | None = None,
    python: str = sys.executable,
) -> dict:
    """Drive `_run_helper` in a real daemon stand-in; return what it observed.

    With no `provider` the env reader stands in for the helper entrypoint.
    With one, the real `__main__.py` runs it. `python` is the interpreter the
    stand-in runs under, and so the one it starts the helper with.
    """
    import hashlib

    tmp_path.mkdir(parents=True, exist_ok=True)
    root = tmp_path / "root"
    provider_py = root / "provider" / "provider.py"
    provider_py.parent.mkdir(parents=True)
    provider_py.write_text(provider or "PROVIDER = None\n", encoding="utf-8")
    entrypoint = None
    if provider is None:
        reader = tmp_path / "reader.py"
        reader_config = {
            "needles": list(_NEEDLES),
            "watch": sorted({*_REAL_REQUIRED, *_REAL_FORBIDDEN}),
            "declared": _DECLARED_NAME,
            "declared_sha": hashlib.sha256(_DECLARED_VALUE.encode()).hexdigest(),
            "refuse_when_wrapped": refuse_when_wrapped,
        }
        reader.write_text(
            f"CONFIG = {reader_config!r}\n" + _PROCARGS_READER, encoding="utf-8"
        )
        entrypoint = str(reader)
    config = tmp_path / "daemon.json"
    config.write_text(
        json.dumps(
            {
                "root": str(root),
                "entrypoint": entrypoint,
                "provider_py": str(provider_py),
                "declared": [_DECLARED_NAME],
                "op": op,
                "req": {},
                "wrap": wrap,
            }
        ),
        encoding="utf-8",
    )
    daemon = tmp_path / "daemon.py"
    daemon.write_text(_DAEMON, encoding="utf-8")
    proc = subprocess.run(
        [python, str(daemon), str(config)],
        capture_output=True,
        text=True,
        env=env if env is not None else _daemon_environment(mode),
        timeout=180,
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT")]
    assert proc.returncode == 0 and lines, (
        f"the helper path did not produce a result: rc={proc.returncode} "
        f"stdout={proc.stdout[-300:]!r} stderr={proc.stderr[-600:]!r}"
    )
    result = json.loads(lines[-1][len("RESULT") :])
    result["streams"] = proc.stdout + proc.stderr
    return result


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
    parent = control["observed"][0]["parent"]
    assert (
        parent["verdict"] == "RECOVERED"
    ), f"the unconfined control could not read the daemon; vacuous: {parent}"

    confined = _run_the_real_helper_path(tmp_path / "enforce", "enforce")
    parent = confined["observed"][0]["parent"]
    assert parent["verdict"] == "BLOCKED", (
        "a confined provider helper recovered the daemon's exec-time "
        f"environment via KERN_PROCARGS2: {parent}"
    )


def _expected_flags(mode: str, wrap: str, refused: bool, available: bool) -> list:
    """The `expect_confined` flag of each spawn `_run_helper` should make."""
    if mode == "off":
        return ["0"]
    if wrap == "refused" or (wrap == "real" and not available):
        # No boundary: `enforce` refuses before any spawn, `auto` degrades.
        return [] if mode == "enforce" else ["0"]
    if refused:
        # Wrapped, and the helper's probe answered 71.
        return ["1"] if mode == "enforce" else ["1", "0"]
    return ["1"]


@pytest.mark.parametrize(
    "mode, wrap, refused",
    [
        pytest.param("off", "real", False, id="off"),
        # Confined where this host has a boundary, degraded where it has none.
        pytest.param("auto", "real", False, id="auto"),
        pytest.param("auto", "refused", False, id="auto-degraded"),
        pytest.param("auto", "noop", True, id="auto-exit-71-rerun"),
        # Confined where this host has a boundary, refused where it has none.
        pytest.param("enforce", "real", False, id="enforce"),
        pytest.param("enforce", "refused", False, id="enforce-refused"),
        pytest.param("enforce", "noop", True, id="enforce-exit-71"),
    ],
)
def test_the_helper_is_not_execd_with_the_daemons_credentials(
    tmp_path, mode, wrap, refused
):
    """Its own exec-time block is readable to itself whatever the profile says.

    `(target others)` rightly leaves a process its own arguments, so the only
    way to keep a credential out of that read is to not put it there -- on
    every path that spawns the helper, read back from inside each spawn: the
    reader sees what provider code could see, by KERN_PROCARGS2 on macOS and
    `/proc/self/environ` on Linux, so this runs in the Linux CI job as well.
    """
    result = _run_the_real_helper_path(
        tmp_path, mode, wrap=wrap, refuse_when_wrapped=refused
    )

    observed = result["observed"]
    flags = [spawn["flag"] for spawn in observed]
    assert flags == _expected_flags(mode, wrap, refused, result["available"])
    if mode == "enforce" and (not flags or refused):
        assert result.get("error_kind") == "confinement_unavailable", result
        assert "reply" not in result
    else:
        assert result["reply"]["ok"] is True, result
    for spawn in observed:
        own = spawn["self"]
        assert own["verdict"] == "ABSENT", (
            f"[{mode}/{wrap}] the helper was exec'd with a daemon secret in its "
            f"own environment block: needles {own.get('seen')}"
        )
        assert own["count"] > 0, f"the self-read returned no environment: {own}"
        # Nor in its argv, nor in the request the host staged for it: stdin
        # is the one carrier.
        assert own["seen_anywhere"] == [] and spawn["req_seen"] == [], spawn
        missing = sorted(set(_REAL_REQUIRED) - set(own["present"]))
        assert not missing, f"[{mode}/{wrap}] the helper lost {missing}"
        leaked = sorted(set(own["present"]) & set(_REAL_FORBIDDEN))
        assert not leaked, f"[{mode}/{wrap}] the helper was exec'd with {leaked}"
        # The anchor: synthesized for the wrapped spawn, absent otherwise, and
        # never the forged value the daemon stand-in carries.
        if spawn["flag"] == "1":
            assert own["anchor"] == result["anchor"]["OPENAI4S_HOST_HOME_DEV"]
        else:
            assert own["anchor"] is None
        # The declared credential arrived, on stdin.
        assert spawn["stdin_carried_declared"] is True
        assert spawn["stdin_names"] == sorted([_DECLARED_NAME, "op"])
    degraded = [
        a for a in result["audits"] if a["event"] == "compute_confinement_degraded"
    ]
    assert len(degraded) == (1 if (mode, refused) == ("auto", True) else 0)
    # Nothing the daemon printed, logged or raised carries a secret: the
    # stand-in's streams hold the helper's stderr and the structured audit log.
    reported = (
        result["streams"] + result.get("error", "") + json.dumps(result["audits"])
    )
    assert not [i for i, needle in enumerate(_NEEDLES) if needle in reported]
    if mode == "off":
        # The control: this reader does find the markers where it can read them,
        # so ABSENT above is about the helper's block, not a blind reader.
        assert observed[0]["parent"]["verdict"] == "RECOVERED", observed[0]["parent"]


# --------------------------------------------------------------------------
# an interpreter the boundary hides: no boundary the helper can run in
# --------------------------------------------------------------------------


def _venv_from_home_bin(root: Path) -> tuple[Path, Path] | None:
    """A home, and a checkout's venv made from an interpreter copied to its bin.

    There is no link here for the wrapper to recreate: the venv's python leads
    to a regular file in a directory no prefix covers, so the home tmpfs hides
    it. A copy starts only where its standard library is found without it, as a
    distribution's is (its prefix is compiled in) and a relocatable build's,
    uv's among them, is not; hence the candidates.
    """

    def run(*argv) -> None:
        subprocess.run(argv, check=True, capture_output=True, timeout=120)

    repo = Path(bc.__file__).resolve().parent.parent.parent
    candidates = (sys.executable, "/usr/bin/python3", "/usr/local/bin/python3")
    for n, base in enumerate(candidates):
        home = root / f"home-{n}"
        (home / "bin").mkdir(parents=True)
        venv = home / "work" / "checkout" / ".venv"
        python = venv / "bin" / "python"
        try:
            copied = shutil.copy2(os.path.realpath(base), home / "bin")
            run(copied, "-I", "-m", "venv", "--without-pip", venv)
            [site_packages] = venv.glob("lib/python*/site-packages")
            (site_packages / "repo.pth").write_text(f"{repo}\n", encoding="utf-8")
            run(python, "-I", "-c", "import openai4s.compute.manager")
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        return home, python
    return None


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="bubblewrap is the Linux backend"
)
@pytest.mark.parametrize("mode", ["auto", "enforce"])
def test_an_interpreter_the_boundary_hides_fails_the_self_test(tmp_path, mode):
    """The layout the route walk does not cover, through the real spawn path.

    The self-test ran `/bin/sh`, which starts inside the boundary whatever the
    binds leave out, so it reported a boundary the helper's own interpreter could
    not be exec'd in. bwrap then exited 1, which is not the 71 that says nothing
    ran: `auto` did not degrade, `enforce` did not refuse, and the op failed as
    `unknown_state`, a remote job that may exist.
    """
    bwrap = shutil.which("bwrap")
    with tempfile.TemporaryDirectory() as stage:
        shell = bwrap and bc.build_bwrap_argv(
            ["/bin/sh", "-c", ":"], stage, executable=bwrap
        )
        if not shell or subprocess.run(shell, capture_output=True).returncode != 0:
            pytest.skip("no working bubblewrap on this host")
    layout = _venv_from_home_bin(tmp_path)
    if layout is None:
        pytest.skip("no interpreter here starts from a copy in $HOME/bin")
    home, python = layout

    result = _run_the_real_helper_path(
        tmp_path / "run",
        mode,
        env=_daemon_environment(mode, HOME=str(home)),
        python=str(python),
    )

    status = result["status"]
    assert result["available"] is False, status
    assert (status["state"], status["enforced"]) == ("unavailable", False), status
    # For this reason and no other: bwrap built the boundary, around the home
    # this interpreter is in.
    assert "hides the interpreter itself" in status["detail"], status
    assert str(python) in status["detail"], status
    flags = [spawn["flag"] for spawn in result["observed"]]
    if mode == "enforce":
        assert result.get("error_kind") == "confinement_unavailable", result
        assert flags == []
    else:
        assert "error_kind" not in result, result.get("error")
        assert result["reply"]["ok"] is True, result
        assert flags == ["0"]


# --------------------------------------------------------------------------
# what the helper is exec'd with: an allowlist, on every spawn path
# --------------------------------------------------------------------------
#
# The helper's exec environment used to be the daemon's own minus every name a
# rule recognised, and a rule recognises only what it was written for.
# `_MARKER_NAME` is the case that settles it: a sensitive setting a deployer
# put under an ordinary name, which no name rule can see. Only an allowlist keeps
# it out, and it has to keep it out of every path that spawns the helper --
# the plain launch, the wrapped one, `auto`'s degraded fallback and the rerun
# after the helper's own probe refuses with exit 71.

#: Docker content trust's signing passphrases. Content trust itself is passed,
#: and no deny rule recognises a passphrase, so the exact list is all that
#: keeps these out: it must never name content trust by prefix or wildcard.
_CONTENT_TRUST_PASSPHRASES = {
    "DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE": "synthetic-root-passphrase",
    "DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE": "synthetic-repository-passphrase",
}

#: The daemon variables a helper must not be exec'd with, under synthetic values
#: a failure message may name. The names are the assertion.
_MUST_NOT_ARRIVE = {
    **_CONTENT_TRUST_PASSPHRASES,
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


#: What the docker CLI hands on to the credential helper it starts for a
#: `credsStore` or `credHelpers` entry: the session bus (secretservice),
#: gpg-agent and a pinentry display with its X11 cookie file (pass), WSL
#: interop (Docker Desktop's `.exe` helper). Synthetic locations, none of them
#: a credential.
_CREDENTIAL_HELPER_ENV = {
    "XDG_RUNTIME_DIR": "/synthetic/run/user",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/synthetic/run/user/bus",
    "DISPLAY": ":99",
    "WAYLAND_DISPLAY": "wayland-synthetic",
    "XAUTHORITY": "/synthetic/run/user/gdm/Xauthority",
    "GNUPGHOME": "/synthetic/gnupg",
    "WSL_INTEROP": "/synthetic/run/WSL/1_interop",
    "WSL_DISTRO_NAME": "synthetic-distro",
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
        "DOCKER_CONTENT_TRUST": "1",
        "DOCKER_CONTENT_TRUST_SERVER": "https://notary.synthetic.invalid",
        "CONTAINER_HOST": "unix:///synthetic/run/podman/podman.sock",
        **_CREDENTIAL_HELPER_ENV,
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
    # Content trust arrives and its signing passphrases, which pass every deny
    # rule, do not: only an exact list can tell them apart.
    leaked = sorted(set(_CONTENT_TRUST_PASSPHRASES) & set(env))
    assert not leaked, f"a signing passphrase reached the helper: {leaked}"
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
    # And no listed name is one a deny rule then drops: an entry like that
    # reads as passed and never is, and the docs would list it.
    everything = {name: "synthetic" for name in manager_module._HELPER_ENV_ALLOWLIST}
    assert manager_module._helper_exec_env(everything) == everything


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


def test_the_security_doc_lists_every_name_the_helper_is_execd_with():
    """docs/security.md says the helper gets only the names "listed below",
    and its table is where a deployer looks up which setting still reaches a
    provider and its `docker` children. A name the list passes and the table
    leaves out is one nobody can find. Only the names column counts: the notes
    mention names in passing, and a name a note mentions is not one the row
    lists."""
    from openai4s.compute import manager as manager_module

    text = (Path(__file__).resolve().parents[1] / "docs" / "security.md").read_text(
        encoding="utf-8"
    )
    marker = "What the helper is exec'd with, by category:"
    assert marker in text, "docs/security.md lost the helper environment table"
    table = text.split(marker, 1)[1].lstrip("\n").split("\n\n", 1)[0]
    # | category | names | note |, under the header and its separator row.
    rows = table.splitlines()[2:]
    assert rows and all(row.startswith("|") for row in rows), table
    names = "\n".join(row.split("|")[2] for row in rows)

    def documented(name: str) -> bool:
        if f"`{name}`" in names:
            return True
        if name.startswith("LC_"):
            return "the individual `LC_*` names" in names
        if name.islower():
            return f"`{name.upper()}`" in names and "same names in lowercase" in names
        return False

    missing = sorted(
        name for name in manager_module._HELPER_ENV_ALLOWLIST if not documented(name)
    )
    assert not missing, f"docs/security.md's helper env table omits {missing}"


def test_the_compute_doc_claims_no_more_than_the_allowlist_keeps_out():
    """docs/compute.md said the allowlist means "a credential is never in" the
    helper's environment, while the proxy variables pass whole, userinfo
    included -- docs/security.md's own proxies row calls that an authenticated
    proxy's credential. A deployer with `user:pass@` in HTTPS_PROXY read that
    nothing secret reaches a networked helper. What the list does keep out is
    every credential a provider declares in `secret_env`."""
    from openai4s.compute import manager as manager_module

    docs = Path(__file__).resolve().parents[1] / "docs"
    compute = " ".join((docs / "compute.md").read_text(encoding="utf-8").split())
    security = " ".join((docs / "security.md").read_text(encoding="utf-8").split())
    marker = "The helper process itself is exec'd with"
    assert marker in compute, "docs/compute.md lost its helper environment paragraph"
    paragraph = compute.split(marker, 1)[1].split("[`docs/security.md`]", 1)[0]
    assert "a credential is never in it" not in paragraph
    assert "no credential a provider declares in `secret_env` is ever in it" in (
        paragraph
    )
    assert "passed whole, userinfo included" in paragraph
    assert "userinfo included" in security.split("| proxies |", 1)[1].split("|")[1]
    # The two other URL-valued names pass whole too, and both docs say so.
    passed_whole = paragraph.split("passed whole, userinfo included", 1)[0]
    docker_row = security.split("| docker CLI |", 1)[1].split("|")[1]
    for name in ("CONTAINER_HOST", "DOCKER_CONTENT_TRUST_SERVER"):
        assert name in manager_module._HELPER_ENV_ALLOWLIST
        assert f"`{name}`" in passed_whole, name
        assert f"`{name}`" in docker_row.split("userinfo included", 1)[0], name

    # The facts both docs state: the declared credential stays out, and an
    # authenticated proxy URL goes in unchanged.
    env = manager_module._helper_exec_env(
        {"PATH": os.defpath, "HTTPS_PROXY": _PROXY, _DECLARED_NAME: _DECLARED_VALUE},
        (_DECLARED_NAME,),
    )
    assert env == {"PATH": os.defpath, "HTTPS_PROXY": _PROXY}


def test_the_agent_guide_summarises_every_name_the_helper_is_execd_with():
    """CLAUDE.md (AGENTS.md is a symlink to it) sums the list up in one
    parenthetical, then says a daemon variable outside "that list" never
    reaches the helper. When the list gained the docker credential helpers'
    names the summary still stopped at `DOCKER_*`, so an agent reading it
    concluded the session bus, the display, gpg and WSL interop never reach
    the helper's docker children. Every listed name has to fall under a term
    the summary uses, and a name with no term here has to be spelled out."""
    from openai4s.compute import manager as manager_module

    guide = " ".join(
        (Path(__file__).resolve().parents[1] / "CLAUDE.md")
        .read_text(encoding="utf-8")
        .split()
    )
    marker = "(`_HELPER_ENV_ALLOWLIST` in `compute/manager.py`:"
    assert marker in guide, "CLAUDE.md lost its summary of the helper allowlist"
    summary = guide.split(marker, 1)[1].split("with every deny rule", 1)[0]

    def term(name: str) -> str:
        if name.startswith(("LANG", "LC_")):
            return "locale"
        if name.lower().endswith("_proxy"):
            return "proxies in both spellings"
        if name.startswith("DOCKER_CONTENT_TRUST"):
            return "content trust"
        if name.startswith("DOCKER_"):
            return "`DOCKER_*`"
        if name.startswith("WSL_"):
            return "WSL-interop"
        return {
            "USER": "identity",
            "LOGNAME": "identity",
            "TMPDIR": "temp dirs",
            "TMP": "temp dirs",
            "TEMP": "temp dirs",
            "SSL_CERT_FILE": "CA bundles",
            "SSL_CERT_DIR": "CA bundles",
            "REQUESTS_CA_BUNDLE": "CA bundles",
            "CURL_CA_BUNDLE": "CA bundles",
            "XDG_RUNTIME_DIR": "session-bus",
            "DBUS_SESSION_BUS_ADDRESS": "session-bus",
            "DISPLAY": "display",
            "WAYLAND_DISPLAY": "display",
            "XAUTHORITY": "display",
            "GNUPGHOME": "gpg",
        }.get(name, name)

    missing = sorted(
        name
        for name in manager_module._HELPER_ENV_ALLOWLIST
        if term(name) not in summary
    )
    assert not missing, f"CLAUDE.md's helper allowlist summary leaves out {missing}"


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


# --------------------------------------------------------------------------
# the confined helper still passes its own probe: the positive control
# --------------------------------------------------------------------------
#
# An allowlist that drops something the helper needs does not fail loudly. The
# helper's probe resolves `~` and checks it against the boundary the host built
# around its own `Path.home()`. Without HOME it probes the passwd home instead,
# finds it readable and exits 71 -- and `auto` answers that by rerunning the
# helper unconfined while `confinement_status()` still says active, because
# the self-test builds its own probe. So this runs the real entrypoint and a
# real provider under the real boundary, with a home that is not the passwd
# one, and asserts the helper got through its probe rather than around it.

_FACTS_PROVIDER = r"""
import hashlib, os, re, urllib.request

# CONFIG is prepended by the test.


def _fetch(url):
    # Through the proxies in this process's environment and nothing else: an
    # operating-system proxy setting is not what is under test, and with no
    # proxy in the environment there is nothing to fetch through.
    proxies = urllib.request.getproxies_environment()
    if "https" not in proxies:
        return "ERR:no https proxy in the helper environment"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    try:
        with opener.open(url, timeout=30) as response:
            return "OK:" + response.read().decode("ascii", "replace")
    except Exception as exc:
        return "ERR:" + type(exc).__name__ + ": " + str(exc)[:300]


def _facts(creds):
    try:
        listing = os.listdir(CONFIG["fake_home"])
        home = "VISIBLE" if CONFIG["canary"] in listing else "HIDDEN"
    except PermissionError:
        home = "DENIED"
    except OSError as exc:
        home = "ERR:" + type(exc).__name__
    text = "\0".join(f"{k}={v}" for k, v in os.environ.items())
    value = creds.get(CONFIG["declared"])
    facts = {
        # DENIED under Seatbelt, HIDDEN under the bwrap tmpfs, VISIBLE unconfined.
        "home": home,
        "home_env_is_the_fake_home": os.environ.get("HOME") == CONFIG["fake_home"],
        "anchor": "OPENAI4S_HOST_HOME_DEV" in os.environ,
        "seen": [i for i, needle in enumerate(CONFIG["needles"]) if needle in text],
        "cred_on_stdin": isinstance(value, str)
        and hashlib.sha256(value.encode()).hexdigest() == CONFIG["declared_sha"],
    }
    if CONFIG.get("fetch"):
        facts["fetch"] = _fetch(CONFIG["fetch"])
    return facts


class _FactsProvider:
    secret_env_prefixes = ()
    token_scrub_regex = re.compile(r"zzzz-never-matches")

    def __init__(self, *, repl=False):
        self._creds = {}

    def apply_auth(self, creds):
        self._creds = dict(creds)

    def import_and_patch(self):
        pass

    def list_owned(self, install_id):
        return [{"facts": _facts(self._creds)}]


PROVIDER = _FactsProvider
"""


@pytest.mark.parametrize("mode", ["auto", "enforce"])
def test_the_confined_helper_still_passes_its_own_probe(tmp_path, mode):
    """HOME is load-bearing, proven by running the probe it feeds.

    The fake home sits outside every read root the boundary re-opens (the
    provider directory, the stage, the interpreter), or the profile's later
    allowances would hand it back and the probe would fail for that reason
    instead. `reconcile` is the op because it never touches the stage path
    check, which rejects macOS's default per-user temp directory.
    """
    import hashlib

    home = tmp_path / "home"
    home.mkdir()
    (home / "canary.txt").write_text("synthetic canary", encoding="utf-8")
    config = {
        "fake_home": str(home),
        "canary": "canary.txt",
        "declared": _DECLARED_NAME,
        "declared_sha": hashlib.sha256(_DECLARED_VALUE.encode()).hexdigest(),
        "needles": list(_NEEDLES),
    }
    result = _run_the_real_helper_path(
        tmp_path / "run",
        mode,
        provider=f"CONFIG = {config!r}\n" + _FACTS_PROVIDER,
        op="reconcile",
        env=_daemon_environment(mode, HOME=str(home)),
    )

    assert not [i for i, needle in enumerate(_NEEDLES) if needle in result["streams"]]
    degraded = [
        a for a in result["audits"] if a["event"] == "compute_confinement_degraded"
    ]
    assert not degraded, (
        "the helper's own probe refused the boundary the host applied, and "
        "auto reran it unconfined"
    )
    if not result["available"]:
        # No boundary on this host: enforce refuses, auto runs unconfined (and
        # says so through confinement_status). There is no probe to pass.
        if mode == "enforce":
            assert result.get("error_kind") == "confinement_unavailable", result
            return
        facts = result["reply"]["sandboxes"][0]["facts"]
        assert facts["home"] == "VISIBLE" and facts["anchor"] is False, facts
    else:
        assert "error_kind" not in result, result.get("error")
        facts = result["reply"]["sandboxes"][0]["facts"]
        # The helper got through its probe and ran under the boundary: the home
        # the host named is out of reach from inside.
        assert facts["home"] in ("DENIED", "HIDDEN"), facts
        assert facts["anchor"] is True, facts
    assert facts["home_env_is_the_fake_home"] is True, facts
    assert facts["seen"] == [], facts
    assert facts["cred_on_stdin"] is True, facts


# --------------------------------------------------------------------------
# a private CA and an authenticated proxy, used from inside the helper
# --------------------------------------------------------------------------
#
# "The trust-store and proxy variables are in the helper's environment" is not
# "TLS through the proxy works in there". So the helper -- the real entrypoint
# and a real provider, under the real boundary where this host has one --
# fetches an HTTPS URL through an authenticated proxy, from a server whose
# certificate a CA minted for this test signed. Both servers are on loopback
# and the proxy answers CONNECT only for the one name the certificate carries,
# so nothing is resolved or reached beyond this machine. The CA and its key are
# made at run time: a committed key, even a throwaway one, is what the source
# secret scan exists to refuse.

_PKI_CA_CNF = """\
[req]
distinguished_name = dn
prompt = no
x509_extensions = v3_ca
[dn]
CN = synthetic-test-ca
[v3_ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""
# The extensions Python's default context insists on since 3.13
# (VERIFY_X509_STRICT): key identifiers both ways, a SAN, critical constraints.
_PKI_LEAF_CNF = """\
[req]
distinguished_name = dn
prompt = no
[dn]
CN = upstream.invalid
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:upstream.invalid
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
"""


def _private_pki(directory: Path) -> dict[str, Path]:
    """A throwaway CA and a certificate for upstream.invalid it signed."""
    directory.mkdir(parents=True)
    (directory / "ca.cnf").write_text(_PKI_CA_CNF, encoding="utf-8")
    (directory / "leaf.cnf").write_text(_PKI_LEAF_CNF, encoding="utf-8")
    openssl = shutil.which("openssl") or "openssl"

    def run(*args: str) -> None:
        subprocess.run(
            [openssl, *args], check=True, capture_output=True, cwd=directory, timeout=60
        )

    run(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
        *("-config", "ca.cnf", "-keyout", "ca-key.pem", "-out", "ca.pem"),
    )
    run(
        *("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", "leaf.cnf"),
        *("-keyout", "leaf-key.pem", "-out", "leaf.csr"),
    )
    run(
        *("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem"),
        *("-set_serial", "2", "-days", "2", "-extfile", "leaf.cnf"),
        *("-extensions", "leaf", "-out", "leaf.pem"),
    )
    return {
        "ca": directory / "ca.pem",
        "cert": directory / "leaf.pem",
        "key": directory / "leaf-key.pem",
    }


@contextlib.contextmanager
def _https_upstream(pki: dict[str, Path]):
    """An HTTPS server on loopback presenting the private CA's certificate."""
    import http.server
    import ssl
    import threading

    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"pong-synthetic"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pki["cert"], pki["key"])
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def _connect_proxy(upstream_port: int):
    """A CONNECT proxy on loopback that demands `_PROXY_USERINFO`.

    It tunnels `upstream.invalid:443` to the loopback upstream and answers 407
    to anything else, so a request that did not carry the proxy's credential,
    or went anywhere else, fails rather than finding another route. The log
    records what was asked and whether it was authorised -- never the
    credential.
    """
    import base64
    import socket
    import socketserver
    import threading

    expected = "Basic " + base64.b64encode(_PROXY_USERINFO.encode()).decode("ascii")
    log: list[dict] = []

    def pump(source, sink):
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                sink.sendall(data)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                sink.shutdown(socket.SHUT_WR)

    class Connect(socketserver.BaseRequestHandler):
        def handle(self):
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                head += chunk
            head, _, rest = head.partition(b"\r\n\r\n")
            request_line, *header_lines = head.decode("latin-1").split("\r\n")
            headers = {
                name.strip().lower(): value.strip()
                for name, _, value in (line.partition(":") for line in header_lines)
            }
            method, _, remainder = request_line.partition(" ")
            target = remainder.partition(" ")[0]
            authorised = headers.get("proxy-authorization") == expected
            log.append({"method": method, "target": target, "authorised": authorised})
            if not authorised or (method, target) != (
                "CONNECT",
                "upstream.invalid:443",
            ):
                self.request.sendall(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b"Content-Length: 0\r\n\r\n"
                )
                return
            upstream = socket.create_connection(
                ("127.0.0.1", upstream_port), timeout=30
            )
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            back = threading.Thread(target=pump, args=(upstream, self.request))
            back.start()
            pump(self.request, upstream)
            back.join(timeout=30)
            upstream.close()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Connect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1], log
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(
    shutil.which("openssl") is None,
    reason="mints its throwaway CA with the openssl CLI",
)
@pytest.mark.parametrize("mode", ["off", "auto"])
def test_a_private_ca_and_an_authenticated_proxy_work_inside_the_helper(tmp_path, mode):
    """The trust store and the proxy survive the allowlist, and still work.

    `auto` runs the helper under the boundary wherever this host has one, so
    there the fetch is made from inside it: the CA file has to be readable in
    there, which a path outside the user's home is.
    """
    import hashlib

    pki = _private_pki(tmp_path / "pki")
    home = tmp_path / "home"
    home.mkdir()
    (home / "canary.txt").write_text("synthetic canary", encoding="utf-8")
    config = {
        "fake_home": str(home),
        "canary": "canary.txt",
        "declared": _DECLARED_NAME,
        "declared_sha": hashlib.sha256(_DECLARED_VALUE.encode()).hexdigest(),
        "needles": list(_NEEDLES),
        "fetch": "https://upstream.invalid/ping",
    }
    with (
        _https_upstream(pki) as upstream_port,
        _connect_proxy(upstream_port) as (
            proxy_port,
            log,
        ),
    ):
        proxy = f"http://{_PROXY_USERINFO}@127.0.0.1:{proxy_port}"
        result = _run_the_real_helper_path(
            tmp_path / "run",
            mode,
            provider=f"CONFIG = {config!r}\n" + _FACTS_PROVIDER,
            op="reconcile",
            env=_daemon_environment(
                mode,
                HOME=str(home),
                HTTPS_PROXY=proxy,
                https_proxy=proxy,
                SSL_CERT_FILE=str(pki["ca"]),
            ),
        )

    assert "error_kind" not in result, result.get("error")
    facts = result["reply"]["sandboxes"][0]["facts"]
    assert facts["fetch"] == "OK:pong-synthetic", facts["fetch"]
    # One tunnel, authorised by the credential the proxy URL carried.
    assert log == [
        {"method": "CONNECT", "target": "upstream.invalid:443", "authorised": True}
    ]
    if mode == "auto" and result["available"]:
        # Fetched from inside the boundary: the home it names is out of reach.
        assert facts["home"] in ("DENIED", "HIDDEN"), facts
    assert facts["seen"] == [], facts
    assert not [i for i, needle in enumerate(_NEEDLES) if needle in result["streams"]]


# --------------------------------------------------------------------------
# the shipped provider's docker CLI, behind the allowlist
# --------------------------------------------------------------------------

#: A stand-in `docker` that answers the shipped nvidia provider's availability
#: probe and its `ps`, reporting by name which settings reached it -- its own,
#: and the ones it would hand on to a credential helper -- and, apart from
#: those, which content-trust signing passphrases did.
_FAKE_DOCKER = """\
#!/bin/sh
case "$1" in
  version) echo "Docker version 0.0.0-synthetic"; exit 0 ;;
  ps)
    seen=""
    [ -n "${DOCKER_HOST+set}" ] && seen="${seen}DOCKER_HOST+"
    [ -n "${DOCKER_CONTEXT+set}" ] && seen="${seen}DOCKER_CONTEXT+"
    [ -n "${DOCKER_CONFIG+set}" ] && seen="${seen}DOCKER_CONFIG+"
    [ -n "${DOCKER_CERT_PATH+set}" ] && seen="${seen}DOCKER_CERT_PATH+"
    [ -n "${DOCKER_TLS_VERIFY+set}" ] && seen="${seen}DOCKER_TLS_VERIFY+"
    [ -n "${DOCKER_CONTENT_TRUST+set}" ] && seen="${seen}DOCKER_CONTENT_TRUST+"
    [ -n "${DOCKER_CONTENT_TRUST_SERVER+set}" ] && seen="${seen}DOCKER_CONTENT_TRUST_SERVER+"
    [ -n "${CONTAINER_HOST+set}" ] && seen="${seen}CONTAINER_HOST+"
    [ -n "${XDG_RUNTIME_DIR+set}" ] && seen="${seen}XDG_RUNTIME_DIR+"
    [ -n "${DBUS_SESSION_BUS_ADDRESS+set}" ] && seen="${seen}DBUS_SESSION_BUS_ADDRESS+"
    [ -n "${DISPLAY+set}" ] && seen="${seen}DISPLAY+"
    [ -n "${WAYLAND_DISPLAY+set}" ] && seen="${seen}WAYLAND_DISPLAY+"
    [ -n "${XAUTHORITY+set}" ] && seen="${seen}XAUTHORITY+"
    [ -n "${GNUPGHOME+set}" ] && seen="${seen}GNUPGHOME+"
    [ -n "${WSL_INTEROP+set}" ] && seen="${seen}WSL_INTEROP+"
    [ -n "${WSL_DISTRO_NAME+set}" ] && seen="${seen}WSL_DISTRO_NAME+"
    signing=""
    [ -n "${DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE+set}" ] && signing="${signing}DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE+"
    [ -n "${DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE+set}" ] && signing="${signing}DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE+"
    marker=absent
    [ -n "${@MARKER@+set}" ] && marker=present
    printf 'synthetic-cid\\tdocker=%s,signing=%s,marker=%s\\n' "$seen" "$signing" "$marker"
    exit 0 ;;
esac
echo "unexpected docker call: $1" >&2
exit 1
"""


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_the_nvidia_providers_docker_cli_still_gets_its_settings(tmp_path, mode):
    """The shipped provider shells out to `docker`, which inherits the helper's
    environment, so the DOCKER_* settings are on the allowlist for it. So is
    what docker hands on to a configured credential helper: without the
    session bus a `secretservice` store fails `docker login` and `docker run`
    with "Cannot autolaunch D-Bus without X11 $DISPLAY", which the provider
    reports as transient. So is content trust, which the CLI reads from no
    config file: dropping DOCKER_CONTENT_TRUST let the provider pull images a
    deployer's signing policy would have refused. Its signing passphrases are
    not, though no deny rule recognises them. This runs the real entrypoint
    and the real provider.py (`reconcile` -> `docker ps`) against a stand-in
    CLI on PATH, under the boundary where there is one.
    """
    import stat

    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(_FAKE_DOCKER.replace("@MARKER@", _MARKER_NAME), encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    provider = (
        Path(__file__).resolve().parent.parent
        / "skills"
        / "remote-compute-nvidia"
        / "provider.py"
    ).read_text(encoding="utf-8")
    result = _run_the_real_helper_path(
        tmp_path / "run",
        mode,
        provider=provider,
        op="reconcile",
        env=_daemon_environment(
            mode,
            PATH=str(bindir) + os.pathsep + os.environ.get("PATH", os.defpath),
            **_CREDENTIAL_HELPER_ENV,
            **_CONTENT_TRUST_PASSPHRASES,
        ),
    )

    assert "error_kind" not in result, result.get("error")
    [sandbox] = result["reply"]["sandboxes"]
    assert sandbox["sandbox_id"] == "synthetic-cid"
    seen = {name for name in sandbox["tags"]["docker"].split("+") if name}
    assert seen == {
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CONTENT_TRUST",
        "DOCKER_CONTENT_TRUST_SERVER",
        "CONTAINER_HOST",
        *_CREDENTIAL_HELPER_ENV,
    }
    assert sandbox["tags"]["signing"] == "", sandbox["tags"]["signing"]
    assert sandbox["tags"]["marker"] == "absent"
    assert not [i for i, needle in enumerate(_NEEDLES) if needle in result["streams"]]
    assert not _values_in(result["streams"], _CONTENT_TRUST_PASSPHRASES.values())
