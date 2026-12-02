"""Edit ``<data_dir>/cluster.toml`` from Settings -> Compute (G-83).

Cluster profiles could only be written by hand and read with ``openai4s
cluster profiles``. The Settings form reads and writes the same file, so the
CLI keeps working and keeps being the reference:

* ``editable_view`` is the administrator's view of the file, partition and
  QoS included -- they are what the form edits. It is served only to an
  operator; the member-facing ``/orchestration/profiles`` view still never
  names a queue (D5).
* ``save`` renders the document to TOML and validates it with
  ``parse_cluster_config``, the same reader the daemon and the CLI use, before
  anything is written. A value that reader would refuse -- or that the 3.10
  fallback reader would read differently, such as a quote, a backslash or a
  newline in a string -- is refused here first. The write is atomic (a
  temporary file, then ``os.replace``) with mode 0600, and the previous file
  is kept as ``cluster.toml.bak``.
* There is no field for a credential, and an unknown key is refused, so a
  secret cannot be written into this file through the form.

Saving rewrites the file in a standard layout: hand-written comments are not
kept (the backup still has them). The daemon reads the file when it starts,
so a change applies to the running daemon after a restart; the CLI reads it
on every command.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .profiles import (
    CLUSTER_CONFIG_FILENAME,
    ClusterConfig,
    ClusterConfigError,
    parse_cluster_config,
)

PROFILE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
MAX_PROFILES = 32
_STRING_LIMITS = {
    "name": 80,
    "job_name_prefix": 40,
    "partition": 80,
    "qos": 80,
    "description": 300,
}
_INT_FIELDS = ("cpus", "memory_mb", "gpus", "walltime_s", "nodes")
_INT_MAX = {
    "cpus": 4096,
    "memory_mb": 64 * 1024 * 1024,
    "gpus": 64,
    "walltime_s": 366 * 86400,
    "nodes": 4096,
}
_FORBIDDEN = re.compile(r"[\"'\\\x00-\x1f\x7f]")


def editable_view(config: ClusterConfig) -> dict[str, Any]:
    """The whole file as the form edits it (an operator's view)."""

    return {
        "name": config.name,
        "job_name_prefix": config.job_name_prefix,
        "profiles": [
            {
                "name": profile.name,
                "partition": profile.partition or "",
                "qos": profile.qos or "",
                "description": profile.description,
                "cpus": profile.resources.cpus,
                "memory_mb": profile.resources.memory_mb,
                "gpus": profile.resources.gpus,
                "walltime_s": profile.resources.walltime_s,
                "nodes": profile.resources.nodes,
            }
            for profile in config.profiles.values()
        ],
    }


def _string(value: Any, field: str, where: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ClusterConfigError(f"{where}.{field} must be text")
    value = value.strip()
    if required and not value:
        raise ClusterConfigError(f"{where}.{field} is required")
    if len(value) > _STRING_LIMITS[field]:
        raise ClusterConfigError(
            f"{where}.{field} is longer than {_STRING_LIMITS[field]} characters"
        )
    if _FORBIDDEN.search(value):
        raise ClusterConfigError(
            f"{where}.{field} may not contain quotes, backslashes or control characters"
        )
    return value


def _integer(value: Any, field: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ClusterConfigError(f"{where}.{field} must be a whole number")
    if value < 0 or value > _INT_MAX[field]:
        raise ClusterConfigError(
            f"{where}.{field} must be between 0 and {_INT_MAX[field]}"
        )
    return value


def render_toml(document: Any) -> str:
    """The form's document as cluster.toml text; raises on a bad value."""

    if not isinstance(document, dict):
        raise ClusterConfigError("the cluster configuration must be an object")
    unknown = sorted(set(document) - {"name", "job_name_prefix", "profiles"})
    if unknown:
        raise ClusterConfigError(f"unknown field(s): {', '.join(unknown)}")
    name = _string(document.get("name"), "name", "cluster")
    prefix = _string(
        document.get("job_name_prefix") or "openai4s",
        "job_name_prefix",
        "cluster",
        required=True,
    )
    profiles = document.get("profiles") or []
    if not isinstance(profiles, list):
        raise ClusterConfigError("profiles must be a list")
    if len(profiles) > MAX_PROFILES:
        raise ClusterConfigError(f"at most {MAX_PROFILES} profiles")
    lines = [
        "# OpenAI4S cluster profiles, saved from Settings -> Compute.",
        "# The previous file, comments included, is kept as cluster.toml.bak.",
        "",
        "[cluster]",
        f'name = "{name}"',
        f'job_name_prefix = "{prefix}"',
    ]
    seen: set[str] = set()
    for index, raw in enumerate(profiles):
        where = f"profiles[{index}]"
        if not isinstance(raw, dict):
            raise ClusterConfigError(f"{where} must be an object")
        unknown = sorted(
            set(raw) - {"name", "partition", "qos", "description", *_INT_FIELDS}
        )
        if unknown:
            raise ClusterConfigError(f"{where}: unknown field(s): {', '.join(unknown)}")
        profile_name = raw.get("name")
        if not isinstance(profile_name, str) or not PROFILE_NAME.match(profile_name):
            raise ClusterConfigError(
                f"{where}.name must be 1-40 lowercase letters, digits, '-' or '_'"
            )
        if profile_name in seen:
            raise ClusterConfigError(f"profile {profile_name!r} appears twice")
        seen.add(profile_name)
        where = f"profiles.{profile_name}"
        lines += ["", f"[profiles.{profile_name}]"]
        for field in ("partition", "qos"):
            value = _string(raw.get(field), field, where)
            if value:
                lines.append(f'{field} = "{value}"')
        for field in _INT_FIELDS:
            if raw.get(field) is not None:
                lines.append(f"{field} = {_integer(raw.get(field), field, where)}")
        description = _string(raw.get("description"), "description", where)
        if description:
            lines.append(f'description = "{description}"')
    return "\n".join(lines) + "\n"


def save(data_dir: str | os.PathLike[str], document: Any) -> ClusterConfig:
    """Validate, back up the old file, and atomically write the new one."""

    text = render_toml(document)
    root = Path(data_dir).expanduser()
    target = root / CLUSTER_CONFIG_FILENAME
    # The same reader the daemon and the CLI use decides what is valid.
    config = parse_cluster_config(text, source=str(target))
    root.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ClusterConfigError(f"{target} is a symbolic link; refusing to replace it")
    if target.exists():
        backup = root / (CLUSTER_CONFIG_FILENAME + ".bak")
        try:
            backup.write_bytes(target.read_bytes())
            os.chmod(backup, 0o600)
        except OSError as exc:
            raise ClusterConfigError(
                f"cannot keep a backup of {target}: {exc}"
            ) from exc
    fd, tmp = tempfile.mkstemp(prefix=".cluster-", suffix=".toml", dir=str(root))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return config


__all__ = ["editable_view", "render_toml", "save"]
