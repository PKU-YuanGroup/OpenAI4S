"""The conda / mamba / micromamba command lines OpenAI4S runs for its own specs.

An environment built from ``envs/<name>.yml`` is solved from the channels that
spec names and from nothing else. A user's ``.condarc`` listing ``defaults``
(the Anaconda channels, which conda 25.5+ will not use until their terms of
service are accepted) used to be merged into that solve, so ``openai4s env
apply`` failed within two seconds with ``CondaToSNonInteractiveError`` on a
machine whose own conda was otherwise fine (G-17).

``--override-channels`` is the switch that keeps the user's channels out, and
it needs the spec's channels repeated as ``-c`` because it drops every channel
not given on the command line. Which subcommand can carry it depends on the
tool:

* micromamba and mamba 2 (the libmamba command line): ``env create`` and
  ``env update`` take every ``create`` option, ``--override-channels``
  included, so the command keeps its shape and gains the switch.
* conda: ``conda env create`` / ``conda env update`` accept neither ``-c`` nor
  ``--override-channels``, and conda's terms-of-service pre-command check
  reads the ``.condarc`` channels before the spec is even opened. A conda
  whose ``create --file`` reads environment files (it has ``--format``, and
  ``environment-yaml`` is one of the formats) gets ``conda create`` /
  ``conda install --file <spec> --format environment-yaml
  --override-channels -c ...`` instead, which installs the spec's ``pip:``
  section the same way ``env create`` did.
* an older conda without that: there is no command-line switch, and the
  spec's own ``nodefaults`` channel entry is what keeps ``defaults`` out.

The probe is one ``conda create --help``, cached per tool path.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from pathlib import Path

#: The channel a spec that names none is solved from: every spec in ``envs/``
#: is a conda-forge spec, and ``--override-channels`` refuses an empty list.
DEFAULT_CHANNELS = ("conda-forge",)

#: Not a channel: the environment-file marker that drops ``defaults``.
_NODEFAULTS = "nodefaults"

LIBMAMBA = "libmamba"
CONDA_FILE = "conda-file"
CONDA_ENV = "conda-env"

_TOP_LEVEL_KEY = re.compile(r"^[A-Za-z_][\w-]*\s*:")
_LIST_ITEM = re.compile(r"^\s+-\s*(?P<value>.+?)\s*$")


def _unquote(value: str) -> str:
    value = value.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1].strip()
    return value


def spec_channels(spec: str | os.PathLike[str]) -> list[str]:
    """The channels a spec's top-level ``channels:`` key lists, in order.

    ``nodefaults`` is dropped (it is a marker, not a channel). A spec that
    names no channel, or cannot be read, gives `DEFAULT_CHANNELS`. Our specs
    are plain block or flow lists; this is not a general YAML reader.
    """
    try:
        text = Path(spec).read_text(encoding="utf-8")
    except OSError:
        return list(DEFAULT_CHANNELS)
    channels: list[str] = []
    in_block = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if _TOP_LEVEL_KEY.match(line):
            key, _, rest = line.partition(":")
            in_block = key.strip() == "channels"
            if in_block:
                rest = rest.split("#", 1)[0].strip()
                if rest.startswith("[") and rest.endswith("]"):
                    channels.extend(
                        _unquote(item) for item in rest[1:-1].split(",") if item.strip()
                    )
                    in_block = False
            continue
        if in_block:
            item = _LIST_ITEM.match(line)
            if item:
                channels.append(_unquote(item.group("value")))
    named = [c for c in channels if c and c != _NODEFAULTS]
    return named or list(DEFAULT_CHANNELS)


def isolation_args(spec: str | os.PathLike[str]) -> list[str]:
    """``--override-channels -c <each spec channel>``."""
    args = ["--override-channels"]
    for channel in spec_channels(spec):
        args += ["-c", channel]
    return args


def _conda_help(tool: str) -> str:
    try:
        completed = subprocess.run(
            [tool, "create", "--help"],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (completed.stdout or "") + (completed.stderr or "")


def flavor_from_help(help_text: str) -> str:
    """`CONDA_FILE` when ``conda create --help`` shows it reads env files."""
    needles = ("--override-channels", "--format", "environment-yaml")
    return CONDA_FILE if all(n in help_text for n in needles) else CONDA_ENV


@functools.lru_cache(maxsize=8)
def _probed_flavor(tool: str) -> str:
    return flavor_from_help(_conda_help(tool))


def tool_flavor(tool: str, *, help_text: str | None = None) -> str:
    """`LIBMAMBA`, `CONDA_FILE` or `CONDA_ENV` for the executable ``tool``.

    Only a tool named ``conda`` is probed (``help_text`` stands in for the
    probe). micromamba, mamba and anything else are driven with the libmamba
    command line.
    """
    if Path(str(tool)).name.lower() not in ("conda", "conda.exe"):
        return LIBMAMBA
    if help_text is not None:
        return flavor_from_help(help_text)
    return _probed_flavor(tool)


def create_argv(
    tool: str,
    spec: str | os.PathLike[str],
    *,
    name: str | None = None,
    prefix: str | os.PathLike[str] | None = None,
    assume_yes: bool = False,
    flavor: str | None = None,
) -> list[str]:
    """Create an environment from ``spec``, solved from the spec's channels only.

    ``prefix`` builds at that path; otherwise ``name`` (or, for the libmamba
    tools, the spec's own ``name:``) places it in the tool's envs directory.
    """
    flavor = flavor or tool_flavor(tool)
    target: list[str] = []
    if prefix is not None:
        target = ["--prefix", str(prefix)]
    elif name and flavor != LIBMAMBA:
        target = ["-n", name]
    yes = ["--yes"] if assume_yes else []
    if flavor == CONDA_FILE:
        if not target and name is None:
            raise ValueError("conda create needs a name or a prefix")
        return [
            tool,
            "create",
            *yes,
            *target,
            "--file",
            str(spec),
            "--format",
            "environment-yaml",
            *isolation_args(spec),
        ]
    if flavor == CONDA_ENV:
        return [tool, "env", "create", *yes, *target, "-f", str(spec)]
    return [
        tool,
        "env",
        "create",
        *yes,
        *target,
        "-f",
        str(spec),
        *isolation_args(spec),
    ]


def update_argv(
    tool: str,
    prefix: str | os.PathLike[str],
    spec: str | os.PathLike[str],
    *,
    flavor: str | None = None,
) -> list[str]:
    """Update the environment at ``prefix`` from ``spec``, never pruning.

    ``-p``/``--prefix`` is not optional: see `openai4s.cli.main._update_cmd`.
    """
    flavor = flavor or tool_flavor(tool)
    if flavor == CONDA_FILE:
        return [
            tool,
            "install",
            "--yes",
            "--prefix",
            str(prefix),
            "--file",
            str(spec),
            "--format",
            "environment-yaml",
            *isolation_args(spec),
        ]
    if flavor == CONDA_ENV:
        return [tool, "env", "update", "-p", str(prefix), "-f", str(spec)]
    return [
        tool,
        "env",
        "update",
        "-p",
        str(prefix),
        "-f",
        str(spec),
        *isolation_args(spec),
    ]


__all__ = [
    "CONDA_ENV",
    "CONDA_FILE",
    "DEFAULT_CHANNELS",
    "LIBMAMBA",
    "create_argv",
    "flavor_from_help",
    "isolation_args",
    "spec_channels",
    "tool_flavor",
    "update_argv",
]
