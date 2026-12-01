"""G-6: `openai4s update --check | --apply | --to <version>`.

The settings page could check for a release, but applying one meant reading
a `git pull` / `uv sync` recipe and doing it by hand. Now `--apply` installs
the latest verified release on a git checkout (fast-forward to the tag, then
`uv sync --locked`) or a pip venv (the exact wheel, pinned to the digest both
witnesses agree on), verifies with the new `openai4s --version`, and puts the
previous version back when that fails. Other installs get their manual steps.

Every subprocess is a fake that keeps "which version is installed" as state,
so a rollback is checked by what the next `--version` answers. Offline.
"""

from __future__ import annotations

import importlib
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.update import install

RUNNING = "1.0.2"
LATEST = "1.1.0"
DIGEST = "a" * 64


class _World:
    """The install as the fake subprocesses see it."""

    def __init__(self, *, dirty="", ff=True, broken=False, tag=True):
        self.version = RUNNING
        self.dirty = dirty
        self.ff = ff
        self.broken = broken  # the new version cannot start
        self.tag = tag
        self.calls: list[list[str]] = []
        self.requirements: list[str] = []

    def __call__(self, argv, **_kwargs):
        argv = [str(part) for part in argv]
        self.calls.append(argv)

        def done(code=0, out=""):
            return subprocess.CompletedProcess(argv, code, out, "")

        if argv[:2] == ["git", "-C"]:
            verb = argv[3:]
            if verb[0] == "status":
                return done(out=self.dirty)
            if verb[0] == "fetch":
                return done()
            if verb[:2] == ["rev-parse", "--verify"]:
                return done(out="c0ffee\n") if self.tag else done(1)
            if verb == ["rev-parse", "HEAD"]:
                return done(out="prevsha\n")
            if verb[0] == "merge-base":
                return done(0 if self.ff else 1)
            if verb[0] == "merge":
                self.version = verb[-1].lstrip("v")
                return done()
            if verb[0] == "reset":
                assert verb == ["reset", "--keep", "prevsha"]
                self.version = RUNNING
                return done()
        if argv[1:3] == ["sync", "--locked"]:
            return done()
        if argv[-3:] == ["-m", "openai4s", "--version"]:
            if self.broken and self.version != RUNNING:
                return done(1)
            return done(out=f"openai4s {self.version}\n")
        if "install" in argv:
            if "-r" in argv:
                text = Path(argv[argv.index("-r") + 1]).read_text()
                self.requirements.append(text)
                self.version = text.split("==", 1)[1].split()[0]
            else:
                self.version = argv[-1].split("==", 1)[1]
            return done()
        raise AssertionError(f"unexpected command {argv}")


def _channel(kind, root=Path("/checkout")):
    return SimpleNamespace(
        id=kind,
        install_root=root,
        refusal="" if kind in ("source", "venv") else f"{kind} is updated by hand.",
        refusal_command=() if kind in ("source", "venv") else ("step one", "step two"),
    )


def _deps(world, *, kind="source", health=None, pip=True, uv=True, checked=None):
    calls = {}

    def check(cfg, **kwargs):
        calls.setdefault("check", []).append(kwargs)
        return checked or {
            "status": "update_available",
            "reason": "ok",
            "running": RUNNING,
            "latest": LATEST,
            "update_available": True,
            "witnesses": {"wheel": "w.whl", "pypi": {"w.whl": DIGEST}},
        }

    deps = install.Deps(
        run=world,
        check=check,
        detect=lambda _cfg: _channel(kind),
        health=lambda: health,
        has_pip=lambda _python: pip,
        which=lambda name: f"/bin/{name}" if uv else None,
        has_science=lambda: True,
        running=lambda: RUNNING,
        python="/venv/bin/python",
    )
    return deps, calls


