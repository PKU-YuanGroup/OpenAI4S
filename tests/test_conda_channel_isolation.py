"""G-17: a user's `.condarc` naming `defaults` cannot leak into our solves.

`openai4s env apply` ran `conda env create --prefix P -f spec.yml`. conda
merged the user's `.condarc` channels into that solve, and conda 25.5+ refused
the Anaconda `defaults` channel at its terms-of-service pre-command check, so
the apply failed within two seconds on an otherwise working conda. The fix is
`--override-channels` plus the spec's own channels as `-c`, spelled the way
each tool accepts it (`conda env create` has no such flag).

The fake package managers below behave like the real ones at the argv level:
without `--override-channels` they read `$CONDARC` and refuse when it names
`defaults`; conda's `env create` rejects the flag outright.
"""

from __future__ import annotations

import importlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from openai4s.kernel import conda_argv

ROOT = Path(__file__).resolve().parents[1]

_CONDA_HELP_NEW = (
    "usage: conda create [-c CHANNEL] [-O] [-f FILE] [--format FORMAT]\n"
    "  -O, --override-channels  Do not search default or .condarc channels.\n"
    "  --format FORMAT  {cep-24,environment-yaml,explicit}\n"
)
_CONDA_HELP_OLD = (
    "usage: conda create [-c CHANNEL] [--override-channels] [--file FILE]\n"
    "  --file FILE  Read package versions from the given file.\n"
)

_FAKE = r"""#!{python}
import json, os, sys
from pathlib import Path

argv = sys.argv[1:]
log = Path(os.environ["FAKE_CONDA_LOG"])
log.write_text(log.read_text() + json.dumps(argv) + "\n" if log.exists() else json.dumps(argv) + "\n")
if argv[:2] == ["create", "--help"]:
    print({help!r})
    sys.exit(0)
if {is_conda} and argv[:2] in (["env", "create"], ["env", "update"]) and (
    "--override-channels" in argv or "-c" in argv
):
    print("conda: error: unrecognized arguments: --override-channels", file=sys.stderr)
    sys.exit(2)
if "--override-channels" not in argv:
    condarc = os.environ.get("CONDARC", "")
    if condarc and "defaults" in Path(condarc).read_text():
        print("CondaToSNonInteractiveError: Terms of Service have not been "
              "accepted for the following channels: defaults", file=sys.stderr)
        sys.exit(1)
if "--prefix" in argv:
    prefix = Path(argv[argv.index("--prefix") + 1])
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    (prefix / "bin" / "python").write_text("#!/bin/sh\n")
sys.exit(0)
"""


def _fake_tool(tmp_path: Path, name: str, help_text: str = "") -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    path = bindir / name
    path.write_text(
        _FAKE.format(
            python=sys.executable,
            help=help_text,
            is_conda=name == "conda",
        ),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _user_condarc(tmp_path: Path, monkeypatch) -> Path:
    condarc = tmp_path / "condarc"
    condarc.write_text("channels:\n  - defaults\n", encoding="utf-8")
    monkeypatch.setenv("CONDARC", str(condarc))
    return condarc


def _cli():
    return importlib.import_module("openai4s.cli.main")


# --------------------------------------------------------------------------
# the spec's channels
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["python", "r", "phylo", "struct"])
def test_every_shipped_spec_names_its_channels(name):
    channels = conda_argv.spec_channels(ROOT / "envs" / f"{name}.yml")
    assert channels and "conda-forge" in channels
    assert "defaults" not in channels and "nodefaults" not in channels


def test_spec_channels_reads_block_and_flow_lists_and_drops_nodefaults(tmp_path):
    block = tmp_path / "block.yml"
    block.write_text(
        "name: x\nchannels:\n  - conda-forge  # main\n  - 'bioconda'\n"
        "  - nodefaults\ndependencies:\n  - python=3.11\n  - pip:\n    - foo\n",
        encoding="utf-8",
    )
    flow = tmp_path / "flow.yml"
    flow.write_text("channels: [conda-forge, nodefaults]\n", encoding="utf-8")
    none = tmp_path / "none.yml"
    none.write_text("name: x\ndependencies:\n  - python\n", encoding="utf-8")

    assert conda_argv.spec_channels(block) == ["conda-forge", "bioconda"]
    assert conda_argv.spec_channels(flow) == ["conda-forge"]
    assert conda_argv.spec_channels(none) == ["conda-forge"]
    assert conda_argv.spec_channels(tmp_path / "missing.yml") == ["conda-forge"]


# --------------------------------------------------------------------------
# argv per tool
# --------------------------------------------------------------------------


def _channels_in(argv):
    return [argv[i + 1] for i, part in enumerate(argv) if part == "-c"]


