"""G-15: `./setup.sh` puts `openai4s` on PATH without overwriting anything.

The CLI landed in the checkout's `.venv/bin`, which a new terminal does not
have on PATH, and the daemon's own banner had to say "without it on PATH:
`uv run openai4s url`". setup.sh now links the entry point into
`~/.local/bin` -- only where nothing is, or where a link it made before is --
and otherwise prints the one line to add to a shell profile.

Each case runs a copy of the real setup.sh in a temporary checkout, under a
temporary HOME, with a stub `uv` that succeeds without installing anything.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="setup.sh is POSIX-only")

_REPO = Path(__file__).resolve().parents[1]


def _checkout(tmp_path: Path) -> tuple[Path, Path, Path]:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    shutil.copy2(_REPO / "setup.sh", checkout / "setup.sh")
    entry = checkout / ".venv" / "bin" / "openai4s"
    entry.parent.mkdir(parents=True)
    entry.write_text("#!/bin/sh\necho openai4s-stub\n", encoding="utf-8")
    entry.chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    uv = stubs / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    return checkout, stubs, home


def _run(checkout: Path, stubs: Path, home: Path, *args, extra_path: str = ""):
    path = os.pathsep.join(
        part for part in (str(stubs), extra_path, "/usr/bin", "/bin") if part
    )
    return subprocess.run(
        ["bash", str(checkout / "setup.sh"), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": path, "HOME": str(home)},
        check=False,
    )


def test_links_into_an_empty_local_bin(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)

    result = _run(checkout, stubs, home)

    assert result.returncode == 0, result.stderr
    link = home / ".local" / "bin" / "openai4s"
    assert link.is_symlink()
    assert os.readlink(link) == str(checkout / ".venv" / "bin" / "openai4s")
    # ~/.local/bin is not on this PATH: say how to add it
    assert 'export PATH="$HOME/.local/bin:$PATH"' in result.stdout


def test_says_any_terminal_when_local_bin_is_on_path(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)

    result = _run(checkout, stubs, home, extra_path=str(home / ".local" / "bin"))

    assert result.returncode == 0, result.stderr
    assert "`openai4s <command>` from any terminal" in result.stdout


def test_replaces_a_link_it_made_for_another_checkout(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)
    link = home / ".local" / "bin" / "openai4s"
    link.parent.mkdir(parents=True)
    os.symlink("/gone/old-checkout/.venv/bin/openai4s", link)

    result = _run(checkout, stubs, home)

    assert result.returncode == 0, result.stderr
    assert os.readlink(link) == str(checkout / ".venv" / "bin" / "openai4s")


def test_never_overwrites_a_foreign_file(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)
    foreign = home / ".local" / "bin" / "openai4s"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("#!/bin/sh\necho somebody else's tool\n", encoding="utf-8")

    result = _run(checkout, stubs, home)

    assert result.returncode == 0, result.stderr
    assert not foreign.is_symlink()
    assert "somebody else's tool" in foreign.read_text(encoding="utf-8")
    assert "left alone" in result.stdout
    assert f'export PATH="{checkout}/.venv/bin:$PATH"' in result.stdout


def test_never_overwrites_a_foreign_link(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)
    foreign = home / ".local" / "bin" / "openai4s"
    foreign.parent.mkdir(parents=True)
    os.symlink("/usr/bin/true", foreign)

    result = _run(checkout, stubs, home)

    assert result.returncode == 0, result.stderr
    assert os.readlink(foreign) == "/usr/bin/true"
    assert "left alone" in result.stdout


def test_no_link_leaves_home_untouched(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)

    result = _run(checkout, stubs, home, "--no-link")

    assert result.returncode == 0, result.stderr
    assert not (home / ".local").exists()
    assert "uv run openai4s <command>" in result.stdout


def test_help_names_the_link(tmp_path):
    checkout, stubs, home = _checkout(tmp_path)
    result = _run(checkout, stubs, home, "--help")
    assert result.returncode == 0
    assert "--no-link" in result.stdout and "~/.local/bin" in result.stdout
