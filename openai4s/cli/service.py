"""`openai4s service`: keep the daemon running under the OS's own supervisor (G-12).

Nothing restarted a daemon that crashed, and nothing started one after a
reboot; only the container image had a restart policy. This writes a
*user-level* unit -- a launchd agent on macOS, a systemd user unit on Linux --
that starts `openai4s serve` for one data directory, restarts it when it
crashes (not when `openai4s stop` ends it cleanly), with a throttle, and
appends its output to ``<data_dir>/logs/service.out`` beside the event log.

`install` writes the unit and asks the supervisor to load it; `uninstall`
unloads and removes it; `status` asks the supervisor; `print` shows the unit
and the commands without touching anything. No root, no system directory.

Every supervisor call goes through an injectable ``runner``, and the platform
is a parameter, so the tests check the generated text and the argv on either
platform without ever loading a unit.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

#: Restart a crashed daemon no sooner than this (seconds).
RESTART_DELAY_S = 10
#: launchd's spacing between (re)starts.
THROTTLE_S = 30
#: systemd gives up after this many starts per hour (a crash loop).
START_LIMIT_BURST = 5
START_LIMIT_INTERVAL_S = 3600

LAUNCHD = "launchd"
SYSTEMD = "systemd"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _default_runner(argv: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=60, check=False
    )


def flavor(platform: str | None = None) -> str | None:
    """`LAUNCHD` on macOS, `SYSTEMD` on Linux, None elsewhere."""
    name = sys.platform if platform is None else platform
    if name == "darwin":
        return LAUNCHD
    if name.startswith("linux"):
        return SYSTEMD
    return None


def _default_data_dir() -> Path:
    return Path.home() / ".openai4s"


def unit_name(data_dir: Path) -> str:
    """``openai4s`` for the default data dir, else ``openai4s-<8 hex>``.

    One unit per data directory, so a second instance gets its own.
    """
    resolved = Path(data_dir).expanduser()
    if resolved == _default_data_dir():
        return "openai4s"
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    return f"openai4s-{digest}"


@dataclass(frozen=True)
class Spec:
    """Everything a unit says: what runs, for which data dir, logging where."""

    name: str
    data_dir: Path
    command: tuple[str, ...]
    log_path: Path

    @property
    def label(self) -> str:
        """``org.openai4s.daemon`` (``-<8 hex>`` for another data dir)."""
        return "org.openai4s." + self.name.replace("openai4s", "daemon", 1)


def spec_for(cfg, *, python: str | None = None) -> Spec:
    """The unit for this config: `serve` on its host and port, its data dir."""
    data_dir = Path(cfg.data_dir).expanduser()
    command = (
        python or sys.executable,
        "-m",
        "openai4s",
        "serve",
        "--no-browser",
        "--host",
        str(cfg.host),
        "--port",
        str(cfg.port),
        "--data-dir",
        str(data_dir),
    )
    return Spec(
        name=unit_name(data_dir),
        data_dir=data_dir,
        command=command,
        log_path=data_dir / "logs" / "service.out",
    )


# --------------------------------------------------------------------------
# launchd (macOS)
# --------------------------------------------------------------------------


def launchd_path(spec: Spec, home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{spec.label}.plist"


def launchd_plist(spec: Spec) -> str:
    """A user LaunchAgent: start at login, restart after a crash, throttled.

    ``KeepAlive.SuccessfulExit = false`` restarts only an exit that was not
    clean, so `openai4s stop` (SIGTERM, exit 0) really stops it.
    """

    def string(value: object) -> str:
        return f"<string>{_xml_escape(str(value))}</string>"

    arguments = "\n".join(f"    {string(part)}" for part in spec.command)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"  <key>Label</key>\n  {string(spec.label)}\n"
        "  <key>ProgramArguments</key>\n  <array>\n"
        f"{arguments}\n"
        "  </array>\n"
        "  <key>EnvironmentVariables</key>\n  <dict>\n"
        "    <key>OPENAI4S_NO_OPEN</key>\n    <string>1</string>\n"
        "  </dict>\n"
        f"  <key>WorkingDirectory</key>\n  {string(spec.data_dir)}\n"
        "  <key>RunAtLoad</key>\n  <true/>\n"
        "  <key>KeepAlive</key>\n  <dict>\n"
        "    <key>SuccessfulExit</key>\n    <false/>\n"
        "  </dict>\n"
        f"  <key>ThrottleInterval</key>\n  <integer>{THROTTLE_S}</integer>\n"
        f"  <key>StandardOutPath</key>\n  {string(spec.log_path)}\n"
        f"  <key>StandardErrorPath</key>\n  {string(spec.log_path)}\n"
        "</dict>\n"
        "</plist>\n"
    )


def _gui_domain(uid: int | None = None) -> str:
    return f"gui/{os.getuid() if uid is None else uid}"


def launchd_commands(
    spec: Spec, path: Path, *, uid: int | None = None
) -> dict[str, list[list[str]]]:
    domain = _gui_domain(uid)
    target = f"{domain}/{spec.label}"
    return {
        "install": [["launchctl", "bootstrap", domain, str(path)]],
        "uninstall": [["launchctl", "bootout", target]],
        "status": [["launchctl", "print", target]],
    }


# --------------------------------------------------------------------------
# systemd (Linux)
# --------------------------------------------------------------------------


def systemd_path(spec: Spec, home: Path | None = None) -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") if home is None else None
    root = Path(base) if base else (home or Path.home()) / ".config"
    return root / "systemd" / "user" / f"{spec.name}.service"


def _systemd_quote(value: str) -> str:
    """One ExecStart word: quoted when needed, `%` doubled (a specifier)."""
    text = str(value).replace("%", "%%")
    if text and not any(c in text for c in " \t\"'\\;$"):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def systemd_unit(spec: Spec) -> str:
    """A user unit: restart on failure, give up after a crash loop."""
    exec_start = " ".join(_systemd_quote(part) for part in spec.command)
    log = str(spec.log_path).replace("%", "%%")
    return (
        "[Unit]\n"
        f"Description=OpenAI4S daemon ({spec.name})\n"
        "After=network-online.target\n"
        f"StartLimitIntervalSec={START_LIMIT_INTERVAL_S}\n"
        f"StartLimitBurst={START_LIMIT_BURST}\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={exec_start}\n"
        "Environment=OPENAI4S_NO_OPEN=1\n"
        f"WorkingDirectory={_systemd_quote(str(spec.data_dir))}\n"
        "Restart=on-failure\n"
        f"RestartSec={RESTART_DELAY_S}\n"
        f"StandardOutput=append:{log}\n"
        f"StandardError=append:{log}\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def systemd_commands(spec: Spec, path: Path) -> dict[str, list[list[str]]]:
    unit = f"{spec.name}.service"
    return {
        "install": [
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", unit],
        ],
        "uninstall": [
            ["systemctl", "--user", "disable", "--now", unit],
            ["systemctl", "--user", "daemon-reload"],
        ],
        "status": [["systemctl", "--user", "status", unit, "--no-pager"]],
    }


# --------------------------------------------------------------------------
# the command
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    flavor: str
    path: Path
    text: str
    commands: dict[str, list[list[str]]]


def plan(
    spec: Spec,
    *,
    platform: str | None = None,
    home: Path | None = None,
    uid: int | None = None,
) -> Plan | None:
    kind = flavor(platform)
    if kind == LAUNCHD:
        path = launchd_path(spec, home)
        return Plan(
            kind, path, launchd_plist(spec), launchd_commands(spec, path, uid=uid)
        )
    if kind == SYSTEMD:
        path = systemd_path(spec, home)
        return Plan(kind, path, systemd_unit(spec), systemd_commands(spec, path))
    return None


def _run_all(commands: list[list[str]], runner: Runner, out, err) -> int:
    for argv in commands:
        try:
            done = runner(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"error: could not run {argv[0]}: {exc}", file=err)
            return 1
        text = ((done.stdout or "") + (done.stderr or "")).strip()
        if text:
            print(text, file=out if done.returncode == 0 else err)
        if done.returncode != 0:
            print(f"error: `{' '.join(argv)}` exited {done.returncode}", file=err)
            return done.returncode or 1
    return 0


def run(
    action: str,
    cfg,
    *,
    platform: str | None = None,
    home: Path | None = None,
    uid: int | None = None,
    runner: Runner | None = None,
    daemon_running: bool = False,
    dry_run: bool = False,
    out=None,
    err=None,
) -> int:
    """`openai4s service <action>`; returns the exit status."""
    out = out or sys.stdout
    err = err or sys.stderr
    runner = runner or _default_runner
    spec = spec_for(cfg)
    found = plan(spec, platform=platform, home=home, uid=uid)
    if found is None:
        print(
            "error: `openai4s service` supports macOS (launchd) and Linux "
            "(systemd user units). On Windows, run OpenAI4S inside WSL2; in a "
            "container, use the container's restart policy.",
            file=err,
        )
        return 2
    if action == "print":
        print(f"# {found.path}", file=out)
        print(found.text, file=out, end="")
        print("", file=out)
        for name in ("install", "uninstall", "status"):
            for argv in found.commands[name]:
                print(f"# {name}: {' '.join(argv)}", file=out)
        return 0
    if action == "status":
        state = "installed" if found.path.exists() else "not installed"
        print(f"unit: {found.path} ({state})", file=out)
        if not found.path.exists():
            return 1
        return _run_all(found.commands["status"], runner, out, err)
    if action == "install":
        if dry_run:
            print(f"would write {found.path}", file=out)
            for argv in found.commands["install"]:
                print(f"would run: {' '.join(argv)}", file=out)
            return 0
        if daemon_running:
            print(
                "error: a daemon is already running for this data dir; the "
                "service starts its own. Stop it first (`openai4s stop`), then "
                "run `openai4s service install` again.",
                file=err,
            )
            return 1
        found.path.parent.mkdir(parents=True, exist_ok=True)
        spec.log_path.parent.mkdir(parents=True, exist_ok=True)
        found.path.write_text(found.text, encoding="utf-8")
        print(f"wrote {found.path}", file=out)
        code = _run_all(found.commands["install"], runner, out, err)
        if code == 0:
            print(
                f"installed: the daemon now starts at login and restarts after "
                f"a crash; its output goes to {spec.log_path}. `openai4s "
                "service uninstall` removes it.",
                file=out,
            )
        return code
    if action == "uninstall":
        if not found.path.exists():
            print(f"not installed: {found.path} does not exist", file=out)
            return 0
        if dry_run:
            for argv in found.commands["uninstall"]:
                print(f"would run: {' '.join(argv)}", file=out)
            print(f"would remove {found.path}", file=out)
            return 0
        # Unload first; a unit that was never loaded is still removed.
        _run_all(found.commands["uninstall"][:1], runner, out, err)
        found.path.unlink()
        print(f"removed {found.path}", file=out)
        for argv in found.commands["uninstall"][1:]:
            _run_all([argv], runner, out, err)
        return 0
    raise ValueError(f"unknown service action {action!r}")


__all__ = [
    "LAUNCHD",
    "SYSTEMD",
    "Plan",
    "Spec",
    "flavor",
    "launchd_plist",
    "plan",
    "run",
    "spec_for",
    "systemd_unit",
    "unit_name",
]