@pytest.mark.parametrize("tool", ["micromamba", "mamba", "/opt/x/bin/micromamba"])
def test_libmamba_tools_keep_env_create_and_override_channels(tool):
    spec = ROOT / "envs" / "python.yml"
    argv = conda_argv.create_argv(tool, spec, prefix="/p", assume_yes=True)
    assert argv[:3] == [tool, "env", "create"]
    assert "--override-channels" in argv
    assert _channels_in(argv) == ["conda-forge", "bioconda"]
    assert "defaults" not in argv

    update = conda_argv.update_argv(tool, "/p", spec)
    assert update[:5] == [tool, "env", "update", "-p", "/p"]
    assert "--override-channels" in update
    assert _channels_in(update) == ["conda-forge", "bioconda"]


def test_a_conda_that_reads_env_files_uses_create_with_override_channels():
    spec = ROOT / "envs" / "python.yml"
    flavor = conda_argv.tool_flavor("conda", help_text=_CONDA_HELP_NEW)
    assert flavor == conda_argv.CONDA_FILE

    argv = conda_argv.create_argv("conda", spec, prefix="/p", flavor=flavor)
    # `conda env create` has no --override-channels; `conda create` has.
    assert argv[:2] == ["conda", "create"]
    assert argv[argv.index("--file") + 1] == str(spec)
    assert argv[argv.index("--format") + 1] == "environment-yaml"
    assert "--override-channels" in argv
    assert _channels_in(argv) == ["conda-forge", "bioconda"]

    named = conda_argv.create_argv("conda", spec, name="python", flavor=flavor)
    assert named[named.index("-n") + 1] == "python"

    update = conda_argv.update_argv("conda", "/p", spec, flavor=flavor)
    assert update[:2] == ["conda", "install"]
    assert update[update.index("--prefix") + 1] == "/p"
    assert "--override-channels" in update


def test_an_older_conda_gets_no_flag_it_would_reject():
    flavor = conda_argv.tool_flavor("conda", help_text=_CONDA_HELP_OLD)
    assert flavor == conda_argv.CONDA_ENV
    argv = conda_argv.create_argv(
        "conda", ROOT / "envs" / "python.yml", prefix="/p", flavor=flavor
    )
    assert argv[:3] == ["conda", "env", "create"]
    assert "--override-channels" not in argv and "-c" not in argv


# --------------------------------------------------------------------------
# end to end through the CLI, against a .condarc that names `defaults`
# --------------------------------------------------------------------------


def _ran(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines() if line]


@pytest.mark.parametrize(
    "tool, help_text",
    [("conda", _CONDA_HELP_NEW), ("micromamba", ""), ("mamba", "")],
    ids=["conda", "micromamba", "mamba"],
)
def test_env_apply_survives_a_condarc_that_names_defaults(
    tmp_path, monkeypatch, capsys, tool, help_text
):
    cli = _cli()
    fake = _fake_tool(tmp_path, tool, help_text)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CONDA_LOG", str(log))
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(tmp_path / "data"))
    _user_condarc(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_find_conda_tool", lambda: str(fake))
    monkeypatch.setattr(
        cli, "_env_verify", lambda prefix, *, name=None: (str(prefix), [])
    )

    code = cli.main(["env", "apply", "python"])
    out = capsys.readouterr()

    assert code == 0, out.err
    assert "now generation" in out.out
    build = [argv for argv in _ran(log) if argv[:2] != ["create", "--help"]]
    assert len(build) == 1
    assert "--override-channels" in build[0]
    assert _channels_in(build[0]) == ["conda-forge", "bioconda"]
    assert "defaults" not in build[0]


def test_setup_in_place_survives_a_condarc_that_names_defaults(
    tmp_path, monkeypatch, capsys
):
    cli = _cli()
    fake = _fake_tool(tmp_path, "conda", _CONDA_HELP_NEW)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CONDA_LOG", str(log))
    _user_condarc(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_find_conda_tool", lambda: str(fake))
    monkeypatch.setattr(cli, "_existing_envs", lambda: {})

    code = cli.main(["setup", "--in-place", "--only", "python"])
    out = capsys.readouterr()

    assert code == 0, out.err
    build = [argv for argv in _ran(log) if argv[:2] != ["create", "--help"]]
    assert len(build) == 1
    assert build[0][0] == "create"  # the log holds argv without the tool
    assert build[0][build[0].index("-n") + 1] == "python"
    assert "--override-channels" in build[0]
    assert "defaults" not in build[0]


def test_the_probe_is_skipped_for_tools_that_are_not_conda(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        conda_argv, "_conda_help", lambda tool: calls.append(tool) or ""
    )
    assert conda_argv.tool_flavor("micromamba") == conda_argv.LIBMAMBA
    assert conda_argv.tool_flavor(os.path.join("x", "mamba")) == conda_argv.LIBMAMBA
    assert calls == []