def _apply(deps, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    code = install.run_apply(SimpleNamespace(), deps, out=out, err=err, **kwargs)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------
# --check
# --------------------------------------------------------------------------


def test_check_says_what_is_available_and_how_to_apply_it():
    deps, _ = _deps(_World())
    out = io.StringIO()
    assert install.run_check(SimpleNamespace(), deps, as_json=False, out=out) == 0
    text = out.getvalue()
    assert f"update available: {RUNNING} -> {LATEST}" in text
    assert "`openai4s update --apply`" in text


def test_check_json_and_manual_steps_for_other_channels():
    deps, _ = _deps(_World(), kind="container")
    out = io.StringIO()
    install.run_check(SimpleNamespace(), deps, as_json=True, out=out)
    payload = json.loads(out.getvalue())
    assert payload["channel"] == "container" and payload["apply_supported"] is False
    assert payload["manual_steps"] == ["step one", "step two"]
    assert payload["latest"] == LATEST and payload["update_available"] is True


# --------------------------------------------------------------------------
# a git checkout
# --------------------------------------------------------------------------


def test_a_checkout_fast_forwards_to_the_tag_and_syncs():
    world = _World()
    deps, calls = _deps(world)
    code, out, err = _apply(deps)
    assert code == install.OK, err
    assert [
        "git",
        "-C",
        "/checkout",
        "merge",
        "--ff-only",
        "--quiet",
        "v1.1.0",
    ] in world.calls
    assert ["/bin/uv", "sync", "--locked", "--extra", "science"] in world.calls
    assert world.calls[-1][-3:] == ["-m", "openai4s", "--version"]
    assert f"installed openai4s {LATEST} (was {RUNNING})" in out
    # the release to install comes from a strict (two-witness) check
    assert calls["check"][-1]["allow_single_witness"] is False


def test_a_dirty_checkout_is_refused_before_anything_moves():
    world = _World(dirty=" M openai4s/cli/main.py\n")
    code, _out, err = _apply(_deps(world)[0])
    assert code == install.REFUSED and "uncommitted changes" in err
    assert not any("fetch" in call or "merge" in call for call in world.calls)


def test_a_checkout_that_is_not_a_fast_forward_gets_the_manual_commands():
    world = _World(ff=False)
    code, _out, err = _apply(_deps(world)[0])
    assert code == install.REFUSED
    assert (
        "`git checkout v1.1.0`" in err and "`uv sync --locked --extra science`" in err
    )
    assert not any(call[3:4] == ["merge"] for call in world.calls)


def test_a_missing_tag_is_refused():
    world = _World(tag=False)
    code, _out, err = _apply(_deps(world)[0])
    assert code == install.REFUSED and "v1.1.0" in err


def test_a_checkout_that_fails_to_start_is_put_back():
    world = _World(broken=True)
    code, _out, err = _apply(_deps(world)[0])
    assert code == install.ROLLED_BACK
    assert ["git", "-C", "/checkout", "reset", "--keep", "prevsha"] in world.calls
    assert world.version == RUNNING and f"restored {RUNNING}" in err


# --------------------------------------------------------------------------
# a pip-installed wheel
# --------------------------------------------------------------------------


def test_a_venv_installs_the_exact_digest_pinned_wheel():
    world = _World()
    code, out, err = _apply(_deps(world, kind="venv")[0])
    assert code == install.OK, err
    (pip,) = [call for call in world.calls if "install" in call]
    assert pip[:4] == ["/venv/bin/python", "-m", "pip", "install"]
    assert "--require-hashes" in pip and "--no-deps" in pip
    assert world.requirements == [f"openai4s=={LATEST} --hash=sha256:{DIGEST}\n"]


def test_a_venv_without_pip_uses_uv_and_without_either_refuses():
    world = _World()
    assert _apply(_deps(world, kind="venv", pip=False)[0])[0] == install.OK
    (pip,) = [call for call in world.calls if "install" in call]
    assert pip[:5] == ["/bin/uv", "pip", "install", "--python", "/venv/bin/python"]
    code, _out, err = _apply(_deps(_World(), kind="venv", pip=False, uv=False)[0])
    assert code == install.REFUSED and "ensurepip" in err


def test_a_venv_that_fails_to_start_gets_the_previous_version_back():
    world = _World(broken=True)
    code, _out, err = _apply(_deps(world, kind="venv")[0])
    assert code == install.ROLLED_BACK
    assert world.calls[-2][-1] == f"openai4s=={RUNNING}"
    assert world.version == RUNNING


def test_an_unagreed_digest_installs_nothing():
    world = _World()
    checked = {
        "status": "update_available",
        "latest": LATEST,
        "witnesses": {"wheel": "w.whl", "pypi": {}},
    }
    code, _out, err = _apply(_deps(world, kind="venv", checked=checked)[0])
    assert code == install.FAILED and "nothing was installed" in err
    assert not any("install" in call for call in world.calls)


# --------------------------------------------------------------------------
# --to, sessions, channels
# --------------------------------------------------------------------------


def test_to_an_older_version_needs_force():
    world = _World()
    code, _out, err = _apply(_deps(world, kind="venv")[0], to="1.0.1")
    assert code == install.REFUSED and "--force" in err and world.calls == []
    code, _out, _err = _apply(_deps(world, kind="venv")[0], to="1.0.1", force=True)
    assert code == install.OK and world.version == "1.0.1"


@pytest.mark.parametrize("bad", ["1.0", "v1.0.3", "latest"])
def test_to_needs_a_release_version(bad):
    code, _out, err = _apply(_deps(_World(), kind="venv")[0], to=bad)
    assert code == install.REFUSED and "X.Y.Z" in err


@pytest.mark.parametrize(
    ("health", "refused"),
    [
        ({"active_sessions": 2}, True),
        ({"status": "ok"}, True),  # an older daemon cannot say
        ({}, True),  # alive, /health did not answer
        ({"active_sessions": 0}, False),
        (None, False),  # no daemon running
    ],
)
def test_apply_refuses_while_a_session_runs(health, refused):
    world = _World()
    code, out, err = _apply(_deps(world, health=health)[0])
    if refused:
        assert code == install.REFUSED and world.calls == []
        assert "--force" in err
        assert _apply(_deps(_World(), health=health)[0], force=True)[0] == install.OK
    else:
        assert code == install.OK
        restart = "restart it with `openai4s stop`" in out
        assert restart is (health is not None)


def test_other_channels_get_their_manual_steps_and_nothing_runs():
    world = _World()
    code, _out, err = _apply(_deps(world, kind="macos-app")[0])
    assert code == install.REFUSED and world.calls == []
    assert "macos-app is updated by hand." in err and "step one" in err


def test_the_cli_reports_offline(capsys):
    cli = importlib.import_module("openai4s.cli.main")
    assert cli.main(["update", "--check", "--json"]) == install.FAILED
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "unknown" and payload["reason"] == "offline_pin"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["update", "--apply", "--to", "1.0.0"])
    assert "update" in dict(cli._COMMAND_GROUPS)["maintenance"]
