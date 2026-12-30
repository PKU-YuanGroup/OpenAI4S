"""Deterministic, untrusted-safe scientific Session packages.

The package is deliberately a data interchange boundary, not a database dump.
It contains the canonical durable projections needed to inspect and recover a
session, but never settings, connector launch configuration, credentials,
pending approval payloads, daemon ownership, or a live Kernel namespace.

Import validates the entire archive before creating anything.  It then creates
new project/session identities, remaps cross-record references, restores only
safe regular files into the new private workspace, and leaves an ended Kernel
generation as an explicit view-only/recovery boundary.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
import zipfile
import zlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from openai4s import package_diagnosis
from openai4s.server import package_runtime
from openai4s.server.auto_mode_portability import (
    EFFECTIVE_AUTO_MODE_OFF,
    AutoModePortabilityError,
    portable_auto_mode_projection,
)
from openai4s.server.delivery import CompletionDeliveryService
from openai4s.server.urls import artifact_version_url
from openai4s.storage.annotations import settle_restored_annotation
from openai4s.storage.background_cell_branches import (
    background_cell_branches,
    moved_checkpoints,
)
from openai4s.storage.capabilities import is_copy_of_settings
from openai4s.storage.delivery import json_sha256 as delivery_json_sha256
from openai4s.storage.memories import MemoryLimitError
from openai4s.storage.permissions import NetworkRuleRefused
from openai4s.storage.plans import PLAN_STATUSES
from openai4s.storage.snapshots import WorkspaceCAS

PACKAGE_FORMAT = "openai4s.session"
PACKAGE_SCHEMA_VERSION = 1

MAX_ARCHIVE_BYTES = 128 << 20
MAX_UNCOMPRESSED_BYTES = 256 << 20
MAX_ENTRY_BYTES = 64 << 20
MAX_ENTRIES = 4096
MAX_COMPRESSION_RATIO = 200

_RECORD_LIMITS = {
    "messages": 50_000,
    "groups": 50_000,
    "execution_attempts": 100_000,
    "cells": 25_000,
    "branches": 512,
    "checkpoints": 25_000,
    "checkpoint_states": 25_000,
    "operations": 25_000,
    "recovery_journal": 100_000,
    "artifacts": 10_000,
    "artifact_versions": 50_000,
    "completion_deliveries": 50_000,
    "completion_delivery_artifacts": 100_000,
    "environment_snapshots": 50_000,
    "workspace_entries": 100_000,
    "generations": 25_000,
    "lineage_edges": 100_000,
    "plans": 5_000,
    "annotations": 25_000,
    "review_steps": 25_000,
    "memories": 25_000,
    "permission_rules": 25_000,
    "capability_states": 25_000,
    "activity_steps": 25_000,
}

#: What a package has only in the last checkpoint of each branch. No import reads it.
#: The recovery recipe has the code of every Cell before its checkpoint, so with one in
#: each of them a session of some 200 Cells made a package that no import accepts.
_ONLY_OF_THE_LAST_CHECKPOINT = ("generation_refs", "recovery_recipe")

_REQUIRED_JSON = (
    "session.json",
    "ledger.json",
    "notebook.json",
    "snapshots.json",
    "artifacts.json",
    "environment.json",
    "lineage.json",
    "plans.json",
    "review.json",
    "memory.json",
    "permissions.json",
    "capabilities.json",
)
_SECRET_NAMES = frozenset(
    {
        ".env",
        "credentials",
        "credentials.json",
        "service-account.json",
        "service_account.json",
    }
)
_SECRET_SUFFIXES = frozenset({".key", ".pem", ".p12", ".pfx"})
_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|"
    r"credential|private[_-]?key)$",
    re.IGNORECASE,
)
_ENV_SECRET = re.compile(
    r"(?im)\b([A-Za-z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|"
    r"PRIVATE_KEY)[A-Za-z0-9_]*)\s*=\s*(\"[^\"\n]*\"|'[^'\n]*'|[^\s#;]+)"
)
_JSON_SECRET = re.compile(
    r"(?i)([\"']?(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|"
    r"passwd|secret|credential|private[_-]?key)[\"']?\s*:\s*)"
    r"(\"[^\"\n]*\"|'[^'\n]*'|[^,}\]\s]+)"
)
_BEARER_SECRET = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_TOKEN_SECRET = re.compile(
    r"(?i)\b(?:sk|ark|ghp|gho|github_pat|hf|xox[baprs])[-_]" r"[A-Za-z0-9._-]{8,}\b"
)
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?" r"-----END [^-\r\n]*PRIVATE KEY-----",
    re.DOTALL,
)
_REDACTED = "[REDACTED]"
#: How a background task is named where it is not a recorded Cell: the id
#: `host.exec_background` returns, or the capture lifetime's unbound default.
_BACKGROUND_PRODUCER = re.compile(r"exec-[0-9a-f]{12}|background")
#: Attempt states reached before the Cell's row is written (server/cell_run.py);
#: the empty one is an attempt still in flight when the package was made.
_ATTEMPT_STATES_WITHOUT_A_CELL = frozenset(
    {
        "",
        "abandoned",
        "prepare_failed",
        "projection_failed",
        "capture_failed",
        "record_failed",
    }
)
#: Folders only a daemon data directory has (EXP-1). Whatever precedes one in
#: a recorded absolute path was *a* data directory: this one, or the one the
#: data was moved from -- on a migrated machine, the previous user's home.
#: Generic names (`artifacts`, `logs`) are left out: a project has those too.
_DATA_DIR_SEGMENTS = (
    "agent-workspaces",
    "artifact-versions",
    "workspace-cas",
    "tool-results",
    "session-imports",
)
#: Such a path starts a token, or follows a ``:`` (a PATH-style list, a URL
#: scheme), ``file://``'s empty authority or a one-letter option (``-v/...``).
#: It does not start after ``.``, ``~``, a word or a label (a relative path,
#: ``<data_dir>/...``), nor at ``//`` (a URL authority names another host).
#: The segment ends where the path does: a separator, the end, or a character
#: no path here holds, so a JSON quote in the note's count ends it too.
_DATA_DIR_PATH = re.compile(
    r"(?:(?<![\w.~<>/\\-])|(?<=://)|(?<=(?<![\w.~-])-[A-Za-z]))"
    r"(?:[A-Za-z]:)?(?:/(?!/)|\\)[^\s\"'(),;:]*?(?=[/\\](?:"
    + "|".join(re.escape(segment) for segment in _DATA_DIR_SEGMENTS)
    + r")(?:[/\\\s\"'(),;:]|$))"
)
IMPORT_QUARANTINE_SETTING_PREFIX = "session:import-quarantine:"
_DELIVERY_IMPORT_PENDING_CONTENT = (
    "Completion delivery is pending package verification."
)
_DELIVERY_URL_TOKEN = re.compile(r"/api/v1/artifacts/versions/[^\s/?#<>\[\]{}()\"']+")
_MAX_COMPLETION_DELIVERY_VERIFY_BYTES = 512 << 20
_IMPORTED_REVIEW_STATUSES = frozenset(
    {"candidate", "verified", "completed_with_issues", "review_unavailable"}
)
_IMPORTED_REVIEW_PROOF_FIELDS = frozenset(
    {
        "candidate_content_sha256",
        "reviewed_content_sha256",
        "candidate_verdict_metadata_sha256",
        "review_run_id",
    }
)


def _imported_plan_status(raw: Any) -> str:
    """The status an imported plan may claim.

    Two things were wrong with passing it through. It was unvalidated, and the
    repository did not check on create either, so any string in an uploaded
    package landed in the column -- and a plan whose status is not a real
    status shadows every new draft for that session, because `get_by_frame`
    prefers the newest non-discarded row.

    The second is a domain point rather than a validation one. `executing` is a
    claim that a turn is running, and no turn from the exporting daemon is
    running here. Importing it verbatim recreates exactly the stuck row that
    the `paused` state and the startup sweep exist to eliminate -- and it stays
    stuck until the next restart, because that sweep only runs at boot. So it
    arrives `paused`: the steps that finished are still finished, and the user
    can resume it.
    """
    value = str(raw or "draft").strip()
    if value == "executing":
        return "paused"
    return value if value in PLAN_STATUSES else "draft"


#: Imported activity cards: a kind is an identifier or it becomes `imported`,
#: text is bounded, and an oversized payload is replaced by a marker.
_STEP_KIND = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_MAX_IMPORTED_STEP_TEXT = 4000
_MAX_IMPORTED_STEP_PAYLOAD = 256 << 10


def _bounded_step_text(value: Any) -> str | None:
    if value is None:
        return None
    return _safe_text(value)[:_MAX_IMPORTED_STEP_TEXT]


def _imported_step_status(raw: Any) -> str:
    """A card's status as this installation can honestly show it.

    `running` cannot be true of a card no process here is running, so it
    arrives `stopped` -- the same answer the review-card import always gave
    for anything it did not recognise.
    """

    value = str(raw or "done").casefold()
    if value in {"done", "completed", "pass", "passed"}:
        return "done"
    if value in {"error", "failed", "failure"}:
        return "error"
    if value == "warning":
        return "warning"
    return "stopped"


def _imported_memory_change(output: dict[str, Any] | None) -> dict[str, Any] | None:
    """A ``memory`` card's output with no undo for the change it records.

    The memory id the change names is the exporting installation's. Imported
    back into that installation, the conversation's Undo would change the
    memory from a view-only copy; anywhere else the id names nothing. The
    card still says what changed.
    """

    change = output.get("memory") if output else None
    if not isinstance(change, Mapping) or change.get("undo") is None:
        return output
    return {**output, "memory": {**change, "undo": None}}


def package_annotation(row: Mapping[str, Any]) -> dict[str, Any]:
    """One annotation, as an exported *record* of what happened.

    Two different things were being conflated. The reservation **id** is audit
    state -- it says which admission this pin belonged to, and dropping it
    makes the exported history unable to answer that. The reservation **hold**
    is live process state, and a recipient's machine has no such request: a pin
    exported as `reserved` would be permanently invisible in their composer,
    with nothing left to release it.

    So the id travels and the hold does not. `sent` is untouched: that is a
    fact about a turn that really happened.
    """
    projected = dict(row)
    if projected.get("status") == "reserved":
        projected["status"] = "open"
    return projected


def restore_annotation(row: Mapping[str, Any]) -> dict[str, Any]:
    """One annotation, coming back in. Normalises any stale live holder.

    Applied on import and on checkpoint restore, which is where a row can
    arrive still naming a holder -- from an older export, or from a checkpoint
    taken mid-flight. The request that held it did not survive the gap, so the
    only safe state is the one a user can act on.
    """
    return settle_restored_annotation(row)


class SessionPackageError(ValueError):
    """A Session package is malformed, unsafe, unsupported, or incomplete."""


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


#: The key under which a kernel generation records the directory its code ran
#: in (``sandbox.workspace`` repeats it). A bare ``workspace`` key is not read:
#: other records use it for a file path.
_WORKING_DIRECTORY_KEYS = frozenset({"working_directory"})


def _recorded_working_directories(files: Mapping[str, bytes]) -> set[str]:
    """Absolute working directories the session's kernel generations name.

    A top-level directory such as ``/tmp`` is left out: like the shared temp
    root, it identifies nobody, and rewriting it would edit every path below.
    """

    found: set[str] = set()

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, Mapping):
            for name, item in value.items():
                walk(item, str(name))
        elif isinstance(value, list):
            for item in value:
                walk(item, key)
        elif (
            isinstance(value, str)
            and key in _WORKING_DIRECTORY_KEYS
            and os.path.isabs(value)
            and len(Path(value).parts) > 2
        ):
            found.add(value.rstrip("/\\") or value)
            try:
                found.add(str(Path(value).resolve()))
            except (OSError, RuntimeError):
                pass

    for name in ("environment.json", "snapshots.json"):
        payload = files.get(name)
        if payload is None:
            continue
        try:
            walk(json.loads(payload))
        except ValueError:
            continue
    return found


def _remap_delivery_urls(content: str, replacements: Mapping[str, str]) -> str:
    """Replace source delivery URLs once, even when keys/values overlap."""

    if not replacements:
        return content
    # Match a complete canonical version segment first, then look it up. This
    # prevents `/versions/a` from rewriting the prefix of `/versions/ab` and
    # keeps work independent of the number/length of untrusted source ids.
    return _DELIVERY_URL_TOKEN.sub(
        lambda match: replacements.get(match.group(0), match.group(0)),
        content,
    )


def _rows(value: Any, key: str) -> list[Any]:
    """A projection's rows, whether it arrives bare or wrapped.

    The exporter wraps most projections (``{"artifacts": [...]}``); a caller
    holding just the list is equally valid. Accepting both is what keeps a
    reader of this function from having to know which is which.
    """
    if isinstance(value, list):
        return value
    if isinstance(value, Mapping):
        inner = value.get(key)
        if isinstance(inner, list):
            return inner
    return []


def _environment_lines(snapshots: list[Any]) -> list[str]:
    """One bullet per distinct environment that produced an artifact.

    Distinct, not "the first": a session that ran a Python cell and an R cell
    has two, and collapsing them onto one line is how an R artifact came to be
    described by a Python freeze in the first place.
    """
    # Key on the environment's *identity*, not just its runtime shape. Two
    # distinct conda environments — or kernel generations — with the same
    # runtime, Python version and platform used to collapse into one bullet,
    # and two R environments collapse even more readily because their Python
    # version is empty. The file then claimed one environment and kept only the
    # larger package count, despite promising one bullet per distinct
    # environment.
    seen: dict[tuple, dict[str, Any]] = {}
    for row in snapshots:
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind") or "unknown")
        version = str(row.get("python_version") or "")
        platform_name = str(row.get("platform") or "unknown")
        environment_name = str(row.get("environment_name") or "")
        generation_id = str(row.get("generation_id") or "")
        key = (kind, version, platform_name, environment_name, generation_id)
        count = row.get("package_count")
        if not isinstance(count, int):
            packages = row.get("packages")
            count = len(packages) if isinstance(packages, list) else 0
        entry = seen.get(key)
        if entry is None:
            seen[key] = {
                "kind": kind,
                "version": version,
                "platform": platform_name,
                "environment_name": environment_name,
                "count": count,
            }
        else:
            entry["count"] = max(entry["count"], count)
    lines = []
    for _key, entry in sorted(seen.items()):
        label = f"{entry['kind']} {entry['version']}".strip()
        if entry["environment_name"]:
            label += f" ({entry['environment_name']})"
        lines.append(
            f"- runtime: {label} on {entry['platform']} — "
            f"{entry['count']} package(s)"
        )
    return lines


def _reproduce_notes(
    *,
    root_frame_id: str,
    project_name: str,
    environment: Any,
    artifacts: Any,
    lineage_edges: Any,
    cell_count: int | None = None,
    produced_outside_a_cell: int = 0,
) -> bytes:
    """The page a recipient reads first.

    A package with per-file hashes is checkable, but only by someone who
    already knows the command. The proposal asks for reproduction notes
    alongside the manifest, and this is the difference between an archive
    somebody can verify and one they actually do.

    Deterministic by construction: everything below is derived from the
    package's own contents, so exporting the same session twice produces the
    same bytes and the file's own hash stays meaningful.

    The projections are read in the shape the exporter actually builds them.
    They were read as a bare artifact list and a single environment dict, but
    the exporter passes ``{"artifacts": [...]}`` and ``{"generations": [...],
    "artifact_environment_snapshots": [...]}`` — so every field below resolved
    to its fallback and a package with complete provenance still printed
    "runtime python unknown", "packages recorded: 0" and "0 artifact(s)". The
    one page a recipient reads first was describing an empty archive.
    """
    artifact_rows = _rows(artifacts, "artifacts")
    edges = _rows(lineage_edges, "edges")
    env = environment if isinstance(environment, dict) else {}
    snapshots = _rows(env.get("artifact_environment_snapshots"), "snapshots")
    generations = _rows(env.get("generations"), "generations")

    lines = [
        f"# Reproducing {project_name or 'this session'}",
        "",
        "This archive is a self-contained record of one research session: the",
        "conversation, every executed cell, the artifacts produced, and the",
        "lineage connecting them.",
        "",
        "## Check it before you trust it",
        "",
        "```",
        "openai4s verify-package <this-file>.openai4s-session.zip",
        "```",
        "",
        "That command reads only the archive. It needs no daemon, no network,",
        "and no configuration, so a recipient can run it before deciding",
        "whether to trust the sender's installation at all.",
        "",
        "It confirms four things: every file listed in `manifest.json` matches",
        "its recorded SHA-256, the manifest matches its own digest, the",
        "archive contains no file the manifest does not list, and the records",
        "pass the same checks the importer runs before it writes anything.",
        "",
        "**It does not establish who produced the package.** Anyone able to",
        "rewrite a payload can recompute the hashes that describe it; only a",
        "signature would answer authorship, and this format carries none.",
        "",
        "## What produced it",
        "",
    ]
    if snapshots:
        for line in _environment_lines(snapshots):
            lines.append(line)
    else:
        lines.append("- runtime: not recorded for any artifact in this package")
    if generations:
        lines.append(f"- kernel generation(s) recorded: {len(generations)}")
    lines += [
        f"- source session: `{root_frame_id}`",
        "",
        "`environment.json` carries the full package freeze per artifact",
        "environment, plus every kernel generation this session ran.",
        "Recreating that environment is what makes a rerun comparable;",
        "without it, a difference in results has no attributable cause.",
        "",
        "## What is inside",
        "",
        f"- `{len(artifact_rows)}` artifact(s), with content hashes, in",
        "  `artifacts.json`",
        f"- `{len(edges)}` lineage edge(s) in `lineage.json`, each linking an",
        "  input version to the output derived from it",
        (
            "- `notebook.json` — every cell that ran, in order"
            if cell_count is None
            else f"- `notebook.json` — the `{cell_count}` recorded cell(s), in order"
        ),
    ]
    if produced_outside_a_cell:
        lines += [
            f"- `{produced_outside_a_cell}` artifact version(s) have no producing",
            "  cell in `notebook.json`: the code that made them (for example a",
            "  background task from an older release) was not recorded as a cell",
        ]
    lines += [
        "- `ledger.json` — the action ledger, including attempts that failed",
        "- `DIAGNOSTICS.md` and `runtime/` — how the runtime behaved: stops,",
        "  failures, delegated children, activity, host calls (when present;",
        "  `openai4s inspect-package` prints the same diagnosis)",
        "- `manifest.json` — the hash of every file above",
        "",
        "## Rerunning it",
        "",
        "1. Verify the archive with the command above.",
        "2. Recreate the environment from `environment.json`"
        + (" (command below)." if _reinstall_command(snapshots) else "."),
        "3. Import the package into an OpenAI4S installation (dashboard →",
        "   Import session package), or read `notebook.json` directly — the",
        "   cells are plain source in order.",
        "",
        'An imported session opens read-only ("Ended · view only") until you',
        "choose **Restart fresh**, so opening someone else's package cannot",
        "execute anything on your machine.",
        "",
    ]
    command = _reinstall_command(snapshots)
    if command:
        lines += [
            "## Reinstalling the Python packages",
            "",
            "The pinned versions recorded for the Python environment that",
            "produced the artifacts (run it in a fresh virtual environment):",
            "",
            "```",
            command,
            "```",
            "",
        ]
    lines += [
        "## 中文说明",
        "",
        "这是一次研究会话的完整记录：对话、每个执行过的单元、产出的文件及其来源。",
        "先用上面的 `openai4s verify-package` 校验，再在 OpenAI4S 首页「导入会话包」。",
        "导入后的会话默认只读，选择「全新重启」后才会运行任何代码。",
        "",
    ]
    return ("\n".join(lines)).encode("utf-8")


#: Bound the reinstall line; a freeze can list hundreds of distributions.
_REINSTALL_MAX_PACKAGES = 400


def _reinstall_command(snapshots: list[Any]) -> str:
    """A ``pip install`` line pinning the first recorded Python freeze."""
    for row in snapshots:
        if not isinstance(row, Mapping) or str(row.get("kind") or "") != "python":
            continue
        packages = row.get("packages")
        if not isinstance(packages, list):
            continue
        pins = sorted(
            {
                f"{item['name']}=={item['version']}"
                for item in packages
                if isinstance(item, Mapping)
                and isinstance(item.get("name"), str)
                and isinstance(item.get("version"), str)
                and re.fullmatch(r"[A-Za-z0-9._-]+", item["name"])
                and re.fullmatch(r"[A-Za-z0-9.+!_-]+", item["version"])
                and item["name"].lower()
                not in {"openai4s", "pip", "setuptools", "wheel"}
            },
            key=str.lower,
        )[:_REINSTALL_MAX_PACKAGES]
        if pins:
            return "python -m pip install " + " ".join(pins)
    return ""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_regular(path: Path, limit: int) -> bytes | None:
    """At most ``limit + 1`` bytes of ``path`` if it is a regular file.

    R1-ART-11: a version without a snapshot is read at its workspace path,
    where a Cell can leave a FIFO (``read_bytes`` waited forever for a
    writer) or a link to a device that never ends.
    """

    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            return handle.read(limit + 1)
    except OSError:
        return None


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _mkdir_durable(path: Path, *, exist_ok: bool) -> None:
    """Create a private package directory and persist its parent links."""

    path.mkdir(parents=True, exist_ok=exist_ok)
    current = path
    # The import root and its ``artifacts`` child can both be new. Persist the
    # directory itself and the two parent entries that make it reachable.
    for _ in range(3):
        _fsync_directory(current)
        if current.parent == current:
            break
        current = current.parent


def _write_durable_snapshot(
    destination: Path,
    payload: bytes,
    *,
    expected_sha256: str,
) -> None:
    """Publish imported immutable bytes before any SQLite row can name them."""

    _mkdir_durable(destination.parent, exist_ok=True)
    pending = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
    descriptor: int | None = None
    promoted = False
    try:
        descriptor = os.open(
            pending,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        digest = hashlib.sha256()
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:  # pragma: no cover - OS write contract
                raise OSError("session snapshot write made no progress")
            digest.update(view[:written])
            view = view[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        if digest.hexdigest() != expected_sha256:
            raise SessionPackageError("artifact snapshot checksum mismatch")
        if destination.exists():
            raise FileExistsError(f"import snapshot already exists: {destination}")
        os.replace(pending, destination)
        promoted = True
        _fsync_directory(destination.parent)
        if (
            destination.stat().st_size != len(payload)
            or _sha256(destination.read_bytes()) != expected_sha256
        ):
            raise OSError("imported artifact snapshot verification failed")
    except BaseException:
        try:
            pending.unlink(missing_ok=True)
            if promoted:
                destination.unlink(missing_ok=True)
                _fsync_directory(destination.parent)
        except OSError:
            pass
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _safe_text(value: Any) -> str:
    text = str(value or "")
    text = _PRIVATE_KEY_BLOCK.sub(_REDACTED, text)
    text = _BEARER_SECRET.sub(f"Bearer {_REDACTED}", text)
    text = _TOKEN_SECRET.sub(_REDACTED, text)
    text = _ENV_SECRET.sub(lambda match: f"{match.group(1)}={_REDACTED}", text)
    text = _JSON_SECRET.sub(lambda match: f'{match.group(1)}"{_REDACTED}"', text)
    return text


def _downgrade_imported_review_metadata(
    metadata: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Make source review proof explicitly inert after identity remapping.

    Package import assigns new message, Session, branch, turn, execution, and
    Artifact-version identities.  Delivery prose can also change when source
    Artifact URLs are replaced with local exact-version URLs.  The source
    Candidate/review digests therefore cannot authenticate the imported row,
    and retaining a Verified badge would turn historical package input into a
    local completion claim.
    """

    if metadata is None:
        return None
    review_status = metadata.get("review_status")
    has_proof = (
        review_status in _IMPORTED_REVIEW_STATUSES
        or metadata.get("gates_completion") is True
        or any(field in metadata for field in _IMPORTED_REVIEW_PROOF_FIELDS)
    )
    if not has_proof:
        return metadata
    downgraded = dict(metadata)
    for field in (
        *_IMPORTED_REVIEW_PROOF_FIELDS,
        "turn_id",
        "execution_id",
    ):
        downgraded.pop(field, None)
    downgraded.update(
        {
            "review_status": "review_unavailable",
            "user_truth": "Imported · unverified",
            "gates_completion": True,
            "unverified": True,
        }
    )
    return downgraded


def _sanitize(value: Any, *, depth: int = 0) -> Any:
    if depth > 48:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if _SECRET_KEY.search(key):
                output[key] = _REDACTED
            else:
                output[key] = _sanitize(item, depth=depth + 1)
        return output
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return _safe_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _safe_text(value)


def _assert_secret_free(value: Any, *, path: str = "payload", depth: int = 0) -> None:
    if depth > 64:
        raise SessionPackageError(f"{path} is nested too deeply")
    if isinstance(value, Mapping):
        for raw_key, item in value.items():
            key = str(raw_key)
            if _SECRET_KEY.search(key):
                allowed = item is None or item is False
                if isinstance(item, str):
                    allowed = item in {"", _REDACTED, "<redacted>"}
                if not allowed:
                    raise SessionPackageError(
                        f"secret value is forbidden at {path}.{key}"
                    )
            _assert_secret_free(item, path=f"{path}.{key}", depth=depth + 1)
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _assert_secret_free(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    if isinstance(value, str) and _safe_text(value) != value:
        raise SessionPackageError(f"secret-looking plaintext is forbidden at {path}")


def _portable_auto_mode_projection(value: Any, **scope: Any) -> dict[str, Any]:
    """Translate the focused portability reducer's error to this wire API."""

    try:
        result = portable_auto_mode_projection(value, **scope)
    except AutoModePortabilityError as error:
        raise SessionPackageError(str(error)) from error
    _assert_secret_free(result, path="review.json.auto_mode")
    return result


def _export_auto_mode_for_publication(
    store: Any,
    root_frame_id: str,
    **scope: Any,
) -> Any:
    """Read Auto Mode state without leaking repository integrity failures.

    Package and share publication are fail-closed trust boundaries.  The local
    REST projection may safely downgrade a broken proof for diagnosis, but an
    export must reject it using this boundary's stable domain error rather than
    exposing a storage exception (or accidentally serializing partial truth).
    """

    exporter = getattr(store, "export_auto_mode_projection", None)
    if not callable(exporter):
        return {}
    try:
        return exporter(root_frame_id, **scope)
    except (ValueError, KeyError, sqlite3.DatabaseError) as error:
        raise SessionPackageError(
            "Auto Mode history failed integrity validation and cannot be published"
        ) from error


def _safe_relative(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise SessionPackageError("package path must be a portable relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise SessionPackageError(f"unsafe package path: {value!r}")
    return path.as_posix()


def _is_secret_path(value: str) -> bool:
    try:
        path = PurePosixPath(_safe_relative(value))
    except SessionPackageError:
        return True
    return any(
        part.lower() in _SECRET_NAMES or part.lower().startswith(".env.")
        for part in path.parts
    ) or (path.suffix.lower() in _SECRET_SUFFIXES)


#: A workspace-relative artifact path may have subdirectories (the project
#: folder import lands files under ``project-inputs/``), but every segment is
#: a plain name and the whole path stays bounded.
_MAX_ARTIFACT_PATH_BYTES = 1024
_MAX_ARTIFACT_PATH_DEPTH = 16


def _unsafe_artifact_path(filename: str) -> bool:
    segments = filename.split("/")
    return (
        len(filename.encode("utf-8")) > _MAX_ARTIFACT_PATH_BYTES
        or len(segments) > _MAX_ARTIFACT_PATH_DEPTH
        or any(
            not segment or segment in {".", ".."} or len(segment.encode("utf-8")) > 255
            for segment in segments
        )
        or bool(re.search(r'[<>:"\\|?*\x00-\x1f]', filename))
    )


def _safe_artifact_filename(value: Any) -> str:
    """A workspace-relative POSIX path, or raise.

    Sub-directories are allowed: rejecting every ``/`` used to drop each file
    imported from a project folder (``project-inputs/<name>``) from the
    package while its checkpoints still referenced it, so the package passed
    verification and then failed every import. Absolute paths, ``.``/``..``,
    empty segments, backslashes and control characters stay refused, and the
    importer still resolves every target inside the new workspace.
    """
    if not isinstance(value, str):
        raise SessionPackageError("artifact filename must be a string")
    filename = value.strip()
    if (
        not filename
        or filename != value
        or _unsafe_artifact_path(filename)
        or _is_secret_path(filename)
    ):
        raise SessionPackageError("secret or unsafe artifact filename")
    return filename


def _secret_text_bytes(data: bytes) -> bool:
    # Entries are already bounded to MAX_ENTRY_BYTES. Decode lossily so binary,
    # NUL-containing, non-UTF-8, and large files cannot bypass ASCII credential
    # signatures; random scientific bytes remain exportable unless they contain
    # an actual high-confidence secret marker.
    text = data.decode("utf-8", errors="ignore")
    return _safe_text(text) != text


def known_secret_bytes(store: Any) -> tuple[bytes, ...]:
    """Return configured secret values without ever serializing them."""

    values: set[str] = set()

    def collect(value: Any, *, secret_key: bool = False) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                collect(item, secret_key=bool(_SECRET_KEY.search(str(key))))
        elif isinstance(value, list):
            for item in value:
                collect(item, secret_key=secret_key)
        elif secret_key and isinstance(value, str) and len(value) >= 8:
            values.add(value)

    for name, value in os.environ.items():
        if _SECRET_KEY.search(name) and len(value) >= 8:
            values.add(value)
    for setting in ("llm_api_key", "agent_plan_key", "model_profiles"):
        raw = store.get_setting(setting)
        if not raw:
            continue
        if setting in {"llm_api_key", "agent_plan_key"}:
            # Resolve through the broker first. Once migrated this row holds
            # a reference, and adding *that* to the redaction set would
            # redact a harmless opaque string while leaving the real key —
            # if it appeared anywhere in the export — untouched. Redaction
            # needs the value it is redacting.
            #
            # An operator-injected credential has no row at all, so it is
            # never reached here; it is covered by the environment scan
            # above, which holds because a broker variable is named
            # OPENAI4S_SECRET_<SCOPE>_<KEY> and every settings credential's
            # key ends in `_api_key`. A future one that does not would need
            # this branch to run without a row rather than a wider regex.
            resolved = store.get_secret_setting(setting)
            if resolved and len(resolved) >= 8:
                values.add(resolved)
            continue
        try:
            collect(json.loads(raw))
        except (TypeError, ValueError):
            continue
    return tuple(
        sorted(
            (value.encode("utf-8") for value in values),
            key=lambda value: (-len(value), value),
        )
    )


def session_import_quarantine_key(root_frame_id: str) -> str:
    return IMPORT_QUARANTINE_SETTING_PREFIX + str(root_frame_id)


def _import_permission_decision(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "ask")).strip().casefold()
    # Imported grants are never trusted. Unknown spellings also fail closed.
    return normalized if normalized in {"ask", "deny"} else "ask"


def _zip_bytes(files: Mapping[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.date_time = (1980, 1, 1, 0, 0, 0)
            preview = zlib.compress(data) if data else b""
            info.compress_type = (
                zipfile.ZIP_STORED
                if data and len(data) / max(1, len(preview)) > MAX_COMPRESSION_RATIO / 2
                else zipfile.ZIP_DEFLATED
            )
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, data)
    return output.getvalue()


class SessionPackageService:
    """Export and import a versioned scientific Session archive."""

    def __init__(
        self,
        store: Any,
        *,
        data_dir: str | Path,
        workspace: Callable[[str, str], str | Path],
        cas: WorkspaceCAS,
    ) -> None:
        self.store = store
        self.data_dir = Path(data_dir).expanduser().resolve()
        self._workspace = workspace
        self.cas = cas
        self._import_lock = threading.Lock()
        self._injection_flags = 0

    def _known_secret_bytes(self) -> tuple[bytes, ...]:
        """Return configured secret values without ever serializing them."""

        return known_secret_bytes(self.store)

    def _contains_secret_bytes(self, data: bytes) -> bool:
        if _secret_text_bytes(data):
            return True
        return any(secret in data for secret in self._known_secret_bytes())

    def _scan_untrusted_text(self, text: Any) -> str:
        """Annotate imported text that trips the static injection detector.

        Imported messages/cells are untrusted third-party content.  Prepending a
        loud banner is a human/model *hint*, not a guarantee — the real boundary
        remains quarantine + never-replay.  Because the annotated text is stored,
        it also reaches the model when ``restore_action_history`` rebuilds the
        provider history after a fresh restart.
        """

        value = str(text or "")
        if not value.strip():
            return value
        try:
            from openai4s.security.injection import scan_tool_result

            verdict = scan_tool_result(value, use_llm=False)
        except Exception:  # noqa: BLE001 - screening must never break an import
            return value
        if verdict.injected:
            self._injection_flags += 1
            return verdict.annotate(value)
        return value

    @staticmethod
    def _bounded_records(name: str, records: list[Any]) -> list[Any]:
        limit = _RECORD_LIMITS[name]
        if len(records) > limit:
            raise SessionPackageError(
                f"session has too many {name.replace('_', ' ')} to package safely"
            )
        return records

    # ------------------------------------------------------------------ export
    def export(
        self,
        root_frame_id: str,
        *,
        runtime_facts: Mapping[str, Any] | None = None,
        include_all_memories: bool = False,
    ) -> dict[str, Any]:
        """One deterministic, versioned package of ``root_frame_id``.

        Item 2: the text of a memory from outside the session's project (the
        global tier, another project, one since deleted) is left out, as a
        share leaves it out (``withhold_outside_memories``): the ledger's
        memory tool calls, the applied memories of a user message, the
        checkpoints' memory snapshots, and the ``memory`` steps and host-call
        previews of the runtime evidence keep their records and ids without
        it. ``include_all_memories`` keeps it.
        ``memory.json`` lists the project's own memories either way.
        """
        frame = self.store.get_frame(root_frame_id)
        if frame is None:
            raise KeyError(f"unknown session {root_frame_id!r}")
        if (frame.get("root_frame_id") or root_frame_id) != root_frame_id:
            raise SessionPackageError("session export requires a root frame")
        export_guard = self.store.session_export_guard(root_frame_id)
        if export_guard["recovery_marker_present"]:
            raise SessionPackageError(
                "session workspace revert requires recovery before export"
            )
        project_id = str(frame.get("project_id") or "default")
        project = self.store.get_project(project_id) or {}
        active_branch = str(export_guard["active_branch_id"])
        branches = self._bounded_records(
            "branches", self.store.list_session_branches(root_frame_id)
        )
        branch_ids = [str(item["branch_id"]) for item in branches]
        if root_frame_id not in branch_ids:
            branches.append(
                {
                    "branch_id": root_frame_id,
                    "root_frame_id": root_frame_id,
                    "parent_branch_id": None,
                    "base_checkpoint_id": None,
                    "head_checkpoint_id": None,
                    "name": None,
                    "created_at": frame.get("created_at"),
                    "updated_at": frame.get("updated_at") or frame.get("created_at"),
                }
            )
            branch_ids.insert(0, root_frame_id)
            self._bounded_records("branches", branches)
        if active_branch not in branch_ids:
            raise SessionPackageError("active session branch metadata is incomplete")

        withhold = self._memory_withholding(project_id, include_all_memories)
        messages = withhold(self._export_messages(root_frame_id))
        cell_frames: dict[str, str] = {}
        cells = self._export_cells(root_frame_id, cell_frames=cell_frames)
        groups: list[dict[str, Any]] = []
        attempts: list[dict[str, Any]] = []
        seen_groups: set[str] = set()
        seen_attempts: set[str] = set()
        for branch_id in branch_ids:
            for group in self.store.list_action_groups(
                root_frame_id, branch_id=branch_id
            ):
                group_id = str(group.get("group_id") or "")
                if group_id and group_id not in seen_groups:
                    seen_groups.add(group_id)
                    groups.append(withhold(self._safe_group(group)))
            for attempt in self.store.list_execution_attempts(
                root_frame_id=root_frame_id, branch_id=branch_id
            ):
                attempt_id = str(attempt.get("attempt_id") or "")
                if attempt_id and attempt_id not in seen_attempts:
                    seen_attempts.add(attempt_id)
                    attempts.append(_sanitize(attempt))
        groups.sort(key=lambda item: (item["branch_id"], item["ordinal"]))
        attempts.sort(
            key=lambda item: (
                str(item.get("group_id") or ""),
                int(item.get("attempt_ordinal") or 0),
            )
        )
        self._bounded_records("groups", groups)
        self._bounded_records("execution_attempts", attempts)

        checkpoints = self._bounded_records(
            "checkpoints",
            self.store.list_session_checkpoints(
                root_frame_id,
                limit=_RECORD_LIMITS["checkpoints"] + 1,
                without=_ONLY_OF_THE_LAST_CHECKPOINT,
            ),
        )
        heads = {branch.get("head_checkpoint_id") for branch in branches}
        for checkpoint in checkpoints:
            if checkpoint["checkpoint_id"] in heads:
                whole = self.store.get_session_checkpoint(checkpoint["checkpoint_id"])
                if whole is not None:  # else it was deleted: the last guard refuses
                    for name in _ONLY_OF_THE_LAST_CHECKPOINT:
                        checkpoint[name] = whole[name]
        checkpoint_states = self._bounded_records(
            "checkpoint_states",
            [
                state
                for checkpoint in checkpoints
                if (
                    state := self.store.get_checkpoint_state_snapshot(
                        str(checkpoint.get("checkpoint_id") or ""),
                        include_state=True,
                    )
                )
                is not None
            ],
        )
        # A checkpoint's memory snapshot holds the project's memories as they
        # were then, one since moved to another project or deleted included.
        # A state the projection changes gets its digest again: the import
        # checks the state it reads against ``state_sha256``.
        for record in checkpoint_states:
            state = record.get("state")
            projected = withhold(state)
            if projected != state:
                record["state"] = projected
                record["state_sha256"] = _sha256(_canonical_json(projected))
        operations = self._bounded_records(
            "operations",
            self.store.list_snapshot_operations(
                root_frame_id, limit=_RECORD_LIMITS["operations"] + 1
            ),
        )
        recovery = self._bounded_records(
            "recovery_journal",
            self.store.list_recovery_events(
                root_frame_id=root_frame_id,
                limit=_RECORD_LIMITS["recovery_journal"] + 1,
            ),
        )
        workspace_files, workspace_projection = self._export_workspace(
            root_frame_id,
            active_branch=active_branch,
            checkpoints=checkpoints,
        )
        (
            artifact_files,
            artifact_projection,
            environment_snapshots,
        ) = self._export_artifacts(root_frame_id)
        # A checkpoint may name a version of an Artifact the package excluded
        # (a secret filename, nothing importable). Keep only versions the
        # package carries, or the importer refuses the whole package as an
        # "unknown identity" after verification already said it was fine.
        exported_versions = {
            str(version.get("version_id"))
            for item in artifact_projection.get("artifacts") or []
            for version in item.get("versions") or []
            if version.get("version_id")
        }
        for checkpoint in checkpoints:
            listed = checkpoint.get("artifact_versions")
            if isinstance(listed, list):
                checkpoint["artifact_versions"] = [
                    version_id
                    for version_id in listed
                    if str(version_id) in exported_versions
                ]
        artifact_projection["completion_deliveries"] = (
            self._export_completion_deliveries(
                root_frame_id,
                messages=messages,
                artifacts=artifact_projection,
            )
        )
        safe_artifact_ids = {
            str(item.get("artifact_id"))
            for item in artifact_projection.get("artifacts") or []
            if item.get("artifact_id")
        }
        safe_version_ids = {
            str(version.get("version_id"))
            for artifact in artifact_projection.get("artifacts") or []
            for version in artifact.get("versions") or []
            if version.get("version_id")
        }
        safe_cell_ids = {
            str(cell.get("producing_cell_id"))
            for cell in cells
            if cell.get("producing_cell_id")
        }
        # A version may name a producer that is not a packaged Cell: a
        # background task from before those were recorded as Cells, or a Cell
        # whose row was never written. The importer refuses a reference it
        # cannot resolve, so the package says "no producing Cell" instead of
        # naming an id nothing in it answers to.
        produced_outside_a_cell = 0
        for item in artifact_projection.get("artifacts") or []:
            for version in item.get("versions") or []:
                producer = version.get("producing_cell_id")
                if producer and str(producer) not in safe_cell_ids:
                    version["producing_cell_id"] = None
                    produced_outside_a_cell += 1
        raw_auto_mode = _export_auto_mode_for_publication(self.store, root_frame_id)
        auto_trust_state = (
            raw_auto_mode.get("trust_state", "local")
            if isinstance(raw_auto_mode, Mapping)
            else "local"
        )
        auto_mode = _portable_auto_mode_projection(
            raw_auto_mode,
            trust_state=auto_trust_state,
            root_frame_id=root_frame_id,
            branch_ids=set(branch_ids),
            artifact_ids=safe_artifact_ids,
            version_ids=safe_version_ids,
            cell_ids=safe_cell_ids,
            action_group_ids=seen_groups,
            turn_ids={
                str(group.get("turn_id")) for group in groups if group.get("turn_id")
            },
            action_group_scopes={
                str(group["group_id"]): group
                for group in groups
                if group.get("group_id")
            },
        )

        generations = self._export_generations(
            root_frame_id,
            branch_ids=set(branch_ids),
            cells=cells,
            attempts=attempts,
            environment_snapshots=environment_snapshots,
            recovery=recovery,
        )
        environment = {
            "generations": generations,
            "artifact_environment_snapshots": environment_snapshots,
        }
        permission_state = self.store.list_permission_rules_for_frame(
            root_frame_id=root_frame_id,
            project_id=project_id,
        )
        permissions = {
            "policy": "imported allow rules are downgraded to ask",
            "project": _sanitize(permission_state.get("project") or []),
            "conversation": _sanitize(permission_state.get("conversation") or []),
        }
        self._bounded_records("permission_rules", permissions["project"])
        if (
            len(permissions["project"]) + len(permissions["conversation"])
            > _RECORD_LIMITS["permission_rules"]
        ):
            raise SessionPackageError(
                "session has too many permission rules to package safely"
            )
        capability_rows = [
            _sanitize(item)
            for item in self.store.list_explicit_capability_states()
            if (item.get("scope") == "project" and item.get("scope_id") == project_id)
            or (
                item.get("scope") == "session" and item.get("scope_id") == root_frame_id
            )
        ]
        self._bounded_records("capability_states", capability_rows)
        lineage_edges = self._bounded_records(
            "lineage_edges", self._export_lineage(artifact_projection)
        )
        for edge in lineage_edges:
            producer = edge.get("producing_cell_id")
            if producer and str(producer) not in safe_cell_ids:
                edge["producing_cell_id"] = None
        plans = self._bounded_records(
            "plans",
            self.store.list_plans(root_frame_id, limit=_RECORD_LIMITS["plans"] + 1),
        )
        plans = [
            {
                **item,
                "artifact_id": (
                    item.get("artifact_id")
                    if not item.get("artifact_id")
                    or str(item.get("artifact_id")) in safe_artifact_ids
                    else None
                ),
            }
            for item in plans
        ]
        annotations = self._bounded_records(
            "annotations", self.store.list_annotations(root_frame_id)
        )
        annotations = [
            package_annotation(item)
            for item in annotations
            if str(item.get("artifact_id") or "") in safe_artifact_ids
        ]
        memories = self._bounded_records(
            "memories",
            # What this project owns, not what it inherits. A scoped read now
            # merges the global tier in, and packaging those would hand the
            # recipient the exporting installation's cross-project background
            # re-scoped as this session's own -- a promotion nobody asked for,
            # and a duplicate on every re-import.
            [
                item
                for item in self.store.list_memories(project_id=project_id)
                if item.get("project_id") == project_id
            ],
        )
        step_count = int(self.store.step_count(root_frame_id) or 0)
        review_steps = self._bounded_records(
            "review_steps",
            [
                item
                for item in self.store.list_steps(
                    root_frame_id, limit=max(1, step_count + 1)
                )
                if str(item.get("kind") or "").casefold()
                in {"review", "review_settings"}
            ],
        )
        local_review_auto = self.store.get_setting(f"review:auto:{root_frame_id}")
        local_reviewer_model = self.store.get_setting(f"review:model:{root_frame_id}")
        review_settings = {
            "auto_review": (
                None
                if local_review_auto is None
                else str(local_review_auto).casefold() in {"1", "true", "yes", "on"}
            ),
            "reviewer_model": (
                None
                if local_reviewer_model in (None, "", "__agent__")
                else _safe_text(local_reviewer_model)
            ),
            "active_on_import": False,
        }

        files: dict[str, bytes] = {
            "session.json": _canonical_json(
                {
                    "schema_version": PACKAGE_SCHEMA_VERSION,
                    "source": {
                        "project_id": project_id,
                        "root_frame_id": root_frame_id,
                        "active_branch_id": active_branch,
                    },
                    "project": {
                        "name": _safe_text(project.get("name") or "Imported research"),
                        "description": _safe_text(project.get("description") or ""),
                        # The project's Agent Context shaped every turn of this
                        # session; without it a recipient cannot tell why the
                        # agent behaved as it did. Import never applies it.
                        "context": _safe_text(project.get("context") or ""),
                    },
                    "frame": {
                        key: _sanitize(frame.get(key))
                        for key in (
                            "name",
                            "task_summary",
                            "model",
                            "effort",
                            "runtime_env",
                            "created_at",
                            "updated_at",
                        )
                    },
                    "messages": messages,
                }
            ),
            "ledger.json": _canonical_json(
                {"groups": groups, "execution_attempts": attempts}
            ),
            "notebook.json": _canonical_json({"cells": cells}),
            "snapshots.json": _canonical_json(
                {
                    "branches": _sanitize(branches),
                    "checkpoints": _sanitize(checkpoints),
                    "checkpoint_states": _sanitize(checkpoint_states),
                    "operations": _sanitize(operations),
                    "recovery_journal": _sanitize(recovery),
                    "workspace": workspace_projection,
                }
            ),
            "artifacts.json": _canonical_json(artifact_projection),
            "environment.json": _canonical_json(environment),
            "lineage.json": _canonical_json({"edges": lineage_edges}),
            "plans.json": _canonical_json({"plans": _sanitize(plans)}),
            "review.json": _canonical_json(
                {
                    "annotations": _sanitize(annotations),
                    "activity_steps": _sanitize(review_steps),
                    "settings": review_settings,
                    # Optional within package schema v1. Older readers ignore
                    # this member; older packages omit it and still import.
                    "auto_mode": auto_mode,
                }
            ),
            "memory.json": _canonical_json({"memories": _sanitize(memories)}),
            "permissions.json": _canonical_json(permissions),
            "capabilities.json": _canonical_json({"states": capability_rows}),
            **workspace_files,
            **artifact_files,
        }
        files["REPRODUCE.md"] = _reproduce_notes(
            root_frame_id=root_frame_id,
            project_name=_safe_text(project.get("name") or ""),
            environment=environment,
            artifacts=artifact_projection,
            lineage_edges=lineage_edges,
            cell_count=len(cells),
            produced_outside_a_cell=produced_outside_a_cell,
        )
        files.update(
            self._runtime_files(
                root_frame_id,
                files=files,
                runtime_facts=runtime_facts,
                cell_frames=cell_frames,
                branches=(root_frame_id, active_branch),
                withhold=withhold,
            )
        )
        files = self._redact_local_paths(
            files, root_frame_id, branches=(root_frame_id, active_branch)
        )
        for name, payload in files.items():
            if self._contains_secret_bytes(payload):
                raise SessionPackageError(
                    f"session package export still contains secret material: {name}"
                )
        local_paths_left = self._note_local_paths_left(files)
        manifest_body = {
            "format": PACKAGE_FORMAT,
            "schema_version": PACKAGE_SCHEMA_VERSION,
            "files": [
                {"path": name, "size": len(data), "sha256": _sha256(data)}
                for name, data in sorted(files.items())
            ],
        }
        manifest = {
            **manifest_body,
            "manifest_sha256": _sha256(_canonical_json(manifest_body)),
        }
        files["manifest.json"] = _canonical_json(manifest)
        if sum(len(payload) for payload in files.values()) > MAX_UNCOMPRESSED_BYTES:
            raise SessionPackageError("session package expands beyond its limit")
        data = _zip_bytes(files)
        if len(data) > MAX_ARCHIVE_BYTES:
            raise SessionPackageError("session package archive exceeds its limit")
        final_guard = self.store.session_export_guard(root_frame_id)
        if final_guard["recovery_marker_present"]:
            raise SessionPackageError(
                "session workspace revert requires recovery before export"
            )
        if final_guard != export_guard:
            raise SessionPackageError(
                "session active branch or head changed during export; retry"
            )
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", root_frame_id).strip("-")
        return {
            "filename": f"{stem or 'session'}.openai4s-session.zip",
            "content_type": "application/vnd.openai4s.session+zip",
            "data": data,
            "size_bytes": len(data),
            "sha256": _sha256(data),
            "schema_version": PACKAGE_SCHEMA_VERSION,
            "immutable": True,
            "local_paths_left": local_paths_left,
        }

    def _memory_withholding(
        self, project_id: str, include_all: bool
    ) -> Callable[[Any], Any]:
        """The export's memory projection (item 2): unchanged when every
        memory was asked for, else the share's, over the memories the
        session's project holds in any state."""

        if include_all:
            return lambda value: value
        # Imported here: share_projection builds on this module.
        from openai4s.server.share_projection import withhold_outside_memories

        own = frozenset(
            str(row.get("memory_id"))
            for row in self.store.memories.candidates([project_id])
        )
        return lambda value: withhold_outside_memories(value, own)

    def _note_local_paths_left(self, files: dict[str, bytes]) -> int:
        """Count this machine's paths redaction left as written, and say so.

        Message text, cell code and output, and the user's own files are
        covered by digests or are the user's words, so they are not rewritten
        (the owner's choice: tell the person instead). The count goes into
        the package's own notes, per member and without the paths themselves,
        and back to the caller so the page can say it before anyone shares
        the file. Runs before the manifest, so the note is hashed like the rest.
        """

        patterns = [_DATA_DIR_PATH] + [
            re.compile(re.escape(prefix) + r"(?=[/\\\s\"'),;:]|$)")
            for prefix, _label in self._machine_path_prefixes()
            if len(prefix) > 1 and prefix != "/"
        ]
        counts: dict[str, int] = {}
        for name, payload in files.items():
            try:
                text = payload.decode("utf-8")
            except UnicodeDecodeError:
                continue
            spans = {
                match.start()
                for pattern in patterns
                for match in pattern.finditer(text)
            }
            if spans:
                counts[name] = len(spans)
        total = sum(counts.values())
        if total:
            note_name = (
                package_runtime.DIAGNOSTICS_FILE
                if package_runtime.DIAGNOSTICS_FILE in files
                else "REPRODUCE.md"
            )
            lines = [
                "",
                "## Local paths left as written",
                "",
                f"{total} absolute path(s) of the exporting machine remain in text "
                "this package keeps byte-exact: messages, cell code and output "
                "(covered by digests), and the session's own files. They were "
                "not rewritten. Check them before you share this package.",
                "",
            ]
            lines += [
                f"- `{name}`: {count}"
                for name, count in sorted(counts.items(), key=lambda item: -item[1])[
                    :20
                ]
            ]
            files[note_name] = files.get(note_name, b"").rstrip(b"\n") + (
                "\n".join(lines) + "\n"
            ).encode("utf-8")
        return total

    #: Package documents that carry this machine's absolute paths (interpreters,
    #: environment prefixes, worker argv, tracebacks), and which keys to
    #: rewrite in each; ``None`` means every string value. Message text, cell
    #: code and anything a digest covers are deliberately not listed.
    #:
    #: ``snapshots.json`` used to be a list of eight keys. A checkpoint copies
    #: whole kernel-generation records, so every key a generation gained that
    #: the list did not (``working_directory``, ``sandbox.workspace``,
    #: ``sandbox.temp_dir``) shipped the data directory: 176 paths in one
    #: reviewed export. It is the platform's own metadata, so all of it is
    #: rewritten and the exception is what gets named.
    _PATH_REDACTION: dict[str, frozenset[str] | None] = {
        "environment.json": None,
        "snapshots.json": None,
        "notebook.json": frozenset({"stdout", "stderr", "error", "traceback"}),
        # ``messages`` are a result's tool-message copies of the observation
        # (CLI-28: a cell's printout of its working directory shipped there).
        "ledger.json": frozenset({"observation", "messages"}),
    }
    #: Subtrees kept byte-exact inside a document that is otherwise rewritten
    #: whole. ``checkpoint_states[].state`` is covered by ``state_sha256`` and
    #: holds what the user wrote (plans, annotations, memory), like a message.
    _PATH_REDACTION_KEEP: dict[str, frozenset[str]] = {
        "snapshots.json": frozenset({"checkpoint_states"}),
    }

    def _machine_path_prefixes(self) -> list[tuple[str, str]]:
        """This machine's own directories and the label each one exports as."""

        prefixes = [(str(self.data_dir), "<data_dir>")]
        home = Path.home()
        for spelling in {str(home), str(home.resolve())}:
            prefixes.append((spelling, "~"))
        # A kernel's private temp directory. On macOS it sits under a
        # per-account `/var/folders/<xx>/<hash>/T`, which names the account as
        # surely as the home directory does. A shared root such as `/tmp` is
        # left alone: it identifies nobody, and rewriting it would edit every
        # `/tmp/...` a cell ever printed.
        temp = Path(tempfile.gettempdir())
        for spelling in {str(temp), str(temp.resolve())}:
            if len(Path(spelling).parts) > 3:
                prefixes.append((spelling, "<tmp>"))
        return prefixes

    def _as_this_data_dir(self, value: str) -> str:
        """Re-root a path through a data-directory folder under this one.

        The prefix rules know this machine's directories, so a record written
        before the data directory was moved shipped its old location. Run
        first, so the prefix rules then give it the label a path recorded
        here gets (``.``, ``<data_dir>``).
        """

        data_dir = str(self.data_dir)
        return _DATA_DIR_PATH.sub(lambda _match: data_dir, value)

    def _redact_local_paths(
        self,
        files: dict[str, bytes],
        root_frame_id: str,
        *,
        branches: tuple[str, ...],
    ) -> dict[str, bytes]:
        """Replace this machine's absolute paths before the package is hashed.

        A package is made to be handed to someone else, and it carried the
        exporter's username hundreds of times (``/Users/<name>/...`` in every
        interpreter, prefix and traceback). Session workspaces become relative
        (``.``), the daemon data directory becomes ``<data_dir>`` and the home
        directory ``~``; the path *shape* — which kind of interpreter, which
        environment — stays readable.
        """

        prefixes: list[tuple[str, str]] = []
        for branch_id in dict.fromkeys(branches):
            try:
                path = Path(self._workspace(root_frame_id, branch_id)).expanduser()
            except Exception:  # noqa: BLE001 - one path fewer, not a failed export
                continue
            for spelling in {str(path), str(path.resolve())}:
                prefixes.append((spelling, "."))
        # CLI-28: `openai4s run` works in the directory it was started from,
        # not in the session workspace above. Outside the home and data
        # directories (an HPC scratch, an external disk) that path shipped
        # whole, account name included. The kernel generations record it.
        for spelling in _recorded_working_directories(files):
            prefixes.append((spelling, "."))
        prefixes.extend(self._machine_path_prefixes())
        patterns = [
            (re.compile(re.escape(prefix) + r"(?=[/\\\s\"'),;:]|$)"), label)
            for prefix, label in sorted(
                prefixes, key=lambda item: len(item[0]), reverse=True
            )
            if len(prefix) > 1 and prefix != "/"
        ]

        def text(value: str) -> str:
            value = self._as_this_data_dir(value)
            for pattern, label in patterns:
                value = pattern.sub(label, value)
            return value

        def walk(
            value: Any,
            keys: frozenset[str] | None,
            active: bool,
            keep: frozenset[str],
        ) -> Any:
            if isinstance(value, Mapping):
                return {
                    key: (
                        item
                        if key in keep
                        else walk(
                            item, keys, active or keys is None or key in keys, keep
                        )
                    )
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [walk(item, keys, active, keep) for item in value]
            if isinstance(value, str) and (active or keys is None):
                return text(value)
            return value

        output = dict(files)
        for name, keys in self._PATH_REDACTION.items():
            payload = files.get(name)
            if payload is None:
                continue
            document = json.loads(payload)
            keep = self._PATH_REDACTION_KEEP.get(name, frozenset())
            output[name] = _canonical_json(walk(document, keys, False, keep))
        return output

    def _runtime_scrubber(
        self, working_directories: Iterable[str] = ()
    ) -> Callable[[Any], Any]:
        """Redaction for runtime evidence, which must never fail an export.

        The required documents fail closed: a secret that survives
        ``_sanitize`` aborts the whole export. Runtime evidence is supporting
        material, and refusing a user's export because a host-call preview
        quoted their key would take away the one artifact they were trying to
        send. So known secret values are replaced rather than refused, and the
        daemon's data directory and the user's home directory are shortened --
        a username is not diagnostic, where a path's shape under them is.
        """

        secrets = [
            value.decode("utf-8", "ignore")
            for value in self._known_secret_bytes()
            if value.decode("utf-8", "ignore")
        ]
        replacements: list[tuple[re.Pattern[str], str]] = []
        # CLI-28: the directory a run worked in, as in the package documents.
        prefixes = [(path, ".") for path in working_directories]
        prefixes.extend(self._machine_path_prefixes())
        for prefix, label in sorted(
            prefixes, key=lambda item: len(item[0]), reverse=True
        ):
            if len(prefix) > 1 and prefix != "/":
                replacements.append(
                    (re.compile(re.escape(prefix) + r"(?=[/\\\s\"'),;:]|$)"), label)
                )

        def text(value: str) -> str:
            value = _safe_text(value)
            for secret in secrets:
                if secret in value:
                    value = value.replace(secret, _REDACTED)
            value = self._as_this_data_dir(value)
            for pattern, label in replacements:
                value = pattern.sub(label, value)
            return value

        def walk(value: Any, depth: int = 0) -> Any:
            if depth > 48:
                return "[TRUNCATED]"
            if isinstance(value, Mapping):
                output: dict[str, Any] = {}
                for raw_key, item in value.items():
                    key = str(raw_key)
                    output[key] = (
                        _REDACTED if _SECRET_KEY.search(key) else walk(item, depth + 1)
                    )
                return output
            if isinstance(value, (list, tuple)):
                return [walk(item, depth + 1) for item in value]
            if isinstance(value, str):
                return text(value)
            if value is None or isinstance(value, (bool, int, float)):
                return value
            return text(str(value))

        return walk

    def _runtime_files(
        self,
        root_frame_id: str,
        *,
        files: Mapping[str, bytes],
        runtime_facts: Mapping[str, Any] | None,
        cell_frames: Mapping[str, str],
        branches: tuple[str, ...] = (),
        withhold: Callable[[Any], Any] = lambda value: value,
    ) -> dict[str, bytes]:
        """``runtime/*.json``, ``runtime/diagnosis.json`` and ``DIAGNOSTICS.md``.

        Every member is optional within schema v1: listed and hashed like the
        rest, secret-scanned by any importer, and ignored by one that predates
        it. A member that would still carry secret material after redaction is
        dropped and the drop is recorded, instead of failing the export.
        ``withhold`` is the export's memory projection (item 2), applied to
        each collected document before it is scrubbed.
        """

        scrub = self._runtime_scrubber(_recorded_working_directories(files))

        workspaces: set[str] = set()
        for branch_id in dict.fromkeys(branches):
            try:
                path = Path(self._workspace(root_frame_id, branch_id)).expanduser()
                workspaces.update({str(path), str(path.resolve())})
            except Exception:  # noqa: BLE001 - one path fewer, not a failed export
                continue
        documents, collection = package_runtime.collect_runtime_documents(
            self.store,
            root_frame_id,
            facts=runtime_facts,
            scrub=lambda document: scrub(withhold(document)),
            safe_group=self._safe_group,
            cell_frames=cell_frames,
            workspaces=sorted(workspaces),
        )
        sections = collection["sections"]
        output: dict[str, bytes] = {}
        for path, document in sorted(documents.items()):
            payload = _canonical_json(document)
            if self._contains_secret_bytes(payload):
                name = path.removeprefix("runtime/").removesuffix(".json")
                sections[name] = {"status": "omitted", "reason": "secret_filter"}
                continue
            output[path] = payload
        readable: dict[str, Any] = {
            name: json.loads(files[name])
            for name in (
                "session.json",
                "ledger.json",
                "notebook.json",
                "environment.json",
                "snapshots.json",
            )
            if name in files
        }
        readable.update({path: json.loads(payload) for path, payload in output.items()})
        readable["manifest.json"] = {
            "format": PACKAGE_FORMAT,
            "schema_version": PACKAGE_SCHEMA_VERSION,
        }
        readable[package_runtime.COLLECTION_FILE] = collection
        try:
            diagnosis = package_diagnosis.diagnose(readable)
        except Exception as error:  # noqa: BLE001 - a report must not block export
            from openai4s.server.errors import safe_type_name

            sections["diagnosis"] = {
                "status": "unavailable",
                "reason": safe_type_name(error),
            }
        else:
            derived = {
                package_runtime.DIAGNOSIS_FILE: _canonical_json(scrub(diagnosis)),
                package_runtime.DIAGNOSTICS_FILE: scrub(
                    package_diagnosis.render_markdown(diagnosis)
                ).encode("utf-8"),
            }
            for path, payload in derived.items():
                if self._contains_secret_bytes(payload):
                    sections["diagnosis"] = {
                        "status": "omitted",
                        "reason": "secret_filter",
                    }
                    break
            else:
                sections["diagnosis"] = {"status": "ok"}
                output.update(derived)
        collection["sections"] = dict(sorted(sections.items()))
        output[package_runtime.COLLECTION_FILE] = _canonical_json(collection)
        return output

    def _export_messages(self, root_frame_id: str) -> list[dict[str, Any]]:
        count = int(self.store.message_count(root_frame_id) or 0)
        if count > _RECORD_LIMITS["messages"]:
            raise SessionPackageError("session has too many messages to package safely")
        messages = self.store.list_messages(root_frame_id, limit=max(1, count + 1))
        boundaries = self.store.list_message_boundaries(
            root_frame_id, limit=max(1, count + 1)
        )
        output: list[dict[str, Any]] = []
        for index, message in enumerate(messages):
            boundary = boundaries[index] if index < len(boundaries) else {}
            metadata = message.get("metadata")
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, ValueError):
                    metadata = None
            output.append(
                {
                    "message_id": boundary.get("message_id"),
                    "branch_id": boundary.get("branch_id") or root_frame_id,
                    "seq": message.get("seq", index),
                    "role": str(message.get("role") or "assistant"),
                    "content": _safe_text(message.get("content") or ""),
                    "metadata": _sanitize(metadata),
                    "created_at": message.get("created_at"),
                }
            )
        return self._bounded_records("messages", output)

    def _export_cells(
        self,
        root_frame_id: str,
        *,
        cell_frames: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        summaries = self._bounded_records("cells", self.store.list_cells(root_frame_id))
        for summary in summaries:
            cell_id = str(summary.get("producing_cell_id") or "")
            cell = self.store.cell_detail(cell_id) or summary
            safe = _sanitize(cell)
            safe.pop("project_id", None)
            safe.pop("root_frame_id", None)
            frame_id = safe.pop("frame_id", None)
            # The Notebook stays frame-free (import folds every Cell into the
            # new root), but which delegated child ran a Cell is runtime
            # evidence: `runtime/frames.json` keeps the attribution.
            if (
                cell_frames is not None
                and cell_id
                and frame_id
                and str(frame_id) != root_frame_id
            ):
                cell_frames[cell_id] = str(frame_id)
            output.append(safe)
        output.sort(
            key=lambda item: (
                int(item.get("state_revision") or item.get("cell_index") or 0),
                str(item.get("producing_cell_id") or ""),
            )
        )
        return self._bounded_records("cells", output)

    def _export_generations(
        self,
        root_frame_id: str,
        *,
        branch_ids: set[str],
        cells: list[dict[str, Any]],
        attempts: list[dict[str, Any]],
        environment_snapshots: list[dict[str, Any]],
        recovery: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Export only session-owned generations and bind every reference.

        Artifact snapshots may have been produced by delegated frames whose
        kernels use the child frame as their generation root. Include those
        referenced generations, but project them onto the package Session's
        root branch: imported generations are inert historical identities,
        not restartable child workers. Dangling or foreign identifiers are
        cleared rather than becoming live cross-session references.
        """

        requested: set[str] = {
            str(row.get("generation_id"))
            for row in (*cells, *attempts, *environment_snapshots)
            if row.get("generation_id")
        }
        for row in recovery:
            for key in ("source_generation_id", "candidate_generation_id"):
                if row.get(key):
                    requested.add(str(row[key]))

        records: dict[str, dict[str, Any]] = {}

        def session_owned(row: Mapping[str, Any]) -> bool:
            generation_root = str(row.get("root_frame_id") or "")
            if generation_root == root_frame_id:
                return True
            frame = self.store.get_frame(generation_root)
            return bool(
                isinstance(frame, Mapping)
                and str(frame.get("root_frame_id") or generation_root) == root_frame_id
            )

        def add(row: Any) -> None:
            if not isinstance(row, Mapping) or not session_owned(row):
                return
            generation_id = str(row.get("generation_id") or "")
            if not generation_id:
                return
            portable = _sanitize(row)
            portable["root_frame_id"] = root_frame_id
            if (
                str(row.get("root_frame_id") or "") != root_frame_id
                or str(portable.get("branch_id") or "") not in branch_ids
            ):
                portable["branch_id"] = root_frame_id
            records[generation_id] = portable

        for row in self.store.list_kernel_generations(root_frame_id):
            add(row)
        for generation_id in sorted(requested):
            try:
                add(self.store.get_kernel_generation(generation_id))
            except Exception:  # noqa: BLE001 - an unbound id is scrubbed below
                continue

        valid = set(records)
        for row in (*cells, *attempts):
            generation_id = row.get("generation_id")
            if generation_id and str(generation_id) not in valid:
                row["generation_id"] = None
        for snapshot in environment_snapshots:
            generation_id = snapshot.get("generation_id")
            if generation_id and str(generation_id) not in valid:
                snapshot["generation_id"] = None
                snapshot["generation_confidence"] = None
                snapshot["provenance"] = "unresolved_generation_removed_on_export"
        for row in recovery:
            for key in ("source_generation_id", "candidate_generation_id"):
                generation_id = row.get(key)
                if generation_id and str(generation_id) not in valid:
                    row[key] = None

        ordered = sorted(
            records.values(),
            key=lambda item: (
                str(item.get("branch_id") or ""),
                str(item.get("language") or ""),
                int(item.get("ordinal") or 0),
                str(item.get("generation_id") or ""),
            ),
        )
        return self._bounded_records("generations", ordered)

    @staticmethod
    def _safe_group(group: Mapping[str, Any]) -> dict[str, Any]:
        events = []
        for event in group.get("events") or []:
            events.append(
                {
                    key: _sanitize(event.get(key))
                    for key in (
                        "event_id",
                        "sequence",
                        "type",
                        "action_id",
                        "tool_call_id",
                        "wire_id",
                        "canonical_arguments",
                        "raw_arguments",
                        "result",
                        "side_effect_class",
                        "resource_keys",
                        "created_at",
                    )
                }
            )
        return {
            key: _sanitize(group.get(key))
            for key in (
                "group_id",
                "root_frame_id",
                "branch_id",
                "turn_id",
                "ordinal",
                "kind",
                "provider",
                "model",
                "wire_state",
                "assistant_content",
                "assistant_message",
                "usage",
                "cost_usd",
                "created_at",
            )
        } | {"events": events}

    def _export_workspace(
        self,
        root_frame_id: str,
        *,
        active_branch: str,
        checkpoints: list[dict[str, Any]],
    ) -> tuple[dict[str, bytes], dict[str, Any]]:
        source_ids = {
            str(item["workspace_tree_id"])
            for item in checkpoints
            if item.get("workspace_tree_id")
        }
        active_workspace = (
            Path(self._workspace(root_frame_id, active_branch)).expanduser().resolve()
        )
        active_workspace.mkdir(parents=True, exist_ok=True)
        current = self.cas.capture(active_workspace)
        source_ids.add(str(current["tree_id"]))
        files: dict[str, bytes] = {}
        tree_map: dict[str, str] = {}
        trees: list[dict[str, Any]] = []
        for source_id in sorted(source_ids):
            tree = self.cas.get_tree(source_id)
            entries = []
            skipped = list(tree.get("skipped") or [])
            for entry in tree.get("entries") or []:
                try:
                    relative = _safe_relative(str(entry.get("path") or ""))
                except SessionPackageError:
                    # A POSIX name with a backslash is a valid workspace file
                    # but not a portable package path: leave it out, say so.
                    skipped.append(
                        {
                            "path": str(entry.get("path") or ""),
                            "reason": "session_package_not_portable",
                        }
                    )
                    continue
                data = self.cas.get_blob(str(entry.get("blob") or ""))
                if _is_secret_path(relative) or self._contains_secret_bytes(data):
                    skipped.append(
                        {"path": relative, "reason": "session_package_secret_filter"}
                    )
                    continue
                digest = _sha256(data)
                if digest != entry.get("blob"):
                    raise SessionPackageError("workspace CAS blob checksum mismatch")
                files[f"workspace/blobs/{digest}"] = data
                entries.append(
                    {
                        "path": relative,
                        "blob": digest,
                        "size": len(data),
                        "mode": int(entry.get("mode") or 0o600) & 0o777,
                    }
                )
            entries.sort(key=lambda item: item["path"])
            skipped = _sanitize(skipped)
            skipped.sort(
                key=lambda item: (item.get("path", ""), item.get("reason", ""))
            )
            body = {"version": 1, "entries": entries, "skipped": skipped}
            safe_tree_id = _sha256(_canonical_json(body))
            safe_tree = {**body, "tree_id": safe_tree_id}
            files[f"workspace/trees/{safe_tree_id}.json"] = _canonical_json(safe_tree)
            tree_map[source_id] = safe_tree_id
            trees.append({"source_tree_id": source_id, "tree_id": safe_tree_id})
        return files, {
            "active_branch_id": active_branch,
            "active_source_tree_id": str(current["tree_id"]),
            "tree_map": tree_map,
            "trees": trees,
        }

    def _export_artifacts(
        self, root_frame_id: str
    ) -> tuple[dict[str, bytes], dict[str, Any], list[dict[str, Any]]]:
        files: dict[str, bytes] = {}
        artifacts: list[dict[str, Any]] = []
        env_by_id: dict[str, dict[str, Any]] = {}
        excluded: list[dict[str, str]] = []
        source_artifacts = self._bounded_records(
            "artifacts", self.store.list_artifacts({"root_frame_id": root_frame_id})
        )
        version_count = 0
        for artifact in sorted(
            source_artifacts,
            key=lambda item: str(item.get("artifact_id") or ""),
        ):
            filename = str(artifact.get("filename") or "artifact")
            try:
                filename = _safe_artifact_filename(filename)
            except SessionPackageError:
                excluded.append(
                    {
                        "artifact_id": str(artifact.get("artifact_id") or ""),
                        # Name the real reason: a path that is merely
                        # unusual is not a secret.
                        "reason": (
                            "secret_filename"
                            if _is_secret_path(filename.strip())
                            else "unsafe_filename"
                        ),
                    }
                )
                continue
            versions = []
            source_versions = self.store.list_versions(artifact["artifact_id"])
            version_count += len(source_versions)
            if version_count > _RECORD_LIMITS["artifact_versions"]:
                raise SessionPackageError(
                    "session has too many artifact versions to package safely"
                )
            source_versions.sort(
                key=lambda item: (
                    int(item.get("created_at") or 0),
                    str(item.get("version_id") or ""),
                )
            )
            for version in source_versions:
                meta = self.store.version_meta(str(version["version_id"])) or version
                candidate = meta.get("snapshot_path") or meta.get("path")
                record = {
                    key: _sanitize(meta.get(key))
                    for key in (
                        "version_id",
                        "content_type",
                        "size_bytes",
                        "checksum",
                        "producing_cell_id",
                        "frame_id",
                        "created_at",
                        "env_snapshot_id",
                        # Where the data came from. A package whose artifacts
                        # cannot say that is missing the half of provenance a
                        # recipient most needs -- the environment answers "how
                        # was this made", the source answers "from what".
                        "source",
                    )
                }
                record["filename"] = filename
                data: bytes | None = None
                if candidate:
                    data = _read_regular(Path(str(candidate)), MAX_ENTRY_BYTES)
                if (
                    data is None
                    or len(data) > MAX_ENTRY_BYTES
                    or self._contains_secret_bytes(data)
                    or (meta.get("checksum") and _sha256(data) != meta.get("checksum"))
                ):
                    record.update({"available": False, "snapshot_sha256": None})
                else:
                    digest = _sha256(data)
                    files[f"artifact-data/{digest}"] = data
                    record.update(
                        {
                            "available": True,
                            "snapshot_sha256": digest,
                            "size_bytes": len(data),
                            "checksum": digest,
                        }
                    )
                    snapshot = self.store.env_snapshot_for_artifact(
                        artifact["artifact_id"], str(version["version_id"])
                    )
                    if snapshot and snapshot.get("snapshot_id"):
                        env_by_id[str(snapshot["snapshot_id"])] = _sanitize(snapshot)
                versions.append(record)
            available_versions = [item for item in versions if item.get("available")]
            if not available_versions:
                excluded.append(
                    {
                        "artifact_id": str(artifact.get("artifact_id") or ""),
                        "reason": "no_importable_version",
                    }
                )
                continue
            latest_version_id = artifact.get("latest_version_id")
            if not any(
                item.get("version_id") == latest_version_id
                for item in available_versions
            ):
                latest_version_id = available_versions[-1].get("version_id")
            artifacts.append(
                {
                    key: _sanitize(artifact.get(key))
                    for key in (
                        "artifact_id",
                        "content_type",
                        "is_user_upload",
                        "priority",
                        "created_at",
                    )
                }
                | {
                    "filename": filename,
                    "latest_version_id": latest_version_id,
                    "versions": versions,
                }
            )
        return (
            files,
            {"artifacts": artifacts, "excluded": excluded},
            [env_by_id[key] for key in sorted(env_by_id)],
        )

    def _export_lineage(self, artifacts: Mapping[str, Any]) -> list[dict[str, Any]]:
        version_ids = {
            str(version.get("version_id"))
            for artifact in artifacts.get("artifacts") or []
            for version in artifact.get("versions") or []
            if version.get("available") and version.get("version_id")
        }
        edges = []
        for source in sorted(version_ids):
            for target in self.store.lineage_edges_for(source, "down"):
                if target in version_ids:
                    producing = self.store.producing_cell_for_version(target) or {}
                    edges.append(
                        {
                            "input_version_id": source,
                            "output_version_id": target,
                            "producing_cell_id": producing.get("producing_cell_id"),
                        }
                    )
        edges.sort(
            key=lambda item: (item["input_version_id"], item["output_version_id"])
        )
        return edges

    def _export_completion_deliveries(
        self,
        root_frame_id: str,
        *,
        messages: list[dict[str, Any]],
        artifacts: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        """Project the validated delivery ledger without internal retry keys.

        Artifact export may intentionally omit a secret, missing, or oversized
        snapshot.  A completion message cannot travel while the exact bytes it
        claims are omitted, so that case fails closed instead of exporting an
        orphaned success link.
        """

        rows = self.store.completion_deliveries_for_session(
            root_frame_id,
            limit=_RECORD_LIMITS["completion_deliveries"] + 1,
        )
        self._bounded_records("completion_deliveries", rows)
        message_by_id = {
            str(message.get("message_id") or ""): message
            for message in messages
            if message.get("message_id")
        }
        available = {
            (
                str(artifact.get("artifact_id") or ""),
                str(version.get("version_id") or ""),
            )
            for artifact in artifacts.get("artifacts") or []
            for version in artifact.get("versions") or []
            if version.get("available")
        }
        output: list[dict[str, Any]] = []
        delivered_messages: set[str] = set()
        relation_count = 0
        verification_bytes = 0
        for row in rows:
            message_id = str(row.get("message_id") or "")
            message = message_by_id.get(message_id)
            if message is None:
                raise SessionPackageError(
                    "completion delivery message is missing from the package"
                )
            delivered_messages.add(message_id)
            manifest = row.get("manifest")
            if not isinstance(manifest, Mapping):
                raise SessionPackageError("completion delivery manifest is invalid")
            manifest_artifacts = manifest.get("artifacts")
            if not isinstance(manifest_artifacts, list):
                raise SessionPackageError("completion delivery manifest is invalid")
            relation_count += len(manifest_artifacts)
            if relation_count > _RECORD_LIMITS["completion_delivery_artifacts"]:
                raise SessionPackageError(
                    "session has too many completion delivery Artifact relations "
                    "to package safely"
                )
            projected_manifest = _sanitize(dict(manifest))
            try:
                projected_manifest_sha256 = delivery_json_sha256(projected_manifest)
            except ValueError as error:
                raise SessionPackageError(
                    "completion delivery manifest is invalid"
                ) from error
            if projected_manifest_sha256 != row.get("manifest_sha256"):
                raise SessionPackageError(
                    "completion delivery manifest changed during safe projection"
                )
            content = message.get("content")
            metadata = message.get("metadata")
            envelope = (
                metadata.get("completion_delivery")
                if isinstance(metadata, Mapping)
                else None
            )
            if (
                message.get("role") != "assistant"
                or message.get("branch_id") != row.get("branch_id")
                or message.get("created_at") != row.get("created_at")
                or not isinstance(content, str)
                or hashlib.sha256(content.encode("utf-8")).hexdigest()
                != row.get("content_sha256")
                or not isinstance(envelope, Mapping)
                or envelope.get("delivery_id") != row.get("delivery_id")
                or envelope.get("manifest_sha256") != row.get("manifest_sha256")
                or envelope.get("status") != row.get("status")
                or (
                    row.get("status") == "published"
                    and envelope.get("published_at") != row.get("published_at")
                )
            ):
                raise SessionPackageError(
                    "completion delivery changed during message projection"
                )
            for entry in manifest_artifacts:
                if not isinstance(entry, Mapping):
                    raise SessionPackageError(
                        "completion delivery Artifact entry is invalid"
                    )
                size_bytes = entry.get("size_bytes")
                if (
                    isinstance(size_bytes, bool)
                    or not isinstance(size_bytes, int)
                    or size_bytes < 0
                ):
                    raise SessionPackageError(
                        "completion delivery Artifact byte size is invalid"
                    )
                # Import verifies each snapshot while rebuilding the manifest
                # and again inside the atomic bind to close the scheduling gap.
                verification_bytes += size_bytes * 2
                if verification_bytes > _MAX_COMPLETION_DELIVERY_VERIFY_BYTES:
                    raise SessionPackageError(
                        "completion delivery verification work exceeds its limit"
                    )
                identity = (
                    str(entry.get("artifact_id") or ""),
                    str(entry.get("version_id") or ""),
                )
                if identity not in available:
                    raise SessionPackageError(
                        "completion delivery references an excluded Artifact version"
                    )
            output.append(
                {
                    key: _sanitize(row.get(key))
                    for key in (
                        "delivery_id",
                        "message_id",
                        "branch_id",
                        "frame_id",
                        "status",
                        "created_at",
                        "published_at",
                        "manifest_sha256",
                        "content_sha256",
                    )
                }
                | {"manifest": projected_manifest}
            )
        for message_id, message in message_by_id.items():
            metadata = message.get("metadata")
            if (
                isinstance(metadata, Mapping)
                and "completion_delivery" in metadata
                and message_id not in delivered_messages
            ):
                raise SessionPackageError(
                    "completion delivery message changed during ledger projection"
                )
        return output

    # ------------------------------------------------------------------ import
    def import_bytes(self, data: bytes) -> dict[str, Any]:
        """Import untrusted bytes under one stable validation error contract."""

        if not self._import_lock.acquire(blocking=False):
            raise SessionPackageError("another Session package import is in progress")
        try:
            try:
                return self._import_bytes(data)
            except SessionPackageError:
                raise
            except (
                AttributeError,
                KeyError,
                OverflowError,
                TypeError,
                ValueError,
                sqlite3.IntegrityError,
            ) as error:
                raise SessionPackageError(
                    "session package records are inconsistent"
                ) from error
        finally:
            self._import_lock.release()

    def _preflight(self, data: bytes) -> tuple[
        dict[str, bytes],
        dict[str, Any],
        dict[str, dict[str, Any]],
        list[dict[str, Any]] | None,
    ]:
        """Everything an import checks before it writes anything.

        The one validator: `import_bytes` runs it, and `import_refusal` runs
        it for `openai4s verify-package`, so a package the verifier passes is
        one the importer admits.
        """

        files, manifest = self._read_untrusted(data)
        for name, payload in files.items():
            if name != "manifest.json" and self._contains_secret_bytes(payload):
                raise SessionPackageError(
                    f"session package contains secret material: {name}"
                )
        documents = {
            name: self._load_json(files[name], name) for name in _REQUIRED_JSON
        }
        for name, document in documents.items():
            _assert_secret_free(document, path=name)
        self._validate_documents(documents, files)
        activity_steps = self._read_activity_steps(
            files, str(documents["session.json"]["source"]["root_frame_id"])
        )
        return files, manifest, documents, activity_steps

    def _import_bytes(self, data: bytes) -> dict[str, Any]:
        self._injection_flags = 0
        files, manifest, documents, activity_steps = self._preflight(data)
        package_sha256 = _sha256(data)
        new_project_id: str | None = None
        import_root: Path | None = None
        active_workspace: Path | None = None
        imported_env_ids: set[str] = set()
        created_tree_ids: set[str] = set()
        created_blob_ids: set[str] = set()
        try:
            session = documents["session.json"]
            source = session["source"]
            project_id = f"proj_import_{uuid.uuid4().hex}"
            while self.store.get_project(project_id) is not None:
                project_id = f"proj_import_{uuid.uuid4().hex}"
            provisional_quarantine = _canonical_json(
                {
                    "state": "quarantined",
                    "reason": "session_package_import_in_progress",
                    "package_sha256": package_sha256,
                    "schema_version": PACKAGE_SCHEMA_VERSION,
                    "injection_flags": 0,
                }
            ).decode("utf-8")
            created = self.store.create_quarantined_import_session(
                project_id=project_id,
                quarantine_value=provisional_quarantine,
            )
            new_project_id = str(created["project_id"])
            new_root = str(created["root_frame_id"])
            # Only after the root and its quarantine exist atomically may
            # package-authored display metadata become visible.
            self.store.update_project(
                new_project_id,
                name=(
                    "Imported: "
                    + _safe_text(session.get("project", {}).get("name") or "research")
                ),
                description=(
                    "Imported OpenAI4S Session package " "(view-only until recovery)"
                ),
                context="",
            )
            # The sender's Agent Context is untrusted prompt text: it is kept as
            # a project note the recipient can read and copy, never applied.
            original_context = _safe_text(
                session.get("project", {}).get("context") or ""
            ).strip()
            if original_context:
                self.store.add_note(
                    project_id=new_project_id,
                    title="Agent Context from the package (not applied)",
                    content=original_context[:20000],
                )
            # M-66: a session's visible title is its name, else its generated
            # title (`task_summary`). The fixed "Imported session" fallback
            # for an unnamed source replaced that title on every import.
            source_summary = _safe_text(
                session.get("frame", {}).get("task_summary") or ""
            )
            self.store.update_frame(
                new_root,
                name=_safe_text(
                    session.get("frame", {}).get("name")
                    or source_summary
                    or "Imported session"
                ),
                model=session.get("frame", {}).get("model"),
                task_summary=source_summary or "Imported scientific Session",
                runtime_env=session.get("frame", {}).get("runtime_env"),
                status="done",
                # H-89: an import is not a turn that ended here; stamping it
                # would list every imported session as finished and unread.
                ended_at=None,
            )
            import_root = self.data_dir / "session-imports" / new_root
            _mkdir_durable(import_root, exist_ok=False)

            source_root = str(source["root_frame_id"])
            source_project = str(source["project_id"])
            background_branches, snapshots = self._placed_background_cells(documents)
            source_branches = list(snapshots.get("branches") or [])
            source_branch_ids = {str(item.get("branch_id")) for item in source_branches}
            source_branch_ids.add(source_root)
            branch_map = {
                branch_id: (
                    new_root
                    if branch_id == source_root
                    else f"br-{uuid.uuid4().hex[:16]}"
                )
                for branch_id in sorted(source_branch_ids)
            }
            source_active = str(source.get("active_branch_id") or source_root)
            active_branch = branch_map[source_active]
            active_workspace = (
                Path(self._workspace(new_root, active_branch)).expanduser().resolve()
            )
            active_workspace.mkdir(parents=True, exist_ok=True)
            if any(active_workspace.iterdir()):
                raise SessionPackageError(
                    "new import workspace is unexpectedly non-empty"
                )

            package_deliveries = (
                documents["artifacts.json"].get("completion_deliveries") or []
            )
            message_map, imported_message_content = self._import_messages(
                new_root,
                session.get("messages") or [],
                source_root=source_root,
                branch_map=branch_map,
                delivery_message_ids={
                    str(item.get("message_id") or "") for item in package_deliveries
                },
            )
            group_map, action_map, turn_map = self._import_ledger(
                new_root,
                branch_map,
                documents["ledger.json"],
            )
            generation_map = self._import_generations(
                new_root,
                branch_map,
                documents["environment.json"].get("generations") or [],
            )
            cell_map, revision_map = self._import_cells(
                new_root,
                new_project_id,
                documents["notebook.json"].get("cells") or [],
                generation_map=generation_map,
                branch_map=branch_map,
                background_branches=background_branches,
            )
            self._import_attempts(
                documents["ledger.json"].get("execution_attempts") or [],
                group_map=group_map,
                cell_map=cell_map,
                revision_map=revision_map,
                generation_map=generation_map,
            )
            env_map = self._import_environment_snapshots(
                documents["environment.json"].get("artifact_environment_snapshots")
                or [],
                generation_map=generation_map,
            )
            imported_env_ids.update(env_map.values())
            artifact_map, version_map, live_artifacts = self._import_artifacts(
                new_root,
                new_project_id,
                documents["artifacts.json"],
                files,
                import_root=import_root,
                active_workspace=active_workspace,
                cell_map=cell_map,
                env_map=env_map,
            )
            self._import_completion_deliveries(
                new_root,
                new_project_id,
                package_deliveries,
                source_root=source_root,
                branch_map=branch_map,
                message_map=message_map,
                imported_message_content=imported_message_content,
                version_map=version_map,
            )
            self._import_lineage(
                documents["lineage.json"],
                version_map=version_map,
                cell_map=cell_map,
                new_root=new_root,
            )
            workspace_projection = snapshots.get("workspace") or {}
            package_tree_ids = {
                str(value)
                for value in (workspace_projection.get("tree_map") or {}).values()
            }
            package_blob_ids = self._workspace_blob_ids(workspace_projection, files)
            preexisting_trees = {
                tree_id
                for tree_id in package_tree_ids
                if (self.cas.trees_dir / f"{tree_id}.json").is_file()
            }
            preexisting_blobs = {
                blob_id
                for blob_id in package_blob_ids
                if (self.cas.blobs_dir / blob_id).is_file()
            }
            created_tree_ids.update(package_tree_ids - preexisting_trees)
            created_blob_ids.update(package_blob_ids - preexisting_blobs)
            tree_map = self._import_workspace(snapshots, files)
            checkpoint_map = self._import_snapshots(
                new_root,
                source_root=source_root,
                source_project=source_project,
                new_project=new_project_id,
                snapshots=snapshots,
                branch_map=branch_map,
                tree_map=tree_map,
                artifact_map=artifact_map,
                version_map=version_map,
                generation_map=generation_map,
                cell_map=cell_map,
                message_map=message_map,
                revision_map=revision_map,
            )
            imported_auto_mode = documents["review.json"].get("auto_mode")
            if imported_auto_mode is not None:
                auto_importer = getattr(
                    self.store, "import_quarantined_auto_mode_projection", None
                )
                if not callable(auto_importer):
                    # Presence of new durable history without its owning
                    # repository is not an old-v1 compatibility case. Dropping
                    # it would turn a package claim into unaudited prose.
                    raise SessionPackageError(
                        "Auto Mode history cannot be imported by this installation"
                    )
                quarantined_auto_mode = {
                    **dict(imported_auto_mode),
                    "trust_state": "quarantined_import",
                    "effective_selection": dict(EFFECTIVE_AUTO_MODE_OFF),
                }
                auto_importer(
                    quarantined_auto_mode,
                    root_frame_id=new_root,
                    project_id=new_project_id,
                    branch_id_map=branch_map,
                    turn_id_map=turn_map,
                    artifact_id_map=artifact_map,
                    version_id_map=version_map,
                    cell_id_map=cell_map,
                    action_group_id_map=group_map,
                    action_id_map=action_map,
                    resume_execution=False,
                )
            self._import_policies(
                new_root,
                new_project_id,
                documents["permissions.json"],
                documents["capabilities.json"],
            )
            if activity_steps is not None:
                self._import_activity_steps(
                    new_root,
                    activity_steps,
                    {**cell_map, **artifact_map, **version_map},
                )
            self._import_plans_review_memory(
                new_root,
                new_project_id,
                plans=documents["plans.json"],
                review=documents["review.json"],
                memories=documents["memory.json"],
                artifact_map=artifact_map,
                activity_restored=activity_steps is not None,
            )
            self._import_operations_and_recovery(
                new_root,
                snapshots=snapshots,
                branch_map=branch_map,
                checkpoint_map=checkpoint_map,
                generation_map=generation_map,
            )

            active_checkpoint = self._source_branch_head(
                source_active, source_branches, checkpoint_map
            )
            if active_branch != new_root and active_checkpoint:
                self.store.activate_session_branch_checkpoint(
                    root_frame_id=new_root,
                    branch_id=active_branch,
                    checkpoint_id=active_checkpoint,
                    expected_current_branch_id=new_root,
                    # ``_import_policies`` has written those of the package.
                    restore_settings=False,
                )
            if any(active_workspace.iterdir()):
                raise SessionPackageError(
                    "new import workspace is unexpectedly non-empty"
                )
            source_current_tree = workspace_projection.get("active_source_tree_id")
            current_tree = tree_map.get(str(source_current_tree or ""))
            if not current_tree:
                raise SessionPackageError("active workspace tree could not be remapped")
            restored = self.cas.restore(current_tree, active_workspace)
            if not restored.get("applied"):
                raise SessionPackageError("imported workspace could not be restored")
            self._materialize_live_artifacts(active_workspace, live_artifacts)

            marker = self.store.create_kernel_generation(
                root_frame_id=new_root,
                branch_id=active_branch,
                language="python",
                environment={
                    "imported": True,
                    "source_schema_version": PACKAGE_SCHEMA_VERSION,
                },
                bootstrap={
                    "view_only": True,
                    "explicit_recovery_required": True,
                    "trust_state": "quarantined",
                },
                owner_instance_id=None,
                state="starting",
            )
            self.store.finish_kernel_generation(
                marker["generation_id"],
                state="released",
                reason="session_package_import_view_only",
            )

            import_group = self.store.append_action_group(
                root_frame_id=new_root,
                branch_id=active_branch,
                turn_id=f"import-{uuid.uuid4().hex[:16]}",
                kind="session_import",
                assistant_content="Imported scientific Session package",
            )
            self.store.append_action_event(
                group_id=import_group["group_id"],
                type="session_imported",
                result={
                    "schema_version": PACKAGE_SCHEMA_VERSION,
                    "view_only": True,
                    "explicit_recovery_required": True,
                    "trust_state": "quarantined",
                },
                side_effect_class="metadata_write",
                resource_keys=[f"session:{new_root}"],
            )
            self.store.set_setting(
                session_import_quarantine_key(new_root),
                _canonical_json(
                    {
                        "state": "quarantined",
                        "reason": "untrusted_session_package",
                        "package_sha256": package_sha256,
                        "schema_version": PACKAGE_SCHEMA_VERSION,
                        "injection_flags": self._injection_flags,
                    }
                ).decode("utf-8"),
            )
            return {
                "ok": True,
                "project_id": new_project_id,
                "root_frame_id": new_root,
                "active_branch_id": active_branch,
                "package_sha256": package_sha256,
                "schema_version": manifest["schema_version"],
                "kernel_state": "ended",
                "view_only": True,
                "explicit_recovery_required": True,
                "trust_state": "quarantined",
                "identity_remap": {
                    "actions": len(action_map),
                    "artifacts": len(artifact_map),
                    "versions": len(version_map),
                    "cells": len(cell_map),
                    "checkpoints": len(checkpoint_map),
                },
            }
        except Exception as error:
            cleanup_errors: list[str] = []
            if new_project_id is not None:
                try:
                    self.store.delete_project(new_project_id)
                except Exception as cleanup_error:  # noqa: BLE001
                    cleanup_errors.append(f"database: {cleanup_error}")
            if imported_env_ids:
                try:
                    self.store.delete_env_snapshots_if_unreferenced(imported_env_ids)
                except Exception as cleanup_error:  # noqa: BLE001
                    cleanup_errors.append(f"environment snapshots: {cleanup_error}")
            if import_root is not None:
                try:
                    self._remove_private_import_root(import_root)
                except OSError as cleanup_error:
                    cleanup_errors.append(f"import staging: {cleanup_error}")
            if active_workspace is not None:
                try:
                    self._remove_private_workspace(active_workspace)
                except OSError as cleanup_error:
                    cleanup_errors.append(f"workspace: {cleanup_error}")
            try:
                self._release_import_cas(created_tree_ids, created_blob_ids)
            except Exception as cleanup_error:  # noqa: BLE001
                cleanup_errors.append(f"workspace CAS: {cleanup_error}")
            if cleanup_errors:
                raise SessionPackageError(
                    "session import failed and cleanup was incomplete: "
                    + "; ".join(cleanup_errors)
                ) from error
            raise

    def _read_untrusted(self, data: bytes) -> tuple[dict[str, bytes], dict[str, Any]]:
        if not isinstance(data, bytes):
            raise TypeError("session package must be bytes")
        if not data or len(data) > MAX_ARCHIVE_BYTES:
            raise SessionPackageError("session package archive size is invalid")
        try:
            archive = zipfile.ZipFile(io.BytesIO(data), "r")
        except (OSError, zipfile.BadZipFile) as error:
            raise SessionPackageError("session package is not a valid ZIP") from error
        files: dict[str, bytes] = {}
        seen_casefold: set[str] = set()
        with archive:
            try:
                infos = archive.infolist()
            except (OSError, RuntimeError, zipfile.BadZipFile) as error:
                raise SessionPackageError(
                    "session package ZIP directory is corrupt"
                ) from error
            if not infos or len(infos) > MAX_ENTRIES:
                raise SessionPackageError("session package entry count is invalid")
            total = 0
            for info in infos:
                name = _safe_relative(info.filename)
                folded = unicodedata.normalize("NFKC", name).casefold()
                if name in files or folded in seen_casefold:
                    raise SessionPackageError(f"duplicate ZIP entry: {name}")
                seen_casefold.add(folded)
                mode = (info.external_attr >> 16) & 0o170000
                if info.is_dir() or mode == stat.S_IFLNK:
                    raise SessionPackageError("directories and symlinks are forbidden")
                if info.flag_bits & 0x1:
                    raise SessionPackageError("encrypted ZIP entries are forbidden")
                if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise SessionPackageError("unsupported ZIP compression method")
                if info.file_size < 0 or info.file_size > MAX_ENTRY_BYTES:
                    raise SessionPackageError(f"ZIP entry is too large: {name}")
                if info.compress_size < 0 or (
                    info.file_size > 0
                    and (
                        info.compress_size == 0
                        or info.file_size / max(1, info.compress_size)
                        > MAX_COMPRESSION_RATIO
                    )
                ):
                    raise SessionPackageError(
                        f"ZIP entry compression ratio is unsafe: {name}"
                    )
                total += int(info.file_size)
                if total > MAX_UNCOMPRESSED_BYTES:
                    raise SessionPackageError(
                        "session package expands beyond its limit"
                    )
                try:
                    payload = archive.read(info)
                except (
                    EOFError,
                    NotImplementedError,
                    OSError,
                    RuntimeError,
                    zipfile.BadZipFile,
                    zlib.error,
                ) as error:
                    raise SessionPackageError(
                        f"session package ZIP entry is corrupt: {name}"
                    ) from error
                if len(payload) != info.file_size:
                    raise SessionPackageError(f"ZIP entry size mismatch: {name}")
                files[name] = payload
        try:
            manifest = self._load_json(files["manifest.json"], "manifest.json")
        except KeyError as error:
            raise SessionPackageError("session package manifest is missing") from error
        if manifest.get("format") != PACKAGE_FORMAT:
            raise SessionPackageError("unsupported session package format")
        if manifest.get("schema_version") != PACKAGE_SCHEMA_VERSION:
            raise SessionPackageError("unsupported session package schema version")
        body = {
            "format": manifest.get("format"),
            "schema_version": manifest.get("schema_version"),
            "files": manifest.get("files"),
        }
        if manifest.get("manifest_sha256") != _sha256(_canonical_json(body)):
            raise SessionPackageError("session package manifest checksum mismatch")
        listed: set[str] = set()
        for record in manifest.get("files") or []:
            if not isinstance(record, Mapping):
                raise SessionPackageError("manifest file record is invalid")
            name = _safe_relative(str(record.get("path") or ""))
            if name == "manifest.json" or name in listed:
                raise SessionPackageError("manifest contains a duplicate file")
            listed.add(name)
            payload = files.get(name)
            if payload is None:
                raise SessionPackageError(f"manifest file is missing: {name}")
            if record.get("size") != len(payload) or record.get("sha256") != _sha256(
                payload
            ):
                raise SessionPackageError(f"manifest hash mismatch: {name}")
        if set(files) != listed | {"manifest.json"}:
            raise SessionPackageError("session package contains unlisted files")
        missing = set(_REQUIRED_JSON) - listed
        if missing:
            raise SessionPackageError(
                "session package is incomplete: " + ", ".join(sorted(missing))
            )
        return files, manifest

    @staticmethod
    def _load_json(data: bytes, name: str) -> dict[str, Any]:
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, TypeError) as error:
            raise SessionPackageError(f"invalid JSON document: {name}") from error
        if not isinstance(value, dict):
            raise SessionPackageError(f"JSON document must be an object: {name}")
        return value

    def _validate_documents(
        self, documents: Mapping[str, dict[str, Any]], files: Mapping[str, bytes]
    ) -> None:
        def records(
            document_name: str,
            key: str,
            limit_name: str,
        ) -> list[Mapping[str, Any]]:
            value = documents[document_name].get(key)
            if not isinstance(value, list):
                raise SessionPackageError(f"{document_name}.{key} must be a list")
            self._bounded_records(limit_name, value)
            if any(not isinstance(item, Mapping) for item in value):
                raise SessionPackageError(
                    f"{document_name}.{key} contains an invalid record"
                )
            return value

        def identities(
            values: list[Mapping[str, Any]], field: str, label: str
        ) -> tuple[set[str], dict[str, Mapping[str, Any]]]:
            found: set[str] = set()
            indexed: dict[str, Mapping[str, Any]] = {}
            for item in values:
                raw = item.get(field)
                if not isinstance(raw, str) or not raw or len(raw) > 512:
                    raise SessionPackageError(f"{label} identity is missing or invalid")
                if raw in found:
                    raise SessionPackageError(f"duplicate {label} identity")
                found.add(raw)
                indexed[raw] = item
            return found, indexed

        def reference(value: Any, allowed: set[str], label: str) -> None:
            if value in (None, ""):
                return
            if not isinstance(value, str) or value not in allowed:
                raise SessionPackageError(f"{label} references an unknown identity")

        def required_reference(value: Any, allowed: set[str], label: str) -> None:
            if not isinstance(value, str) or not value:
                raise SessionPackageError(f"{label} identity is missing")
            reference(value, allowed, label)

        def producing_cell(record: Any, label: str) -> None:
            """A packaged Cell, or a background task that never was one.

            Packages written before background tasks were recorded as Cells
            name the task (``exec-...``) as a version's producer. That is a
            file made outside any Cell, not a corrupt reference: it is imported
            with no producing Cell. Any other unknown id is still refused.
            """

            value = record.get("producing_cell_id")
            if (
                isinstance(value, str)
                and value not in cell_ids
                and _BACKGROUND_PRODUCER.fullmatch(value)
            ):
                record["producing_cell_id"] = None
                return
            reference(value, cell_ids, label)

        session = documents["session.json"]
        if session.get("schema_version") != PACKAGE_SCHEMA_VERSION:
            raise SessionPackageError("session document schema version mismatch")
        source = session.get("source")
        if (
            not isinstance(source, Mapping)
            or not isinstance(source.get("project_id"), str)
            or not isinstance(source.get("root_frame_id"), str)
            or not source.get("project_id")
            or not source.get("root_frame_id")
        ):
            raise SessionPackageError("session source identity is missing")
        source_root = str(source["root_frame_id"])
        source_project = str(source["project_id"])
        documents["review.json"].setdefault("activity_steps", [])
        documents["review.json"].setdefault("settings", {})
        # Optional inside schema v1: packages predating Stage 2 carry no Auto
        # Mode history and remain valid without manufacturing any run.
        documents["review.json"].setdefault("auto_mode", None)
        documents["snapshots.json"].setdefault("checkpoint_states", [])
        # Optional within schema v1: packages created before trusted completion
        # delivery have neither these records nor delivery-bearing messages.
        documents["artifacts.json"].setdefault("completion_deliveries", [])

        messages = records("session.json", "messages", "messages")
        groups = records("ledger.json", "groups", "groups")
        attempts = records("ledger.json", "execution_attempts", "execution_attempts")
        cells = records("notebook.json", "cells", "cells")
        branches = records("snapshots.json", "branches", "branches")
        checkpoints = records("snapshots.json", "checkpoints", "checkpoints")
        checkpoint_states = records(
            "snapshots.json", "checkpoint_states", "checkpoint_states"
        )
        operations = records("snapshots.json", "operations", "operations")
        recovery = records("snapshots.json", "recovery_journal", "recovery_journal")
        artifacts = records("artifacts.json", "artifacts", "artifacts")
        deliveries = records(
            "artifacts.json",
            "completion_deliveries",
            "completion_deliveries",
        )
        generations = records("environment.json", "generations", "generations")
        env_snapshots = records(
            "environment.json",
            "artifact_environment_snapshots",
            "environment_snapshots",
        )
        lineage = records("lineage.json", "edges", "lineage_edges")
        plans = records("plans.json", "plans", "plans")
        annotations = records("review.json", "annotations", "annotations")
        review_steps = records("review.json", "activity_steps", "review_steps")
        records("memory.json", "memories", "memories")
        capability_states = records("capabilities.json", "states", "capability_states")
        permission_project = records("permissions.json", "project", "permission_rules")
        permission_conversation = records(
            "permissions.json", "conversation", "permission_rules"
        )
        if (
            len(permission_project) + len(permission_conversation)
            > _RECORD_LIMITS["permission_rules"]
        ):
            raise SessionPackageError("session package has too many permission rules")

        message_ids, message_by_id = identities(messages, "message_id", "message")
        _delivery_ids, _ = identities(deliveries, "delivery_id", "completion delivery")
        group_ids, _ = identities(groups, "group_id", "action group")
        cell_ids, _ = identities(cells, "producing_cell_id", "cell")
        branch_ids, branch_by_id = identities(branches, "branch_id", "branch")
        checkpoint_ids, checkpoint_by_id = identities(
            checkpoints, "checkpoint_id", "checkpoint"
        )
        generation_ids, _ = identities(
            generations, "generation_id", "kernel generation"
        )
        env_ids, _ = identities(env_snapshots, "snapshot_id", "environment snapshot")

        if source_root not in branch_ids:
            raise SessionPackageError("root session branch metadata is missing")
        active_branch = source.get("active_branch_id") or source_root
        if not isinstance(active_branch, str) or active_branch not in branch_ids:
            raise SessionPackageError("active session branch is invalid")
        if branch_by_id[active_branch].get("deleted_at") is not None:
            raise SessionPackageError("active session branch is deleted")

        # Schema-v1 packages created before branch-aware conversations omitted
        # ``branch_id`` and therefore belong to the source root.  New packages
        # preserve the owning branch and must not be allowed to reference a
        # branch outside the imported DAG.
        for message in messages:
            source_branch = message.get("branch_id", source_root)
            required_reference(source_branch, branch_ids, "message")

        seen_revisions: set[int] = set()
        for cell in cells:
            try:
                revision = int(cell.get("state_revision") or cell.get("cell_index"))
            except (TypeError, ValueError):
                raise SessionPackageError("cell state revision is invalid") from None
            if revision < 1 or revision in seen_revisions:
                raise SessionPackageError(
                    "cell state revisions must be unique and positive"
                )
            seen_revisions.add(revision)
            if str(cell.get("language") or "python").lower() not in {"python", "r"}:
                raise SessionPackageError("cell language is invalid")
            reference(cell.get("branch_id"), branch_ids, "cell branch")
            generation_id = cell.get("generation_id")
            if generation_id not in (None, "") and (
                not isinstance(generation_id, str)
                or generation_id not in generation_ids
            ):
                # Schema-v1 exporters predating portable child generations
                # could leave this stamp dangling.  Clear it during the v1
                # migration instead of either rejecting a formerly valid
                # archive or treating the foreign string as a local identity.
                cell["generation_id"] = None

        for snapshot in env_snapshots:
            generation_id = snapshot.get("generation_id")
            if generation_id not in (None, "") and (
                not isinstance(generation_id, str)
                or generation_id not in generation_ids
            ):
                snapshot["generation_id"] = None
                snapshot["generation_confidence"] = None
                snapshot["provenance"] = "legacy_unresolved_generation_removed"

        seen_event_ids: set[str] = set()
        for group in groups:
            required_reference(group.get("branch_id"), branch_ids, "action group")
            if group.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError("action group belongs to another Session")
            assistant_message = group.get("assistant_message")
            if assistant_message is not None and not isinstance(
                assistant_message, Mapping
            ):
                raise SessionPackageError("action group assistant message is invalid")
            usage = group.get("usage")
            if usage is not None and not isinstance(usage, Mapping):
                raise SessionPackageError("action group usage is invalid")
            events = group.get("events")
            if not isinstance(events, list) or any(
                not isinstance(event, Mapping) for event in events
            ):
                raise SessionPackageError("action group events are invalid")
            sequences: set[int] = set()
            for event in events:
                event_id = event.get("event_id")
                if event_id not in (None, ""):
                    if not isinstance(event_id, str) or event_id in seen_event_ids:
                        raise SessionPackageError(
                            "duplicate or invalid action event identity"
                        )
                    seen_event_ids.add(event_id)
                try:
                    sequence = int(event.get("sequence") or 0)
                except (TypeError, ValueError):
                    raise SessionPackageError(
                        "action event sequence is invalid"
                    ) from None
                if sequence < 0 or sequence in sequences:
                    raise SessionPackageError("action event sequence is duplicated")
                sequences.add(sequence)

        attempt_ids, _ = identities(attempts, "attempt_id", "execution attempt")
        del attempt_ids
        for attempt in attempts:
            required_reference(attempt.get("group_id"), group_ids, "execution attempt")
            # An attempt names the Cell it was allocated for whether or not
            # that Cell ever recorded a row: one that ended before it ran (R
            # was not installed, the daemon restarted) has none, and
            # `_import_attempts` skips it. Only an attempt that says its Cell
            # ran must find that Cell in the Notebook.
            attempt_cell = attempt.get("producing_cell_id")
            if not isinstance(attempt_cell, str) or not attempt_cell:
                raise SessionPackageError("execution attempt identity is missing")
            if (
                str(attempt.get("terminal_state") or "")
                not in _ATTEMPT_STATES_WITHOUT_A_CELL
            ):
                reference(attempt_cell, cell_ids, "execution attempt")
            reference(
                attempt.get("replayed_from_cell_id"), cell_ids, "execution attempt"
            )
            reference(attempt.get("generation_id"), generation_ids, "execution attempt")

        for generation in generations:
            required_reference(
                generation.get("branch_id"), branch_ids, "kernel generation"
            )
            if generation.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError(
                    "kernel generation belongs to another Session"
                )

        artifact_ids, _ = identities(artifacts, "artifact_id", "artifact")
        version_ids: set[str] = set()
        available_version_by_id: dict[str, tuple[str, Mapping[str, Any]]] = {}
        version_count = 0
        artifact_names: set[str] = set()
        for artifact in artifacts:
            filename = _safe_artifact_filename(artifact.get("filename"))
            folded = unicodedata.normalize("NFKC", filename).casefold()
            if folded in artifact_names:
                raise SessionPackageError("artifact filenames collide")
            artifact_names.add(folded)
            versions = artifact.get("versions")
            if not isinstance(versions, list) or any(
                not isinstance(version, Mapping) for version in versions
            ):
                raise SessionPackageError("artifact versions are invalid")
            version_count += len(versions)
            if version_count > _RECORD_LIMITS["artifact_versions"]:
                raise SessionPackageError(
                    "session package has too many artifact versions"
                )
            local_versions: set[str] = set()
            available_versions: set[str] = set()
            available_count = 0
            for version in versions:
                version_id = version.get("version_id")
                if (
                    not isinstance(version_id, str)
                    or not version_id
                    or len(version_id) > 512
                    or version_id in version_ids
                ):
                    raise SessionPackageError(
                        "duplicate or invalid artifact version identity"
                    )
                version_ids.add(version_id)
                local_versions.add(version_id)
                if _safe_artifact_filename(version.get("filename")) != filename:
                    raise SessionPackageError(
                        "artifact version filename is inconsistent"
                    )
                producing_cell(version, "artifact version")
                reference(version.get("env_snapshot_id"), env_ids, "artifact version")
                digest = version.get("snapshot_sha256")
                if version.get("available"):
                    available_count += 1
                    available_versions.add(version_id)
                    if not isinstance(digest, str) or len(digest) != 64:
                        raise SessionPackageError("artifact snapshot digest is invalid")
                    payload = files.get(f"artifact-data/{digest}")
                    if payload is None or _sha256(payload) != digest:
                        raise SessionPackageError(
                            "artifact snapshot is missing or corrupt"
                        )
                    if (
                        isinstance(version.get("size_bytes"), bool)
                        or not isinstance(version.get("size_bytes"), int)
                        or version.get("size_bytes") != len(payload)
                        or version.get("checksum") != digest
                    ):
                        raise SessionPackageError(
                            "artifact snapshot byte metadata is inconsistent"
                        )
                    if self._contains_secret_bytes(payload):
                        raise SessionPackageError("artifact snapshot contains a secret")
                    available_version_by_id[version_id] = (
                        str(artifact.get("artifact_id")),
                        version,
                    )
            if available_count == 0:
                raise SessionPackageError("artifact has no importable version")
            required_reference(
                artifact.get("latest_version_id"),
                available_versions,
                "artifact latest version",
            )

        delivery_by_message: dict[str, Mapping[str, Any]] = {}
        delivery_relation_count = 0
        delivery_verification_bytes = 0
        for delivery in deliveries:
            message_id = delivery.get("message_id")
            required_reference(message_id, message_ids, "completion delivery")
            message_id = str(message_id)
            if message_id in delivery_by_message:
                raise SessionPackageError(
                    "completion delivery message is referenced more than once"
                )
            delivery_by_message[message_id] = delivery
            message = message_by_id[message_id]
            branch_id = delivery.get("branch_id")
            required_reference(branch_id, branch_ids, "completion delivery")
            if branch_id != message.get("branch_id", source_root):
                raise SessionPackageError(
                    "completion delivery message branch is inconsistent"
                )
            if delivery.get("frame_id") not in (None, source_root):
                raise SessionPackageError(
                    "completion delivery frame cannot be remapped"
                )
            if message.get("role") != "assistant":
                raise SessionPackageError(
                    "completion delivery must reference an assistant message"
                )
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                raise SessionPackageError("completion delivery message is invalid")
            content_sha256 = delivery.get("content_sha256")
            if content_sha256 != hashlib.sha256(content.encode("utf-8")).hexdigest():
                raise SessionPackageError(
                    "completion delivery message checksum mismatch"
                )
            created_at = delivery.get("created_at")
            if (
                isinstance(created_at, bool)
                or not isinstance(created_at, int)
                or created_at != message.get("created_at")
            ):
                raise SessionPackageError(
                    "completion delivery creation timestamp is inconsistent"
                )
            status = delivery.get("status")
            published_at = delivery.get("published_at")
            if status == "published":
                if (
                    isinstance(published_at, bool)
                    or not isinstance(published_at, int)
                    or published_at < created_at
                ):
                    raise SessionPackageError(
                        "published completion delivery timestamp is invalid"
                    )
            elif status == "committed":
                if published_at is not None:
                    raise SessionPackageError(
                        "committed completion delivery has a publication timestamp"
                    )
            else:
                raise SessionPackageError("completion delivery status is invalid")

            manifest = delivery.get("manifest")
            if not isinstance(manifest, Mapping):
                raise SessionPackageError("completion delivery manifest is invalid")
            try:
                observed_manifest_sha256 = delivery_json_sha256(manifest)
            except ValueError as error:
                raise SessionPackageError(
                    "completion delivery manifest is invalid"
                ) from error
            if delivery.get("manifest_sha256") != observed_manifest_sha256:
                raise SessionPackageError(
                    "completion delivery manifest checksum mismatch"
                )
            if (
                manifest.get("schema_version") != 1
                or manifest.get("root_frame_id") != source_root
                or manifest.get("project_id") != source_project
            ):
                raise SessionPackageError(
                    "completion delivery manifest scope is invalid"
                )
            entries = manifest.get("artifacts")
            if not isinstance(entries, list) or not entries:
                raise SessionPackageError(
                    "completion delivery manifest has no Artifact versions"
                )
            delivery_relation_count += len(entries)
            if (
                delivery_relation_count
                > _RECORD_LIMITS["completion_delivery_artifacts"]
            ):
                raise SessionPackageError(
                    "session package has too many completion delivery Artifact "
                    "relations"
                )
            seen_delivery_versions: set[str] = set()
            for entry in entries:
                if not isinstance(entry, Mapping):
                    raise SessionPackageError(
                        "completion delivery Artifact entry is invalid"
                    )
                version_id = entry.get("version_id")
                artifact_id = entry.get("artifact_id")
                if (
                    not isinstance(version_id, str)
                    or version_id in seen_delivery_versions
                    or version_id not in available_version_by_id
                ):
                    raise SessionPackageError(
                        "completion delivery references an unknown Artifact version"
                    )
                seen_delivery_versions.add(version_id)
                expected_artifact, version = available_version_by_id[version_id]
                if artifact_id != expected_artifact:
                    raise SessionPackageError(
                        "completion delivery Artifact identity is inconsistent"
                    )
                expected_size = version.get("size_bytes")
                expected_sha256 = version.get("snapshot_sha256")
                if (
                    isinstance(entry.get("size_bytes"), bool)
                    or not isinstance(entry.get("size_bytes"), int)
                    or entry.get("size_bytes") != expected_size
                    or entry.get("sha256") != expected_sha256
                    or entry.get("filename") != version.get("filename")
                    or entry.get("content_type")
                    != str(version.get("content_type") or "")
                    or entry.get("url") != artifact_version_url(version_id)
                ):
                    raise SessionPackageError(
                        "completion delivery Artifact bytes or URL are inconsistent"
                    )
                delivery_verification_bytes += int(expected_size) * 2
                if delivery_verification_bytes > _MAX_COMPLETION_DELIVERY_VERIFY_BYTES:
                    raise SessionPackageError(
                        "completion delivery verification work exceeds its limit"
                    )

            metadata = message.get("metadata")
            if not isinstance(metadata, Mapping):
                raise SessionPackageError(
                    "completion delivery message metadata is invalid"
                )
            envelope = metadata.get("completion_delivery")
            if (
                not isinstance(envelope, Mapping)
                or envelope.get("delivery_id") != delivery.get("delivery_id")
                or envelope.get("manifest_sha256") != delivery.get("manifest_sha256")
                or envelope.get("status") != status
                or (
                    status == "published"
                    and envelope.get("published_at") != published_at
                )
                or (status == "committed" and "published_at" in envelope)
            ):
                raise SessionPackageError(
                    "completion delivery message relation is inconsistent"
                )

        for message in messages:
            metadata = message.get("metadata")
            if isinstance(metadata, Mapping) and "completion_delivery" in metadata:
                message_id = str(message.get("message_id") or "")
                if message_id not in delivery_by_message:
                    raise SessionPackageError(
                        "completion delivery message is missing its ledger record"
                    )
        for edge in lineage:
            required_reference(
                edge.get("input_version_id"), version_ids, "lineage edge"
            )
            required_reference(
                edge.get("output_version_id"), version_ids, "lineage edge"
            )
            producing_cell(edge, "lineage edge")
        for plan in plans:
            reference(plan.get("artifact_id"), artifact_ids, "plan")
        for annotation in annotations:
            required_reference(
                annotation.get("artifact_id"), artifact_ids, "annotation"
            )
        review_settings = documents["review.json"].get("settings")
        if not isinstance(review_settings, Mapping):
            raise SessionPackageError("review settings snapshot is invalid")
        for step in review_steps:
            if str(step.get("kind") or "").casefold() not in {
                "review",
                "review_settings",
            }:
                raise SessionPackageError("review activity kind is invalid")
        raw_auto_mode = documents["review.json"].get("auto_mode")
        auto_event_cursors: set[int] = set()
        if raw_auto_mode is not None:
            auto_trust_state = (
                raw_auto_mode.get("trust_state", "local")
                if isinstance(raw_auto_mode, Mapping)
                else "local"
            )
            documents["review.json"]["auto_mode"] = _portable_auto_mode_projection(
                raw_auto_mode,
                trust_state=auto_trust_state,
                root_frame_id=source_root,
                branch_ids=branch_ids,
                artifact_ids=artifact_ids,
                version_ids=version_ids,
                cell_ids=cell_ids,
                action_group_ids=group_ids,
                turn_ids={
                    str(group.get("turn_id"))
                    for group in documents["ledger.json"].get("groups") or []
                    if group.get("turn_id")
                },
                action_group_scopes={
                    str(group["group_id"]): group
                    for group in documents["ledger.json"].get("groups") or []
                    if group.get("group_id")
                },
            )
            auto_event_cursors = {
                int(event["event_cursor"])
                for event in documents["review.json"]["auto_mode"]["events"]
            }

        workspace = documents["snapshots.json"].get("workspace") or {}
        if not isinstance(workspace, Mapping):
            raise SessionPackageError("workspace projection is invalid")
        if workspace.get("active_branch_id") != active_branch:
            raise SessionPackageError("workspace active branch does not match session")
        tree_map = workspace.get("tree_map") or {}
        if not isinstance(tree_map, Mapping):
            raise SessionPackageError("workspace tree map is invalid")
        if any(not isinstance(key, str) or not key for key in tree_map):
            raise SessionPackageError("workspace source tree identity is invalid")
        active_tree = workspace.get("active_source_tree_id")
        if not isinstance(active_tree, str) or active_tree not in tree_map:
            raise SessionPackageError("active workspace tree is unavailable")
        workspace_entry_count = 0
        for _source_id, tree_id in tree_map.items():
            if not isinstance(tree_id, str) or len(tree_id) != 64:
                raise SessionPackageError("workspace tree id is invalid")
            raw = files.get(f"workspace/trees/{tree_id}.json")
            if raw is None:
                raise SessionPackageError("workspace tree manifest is missing")
            tree = self._load_json(raw, f"workspace tree {tree_id}")
            body = {
                "version": tree.get("version"),
                "entries": tree.get("entries"),
                "skipped": tree.get("skipped"),
            }
            if (
                tree.get("tree_id") != tree_id
                or _sha256(_canonical_json(body)) != tree_id
            ):
                raise SessionPackageError("workspace tree checksum mismatch")
            seen: set[str] = set()
            entries = tree.get("entries")
            if not isinstance(entries, list):
                raise SessionPackageError("workspace tree entries are invalid")
            workspace_entry_count += len(entries)
            if workspace_entry_count > _RECORD_LIMITS["workspace_entries"]:
                raise SessionPackageError(
                    "session package has too many workspace entries"
                )
            for entry in entries:
                if not isinstance(entry, Mapping):
                    raise SessionPackageError("workspace tree entry is invalid")
                relative = _safe_relative(str(entry.get("path") or ""))
                folded = unicodedata.normalize("NFKC", relative).casefold()
                if folded in seen or _is_secret_path(relative):
                    raise SessionPackageError("unsafe workspace tree entry")
                seen.add(folded)
                digest = str(entry.get("blob") or "")
                payload = files.get(f"workspace/blobs/{digest}")
                if payload is None or _sha256(payload) != digest:
                    raise SessionPackageError("workspace blob is missing or corrupt")
                if len(payload) != int(entry.get("size") or -1):
                    raise SessionPackageError("workspace blob size mismatch")
                if self._contains_secret_bytes(payload):
                    raise SessionPackageError("workspace blob contains a secret")

        checkpoint_state_ids: set[str] = set()
        for state in checkpoint_states:
            try:
                summary = self.store.validate_checkpoint_state_import(dict(state))
            except (TypeError, ValueError) as error:
                raise SessionPackageError(
                    f"checkpoint domain state is invalid: {error}"
                ) from error
            source_checkpoint = summary.get("checkpoint_id")
            required_reference(
                source_checkpoint, checkpoint_ids, "checkpoint domain state"
            )
            if source_checkpoint in checkpoint_state_ids:
                raise SessionPackageError("duplicate checkpoint domain state identity")
            checkpoint_state_ids.add(str(source_checkpoint))
            if (
                summary.get("root_frame_id") != source_root
                or summary.get("project_id") != source_project
            ):
                raise SessionPackageError(
                    "checkpoint domain state belongs to another Session"
                )
            state_branch = summary.get("branch_id")
            required_reference(
                state_branch, branch_ids, "checkpoint domain state branch"
            )
            if (
                checkpoint_by_id[str(source_checkpoint)].get("branch_id")
                != state_branch
            ):
                raise SessionPackageError(
                    "checkpoint domain state branch is inconsistent"
                )
            reference(
                summary.get("source_checkpoint_id"),
                checkpoint_ids,
                "checkpoint domain state source",
            )
            for state_artifact_id in summary.get("artifact_ids") or []:
                required_reference(
                    state_artifact_id,
                    artifact_ids,
                    "checkpoint domain state Artifact",
                )

        for checkpoint in checkpoints:
            branch_id = checkpoint.get("branch_id")
            required_reference(branch_id, branch_ids, "checkpoint")
            if checkpoint.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError("checkpoint belongs to another Session")
            reference(
                checkpoint.get("parent_checkpoint_id"), checkpoint_ids, "checkpoint"
            )
            reference(checkpoint.get("workspace_tree_id"), set(tree_map), "checkpoint")
            checkpoint_versions = checkpoint.get("artifact_versions") or []
            if not isinstance(checkpoint_versions, list):
                raise SessionPackageError("checkpoint Artifact versions are invalid")
            for version_id in checkpoint_versions:
                reference(version_id, version_ids, "checkpoint artifact version")
            for cursor_name in (
                "action_cursor",
                "message_cursor",
                "cell_cursor",
                "auto_event_cursor",
            ):
                cursor = checkpoint.get(cursor_name)
                if cursor is not None and (
                    isinstance(cursor, bool)
                    or not isinstance(cursor, int)
                    or cursor < 0
                ):
                    raise SessionPackageError("checkpoint cursor is invalid")
            auto_cursor = checkpoint.get("auto_event_cursor")
            if auto_cursor not in (None, 0) and auto_cursor not in auto_event_cursors:
                raise SessionPackageError(
                    "checkpoint Auto Mode cursor has no event boundary"
                )
            source_kind = checkpoint.get("source_kind")
            source_id = checkpoint.get("source_id")
            if (source_kind is None) != (source_id is None):
                raise SessionPackageError("checkpoint source identity is incomplete")
            if source_kind == "cell":
                reference(source_id, cell_ids, "checkpoint source")
            elif source_kind == "message":
                reference(source_id, message_ids, "checkpoint source")
            elif source_kind is not None:
                raise SessionPackageError("checkpoint source kind is invalid")
            metadata = checkpoint.get("metadata") or {}
            if not isinstance(metadata, Mapping):
                raise SessionPackageError("checkpoint metadata is invalid")
            for field in ("reverted_to", "undo_checkpoint_id"):
                reference(metadata.get(field), checkpoint_ids, "checkpoint metadata")
            projection = metadata.get("history_projection")
            if projection is not None:
                if not isinstance(projection, Mapping):
                    raise SessionPackageError(
                        "checkpoint history projection is invalid"
                    )
                if projection.get("version") != 1:
                    raise SessionPackageError(
                        "checkpoint history projection version is invalid"
                    )
                required_reference(
                    projection.get("base_checkpoint_id"),
                    checkpoint_ids,
                    "checkpoint history projection",
                )
                if metadata.get("reverted_to") not in (
                    None,
                    projection.get("base_checkpoint_id"),
                ):
                    raise SessionPackageError(
                        "checkpoint history projection target is inconsistent"
                    )
                cursors = projection.get("resume_cursors")
                if not isinstance(cursors, Mapping):
                    raise SessionPackageError(
                        "checkpoint history resume cursors are invalid"
                    )
                for key in (
                    "action_cursor",
                    "message_cursor",
                    "cell_cursor",
                    "auto_event_cursor",
                ):
                    cursor = cursors.get(key)
                    if cursor is not None and (
                        isinstance(cursor, bool)
                        or not isinstance(cursor, int)
                        or cursor < 0
                    ):
                        raise SessionPackageError(
                            "checkpoint history resume cursor is invalid"
                        )
                resume_auto_cursor = cursors.get("auto_event_cursor")
                if (
                    resume_auto_cursor not in (None, 0)
                    and resume_auto_cursor not in auto_event_cursors
                ):
                    raise SessionPackageError(
                        "checkpoint history Auto Mode cursor has no event boundary"
                    )

        root_branch = branch_by_id[source_root]
        if root_branch.get("parent_branch_id") or root_branch.get("base_checkpoint_id"):
            raise SessionPackageError("root branch ancestry is invalid")
        for branch_id, branch in branch_by_id.items():
            if branch.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError("branch belongs to another Session")
            if branch_id == source_root:
                continue
            parent = branch.get("parent_branch_id")
            base = branch.get("base_checkpoint_id")
            required_reference(parent, branch_ids, "branch parent")
            required_reference(base, checkpoint_ids, "branch base")
            if parent == branch_id:
                raise SessionPackageError("branch graph is cyclic")
            if checkpoint_by_id[str(base)].get("branch_id") != parent:
                raise SessionPackageError("branch base does not belong to its parent")
        for branch_id in branch_ids:
            visited: set[str] = set()
            cursor = branch_id
            while cursor != source_root:
                if cursor in visited:
                    raise SessionPackageError("branch graph is cyclic")
                visited.add(cursor)
                parent = branch_by_id[cursor].get("parent_branch_id")
                if not isinstance(parent, str) or parent not in branch_ids:
                    raise SessionPackageError("branch graph is incomplete")
                cursor = parent

        checkpoints_by_branch: dict[str, set[str]] = {
            branch_id: set() for branch_id in branch_ids
        }
        for checkpoint_id, checkpoint in checkpoint_by_id.items():
            branch_id = str(checkpoint.get("branch_id") or source_root)
            checkpoints_by_branch[branch_id].add(checkpoint_id)
        for branch_id, branch in branch_by_id.items():
            head = branch.get("head_checkpoint_id")
            base = (
                branch.get("base_checkpoint_id") if branch_id != source_root else None
            )
            reference(head, checkpoint_ids, "branch head")
            if branch_id != source_root and head in (None, ""):
                raise SessionPackageError("child branch head is missing")
            cursor = head
            visited: set[str] = set()
            while cursor not in (None, base):
                if cursor in visited:
                    raise SessionPackageError("checkpoint chain is cyclic")
                visited.add(str(cursor))
                checkpoint = checkpoint_by_id[str(cursor)]
                if str(checkpoint.get("branch_id") or source_root) != branch_id:
                    raise SessionPackageError("branch head belongs to another branch")
                cursor = checkpoint.get("parent_checkpoint_id")
            if branch_id != source_root and cursor != base:
                raise SessionPackageError(
                    "child checkpoint chain misses its branch base"
                )
            if visited != checkpoints_by_branch[branch_id]:
                raise SessionPackageError("checkpoint chain is branching or incomplete")

        active_head = branch_by_id[str(active_branch)].get("head_checkpoint_id")
        if active_branch != source_root and active_head in (None, ""):
            raise SessionPackageError("active child branch has no restorable head")

        for operation in operations:
            required_reference(
                operation.get("branch_id"), branch_ids, "snapshot operation"
            )
            if operation.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError(
                    "snapshot operation belongs to another Session"
                )
            reference(
                operation.get("source_checkpoint_id"),
                checkpoint_ids,
                "snapshot operation",
            )
            reference(
                operation.get("target_checkpoint_id"),
                checkpoint_ids,
                "snapshot operation",
            )
        for item in recovery:
            required_reference(item.get("branch_id"), branch_ids, "recovery event")
            if item.get("root_frame_id") not in (None, source_root):
                raise SessionPackageError("recovery event belongs to another Session")
            reference(
                item.get("source_generation_id"), generation_ids, "recovery event"
            )
            reference(
                item.get("candidate_generation_id"),
                generation_ids,
                "recovery event",
            )

        for state in capability_states:
            scope = state.get("scope")
            scope_id = state.get("scope_id")
            if (scope, scope_id) not in {
                ("project", source_project),
                ("session", source_root),
            }:
                raise SessionPackageError("capability scope is invalid")

    def _import_messages(
        self,
        new_root: str,
        messages: list[Any],
        *,
        source_root: str,
        branch_map: Mapping[str, str],
        delivery_message_ids: set[str],
    ) -> tuple[dict[str, str], dict[str, str]]:
        mapping: dict[str, str] = {}
        imported_content: dict[str, str] = {}
        for item in sorted(messages, key=lambda value: int(value.get("seq") or 0)):
            role = str(item.get("role") or "assistant")
            if role not in {"user", "assistant"}:
                role = "assistant"
            source_branch = str(item.get("branch_id") or source_root)
            if source_branch not in branch_map:
                raise SessionPackageError("message references an unknown branch")
            before = self._injection_flags
            content = self._scan_untrusted_text(item.get("content"))
            metadata = (
                dict(item.get("metadata"))
                if isinstance(item.get("metadata"), dict)
                else None
            )
            if self._injection_flags != before:
                metadata = {**(metadata or {}), "injection_flagged": True}
            metadata = _downgrade_imported_review_metadata(metadata)
            source_id = str(item.get("message_id") or "")
            stored_content = content
            if source_id in delivery_message_ids:
                metadata = dict(metadata or {})
                metadata.pop("completion_delivery", None)
                metadata["completion_delivery_import_pending"] = True
                # A process kill before Artifact remapping may strand a partial
                # imported project.  Persist no source success URL or orphaned
                # envelope in that window; the verified bind below swaps this
                # deterministic placeholder atomically.
                stored_content = _DELIVERY_IMPORT_PENDING_CONTENT
            inserted = self.store.add_message(
                root_frame_id=new_root,
                branch_id=branch_map[source_branch],
                frame_id=new_root,
                role=role,
                content=stored_content,
                metadata=metadata,
                created_at=item.get("created_at"),
            )
            if source_id:
                mapping[source_id] = str(inserted["message_id"])
                imported_content[source_id] = content
        return mapping, imported_content

    def _import_ledger(
        self,
        new_root: str,
        branch_map: Mapping[str, str],
        ledger: Mapping[str, Any],
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        group_map: dict[str, str] = {}
        action_map: dict[str, str] = {}
        tool_map: dict[str, str] = {}
        wire_map: dict[str, str] = {}
        turn_map: dict[str, str] = {}
        groups = sorted(
            ledger.get("groups") or [],
            key=lambda item: (
                str(item.get("branch_id") or ""),
                int(item.get("ordinal") or 0),
            ),
        )
        # Allocate every identity before inserting the first row. Provider wire
        # state and assistant tool declarations may point forward to event IDs,
        # so a one-pass import would either retain colliding source IDs or break
        # the declaration/result group consumed by the ledger reducer.
        for item in groups:
            source_group = str(item.get("group_id") or "")
            group_map[source_group] = f"ag-{uuid.uuid4().hex[:16]}"
            source_turn = str(item.get("turn_id") or source_group or uuid.uuid4())
            turn_map.setdefault(source_turn, f"turn-{uuid.uuid4().hex[:16]}")
            for event in item.get("events") or []:
                for source_id, mapping, prefix in (
                    (event.get("action_id"), action_map, "action"),
                    (event.get("tool_call_id"), tool_map, "call"),
                    (event.get("wire_id"), wire_map, "wire"),
                ):
                    if source_id:
                        mapping.setdefault(
                            str(source_id), f"{prefix}-{uuid.uuid4().hex[:16]}"
                        )
        identity_map = {
            **{str(key): str(value) for key, value in branch_map.items()},
            **group_map,
            **turn_map,
            **action_map,
            **tool_map,
            **wire_map,
        }
        for item in groups:
            source_group = str(item.get("group_id") or "")
            source_branch = str(item.get("branch_id") or "")
            if source_branch not in branch_map:
                raise SessionPackageError("ledger references an unknown branch")
            source_turn = str(item.get("turn_id") or source_group or uuid.uuid4())
            assistant_message = item.get("assistant_message")
            self.store.append_action_group(
                root_frame_id=new_root,
                branch_id=branch_map[source_branch],
                turn_id=turn_map[source_turn],
                ordinal=int(item.get("ordinal") or 0),
                kind=str(item.get("kind") or "imported"),
                provider=item.get("provider"),
                model=item.get("model"),
                wire_state=self._remap_nested(item.get("wire_state"), identity_map),
                assistant_content=(
                    self._scan_untrusted_text(item.get("assistant_content"))
                    if item.get("assistant_content")
                    else item.get("assistant_content")
                ),
                assistant_message=(
                    self._annotate_assistant_message(
                        self._remap_nested(assistant_message, identity_map)
                    )
                    if isinstance(assistant_message, Mapping)
                    else None
                ),
                usage=(
                    dict(item.get("usage") or {})
                    if isinstance(item.get("usage"), Mapping)
                    else None
                ),
                cost_usd=item.get("cost_usd"),
                group_id=group_map[source_group],
                created_at=item.get("created_at"),
            )
            for event in sorted(
                item.get("events") or [],
                key=lambda value: int(value.get("sequence") or 0),
            ):
                result = event.get("result")
                if str(event.get("type") or "") == "compaction" and isinstance(
                    result, Mapping
                ):
                    result = self._remap_compaction_result(result, group_map)
                self.store.append_action_event(
                    group_id=group_map[source_group],
                    sequence=int(event.get("sequence") or 0),
                    type=str(event.get("type") or "imported_event"),
                    action_id=action_map.get(str(event.get("action_id") or "")),
                    tool_call_id=tool_map.get(str(event.get("tool_call_id") or "")),
                    wire_id=wire_map.get(str(event.get("wire_id") or "")),
                    canonical_arguments=event.get("canonical_arguments"),
                    raw_arguments=event.get("raw_arguments"),
                    result=result,
                    side_effect_class=event.get("side_effect_class"),
                    resource_keys=list(event.get("resource_keys") or []),
                    created_at=event.get("created_at"),
                )
        return group_map, action_map, turn_map

    def _remap_compaction_result(
        self, result: Mapping[str, Any], group_map: Mapping[str, str]
    ) -> dict[str, Any]:
        """A compaction event names the last covered group; follow the remap.

        Every other identity an event carries lives in a column the import
        already remaps; this one rides in the ``result`` payload, and left
        as the source id it matches nothing, so the restore would keep every
        covered message *and* insert the note claiming they were archived.
        ``archive_id`` points at a ``compaction_archives`` row the package
        does not carry and the reducer never reads, so it is dropped rather
        than left dangling.

        The handoff is untrusted package text like any other, and the
        restore hands it to the model as a ``role=system`` note, so it gets
        the same injection screen as imported messages and cells.
        """
        remapped = dict(result)
        if "handoff" in remapped:
            remapped["handoff"] = self._scan_untrusted_text(remapped.get("handoff"))
        covered = remapped.get("covered_through_group_id")
        if covered:
            mapped = group_map.get(str(covered))
            if mapped is None:
                raise SessionPackageError(
                    "compaction references an unknown action group"
                )
            remapped["covered_through_group_id"] = mapped
        remapped["archive_id"] = None
        return remapped

    def _annotate_assistant_message(self, message: Any) -> Any:
        """Banner the plain-text content of an untrusted assistant message."""

        if isinstance(message, dict) and isinstance(message.get("content"), str):
            annotated = dict(message)
            annotated["content"] = self._scan_untrusted_text(message["content"])
            return annotated
        return message

    @staticmethod
    def _placed_background_cells(
        documents: Mapping[str, Any],
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """The branches of the background Cells of an older package, by their id there.

        In a package of 1.0.4 or older they do not name it. Its messages and
        attempts say what they say in a database of that release, and its checkpoints
        need the same correction. The second answer is the snapshots with it.
        """
        cells = documents["notebook.json"].get("cells") or []
        snapshots = documents["snapshots.json"]
        if all("branch_id" in cell for cell in cells):
            return {}, snapshots
        ledger = documents["ledger.json"]
        group_branch = {
            group.get("group_id"): group.get("branch_id")
            for group in ledger.get("groups") or []
        }
        attempts = [
            {**attempt, "branch_id": group_branch.get(attempt.get("group_id"))}
            for attempt in ledger.get("execution_attempts") or []
        ]
        messages = documents["session.json"].get("messages") or []
        branches = background_cell_branches(cells, messages, attempts)
        checkpoints = snapshots.get("checkpoints") or []
        first_branch = documents["session.json"]["source"]["root_frame_id"]
        moved = {
            checkpoint["checkpoint_id"]: checkpoint
            for checkpoint in moved_checkpoints(
                checkpoints, cells, attempts, branches, first_branch=first_branch
            )
        }
        checkpoints = [moved.get(item["checkpoint_id"], item) for item in checkpoints]
        return branches, {**snapshots, "checkpoints": checkpoints}

    def _import_cells(
        self,
        new_root: str,
        new_project: str,
        cells: list[Any],
        *,
        generation_map: Mapping[str, str],
        branch_map: Mapping[str, str],
        background_branches: Mapping[str, str],
    ) -> tuple[dict[str, str], dict[int, int]]:
        mapping = {
            str(item.get("producing_cell_id")): f"c-{uuid.uuid4().hex[:12]}"
            for item in cells
            if item.get("producing_cell_id")
        }
        revision_map: dict[int, int] = {}
        ordered = sorted(
            cells,
            key=lambda item: (
                int(item.get("state_revision") or item.get("cell_index") or 0),
                str(item.get("producing_cell_id") or ""),
            ),
        )
        for revision, item in enumerate(ordered, start=1):
            source_id = str(item.get("producing_cell_id") or f"source-{revision}")
            new_id = mapping.setdefault(source_id, f"c-{uuid.uuid4().hex[:12]}")
            source_revision = int(
                item.get("state_revision") or item.get("cell_index") or revision
            )
            revision_map[source_revision] = revision
            result = {
                "id": new_id,
                "stdout": item.get("stdout"),
                "stderr": item.get("stderr"),
                "error": item.get("error"),
                "interrupted": bool(item.get("interrupted")),
                "usage": {
                    "wall_s": item.get("wall_s"),
                    "cpu_s": item.get("cpu_s"),
                    "peak_rss_kb": item.get("peak_rss_kb"),
                },
            }
            code = str(item.get("code") or "")
            # Imported source is inspectable evidence, never trusted executable
            # recovery input. A confirmed fresh restart can later unlock the
            # session without replaying any package-authored Cell.
            policy = "never"
            # Package identities never enter the live local generation
            # namespace. The referenced historical generation was imported
            # first and is now an inert, Session-owned local row.
            source_generation_id = item.get("generation_id")
            generation_id = generation_map.get(str(source_generation_id or ""))
            self.store.log_cell(
                frame_id=new_root,
                root_frame_id=new_root,
                project_id=new_project,
                code=code,
                result=result,
                origin=str(item.get("origin") or "import"),
                cell_seq=revision,
                cell_index=revision,
                state_revision=revision,
                kernel_id=str(
                    item.get("kernel_id") or item.get("language") or "python"
                ),
                language=str(item.get("language") or "python").lower(),
                visibility=str(item.get("visibility") or "scientific"),
                pin=bool(item.get("pin")),
                replay_policy=policy,
                figures=list(item.get("figures") or []),
                files_read=[
                    path
                    for path in item.get("files_read") or []
                    if isinstance(path, str) and not _is_secret_path(path)
                ],
                files_written=[
                    path
                    for path in item.get("files_written") or []
                    if isinstance(path, str) and not _is_secret_path(path)
                ],
                generation_id=generation_id,
                # H-64: the recorded count, kept like the usage above; the
                # store keeps only a positive integer.
                egress_blocked=item.get("egress_blocked"),
                branch_id=branch_map.get(
                    item.get("branch_id") or background_branches.get(source_id, "")
                ),
            )
        return mapping, revision_map

    def _import_attempts(
        self,
        attempts: list[Any],
        *,
        group_map: Mapping[str, str],
        cell_map: Mapping[str, str],
        revision_map: Mapping[int, int],
        generation_map: Mapping[str, str],
    ) -> None:
        for item in attempts:
            group_id = group_map.get(str(item.get("group_id") or ""))
            cell_id = cell_map.get(str(item.get("producing_cell_id") or ""))
            if not group_id or not cell_id:
                continue
            source_revision = item.get("state_revision")
            revision = (
                revision_map.get(int(source_revision))
                if source_revision is not None
                else None
            )
            attempt = self.store.allocate_execution_attempt(
                group_id=group_id,
                producing_cell_id=cell_id,
                state_revision=revision,
                generation_id=generation_map.get(str(item.get("generation_id") or "")),
                owner_instance_id=None,
                replayed_from_cell_id=cell_map.get(
                    str(item.get("replayed_from_cell_id") or "")
                ),
                attempt_ordinal=int(item.get("attempt_ordinal") or 0),
                allocated_at=item.get("allocated_at"),
            )
            if item.get("started_at") is not None:
                self.store.mark_execution_attempt_started(
                    attempt["attempt_id"], started_at=int(item["started_at"])
                )
            if item.get("response_at") is not None:
                self.store.mark_execution_attempt_response(
                    attempt["attempt_id"], response_at=int(item["response_at"])
                )
            if item.get("capture_at") is not None:
                self.store.mark_execution_attempt_capture(
                    attempt["attempt_id"], capture_at=int(item["capture_at"])
                )
            if item.get("terminal_state") and item.get("finished_at") is not None:
                self.store.finish_execution_attempt(
                    attempt["attempt_id"],
                    terminal_state=str(item["terminal_state"]),
                    error=item.get("error"),
                    finished_at=int(item["finished_at"]),
                )

    def _import_environment_snapshots(
        self,
        snapshots: list[Any],
        *,
        generation_map: Mapping[str, str],
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for item in snapshots:
            source_id = item.get("snapshot_id")
            imported = dict(item)
            imported["generation_id"] = generation_map.get(
                str(item.get("generation_id") or "")
            )
            # The referenced generation is locally scoped now, but the
            # package-authored package list/interpreter was not measured by
            # this installation. Keep it explicitly below verified.
            imported["generation_confidence"] = (
                "imported_unverified" if imported["generation_id"] else None
            )
            imported["provenance"] = "imported_session_package_untrusted"
            new_id = self.store.upsert_env_snapshot(imported)
            if source_id:
                mapping[str(source_id)] = str(new_id)
        return mapping

    def _import_artifacts(
        self,
        new_root: str,
        new_project: str,
        manifest: Mapping[str, Any],
        files: Mapping[str, bytes],
        *,
        import_root: Path,
        active_workspace: Path,
        cell_map: Mapping[str, str],
        env_map: Mapping[str, str],
    ) -> tuple[dict[str, str], dict[str, str], list[tuple[str, bytes]]]:
        artifact_map: dict[str, str] = {}
        version_map: dict[str, str] = {}
        live_artifacts: list[tuple[str, bytes]] = []
        for artifact_index, artifact in enumerate(manifest.get("artifacts") or []):
            source_artifact = str(artifact.get("artifact_id") or "")
            filename = _safe_artifact_filename(artifact.get("filename"))
            live_path = (active_workspace / filename).resolve()
            try:
                live_path.relative_to(active_workspace)
            except ValueError as error:
                raise SessionPackageError(
                    "artifact live path escapes the imported workspace"
                ) from error
            new_artifact: str | None = None
            newest_source = str(artifact.get("latest_version_id") or "")
            newest_new: str | None = None
            newest_payload: bytes | None = None
            for version_index, version in enumerate(artifact.get("versions") or []):
                if not version.get("available"):
                    continue
                digest = str(version["snapshot_sha256"])
                payload = files[f"artifact-data/{digest}"]
                destination = (
                    import_root
                    / "artifacts"
                    / f"{artifact_index:06d}-{version_index:06d}-{digest}.bin"
                )
                _write_durable_snapshot(
                    destination,
                    payload,
                    expected_sha256=digest,
                )
                record = self.store.save_artifact(
                    path=str(live_path),
                    snapshot_path=str(destination),
                    filename=filename,
                    content_type=version.get("content_type")
                    or artifact.get("content_type"),
                    size_bytes=len(payload),
                    checksum=digest,
                    producing_cell_id=cell_map.get(
                        str(version.get("producing_cell_id") or "")
                    ),
                    frame_id=new_root,
                    root_frame_id=new_root,
                    project_id=new_project,
                    artifact_id=new_artifact,
                    is_user_upload=bool(artifact.get("is_user_upload")),
                    priority=int(artifact.get("priority") or 0),
                    env_snapshot_id=env_map.get(
                        str(version.get("env_snapshot_id") or "")
                    ),
                    # Carried across verbatim. Unlike ids, a retrieval envelope
                    # is not remapped on import: it describes an event on
                    # someone else's machine, and rewriting it would be a claim
                    # about a retrieval this installation never made.
                    source=version.get("source"),
                )
                new_artifact = str(record["artifact_id"])
                if source_artifact:
                    artifact_map[source_artifact] = new_artifact
                source_version = str(version.get("version_id") or "")
                if source_version:
                    version_map[source_version] = str(record["version_id"])
                if source_version == newest_source:
                    newest_new = str(record["version_id"])
                    newest_payload = payload
            if new_artifact and newest_new:
                self.store.set_latest_version(new_artifact, newest_new)
                self.store.set_priority(
                    new_artifact, int(artifact.get("priority") or 0)
                )
                if newest_payload is not None:
                    live_artifacts.append((filename, newest_payload))
        return artifact_map, version_map, live_artifacts

    def _import_completion_deliveries(
        self,
        new_root: str,
        new_project: str,
        deliveries: list[Any],
        *,
        source_root: str,
        branch_map: Mapping[str, str],
        message_map: Mapping[str, str],
        imported_message_content: Mapping[str, str],
        version_map: Mapping[str, str],
    ) -> None:
        """Rebuild exact-version delivery claims after identity remapping.

        Source manifests are evidence about source ids, not rows that may be
        copied verbatim.  Rebuilding them through ``CompletionDeliveryService``
        proves the imported snapshots and emits canonical local URLs; the Store
        then swaps the message envelope/content and inserts the ledger in one
        transaction.
        """

        service = CompletionDeliveryService(store=self.store, data_dir=self.data_dir)
        ordered = sorted(
            deliveries,
            key=lambda item: (
                int(item.get("created_at") or 0),
                str(item.get("delivery_id") or ""),
            ),
        )
        for item in ordered:
            source_delivery_id = str(item.get("delivery_id") or "")
            source_message_id = str(item.get("message_id") or "")
            message_id = message_map.get(source_message_id)
            content = imported_message_content.get(source_message_id)
            if not message_id or content is None:
                raise SessionPackageError(
                    "completion delivery message could not be remapped"
                )
            source_manifest = item.get("manifest")
            if not isinstance(source_manifest, Mapping):
                raise SessionPackageError("completion delivery manifest is invalid")
            source_entries = source_manifest.get("artifacts") or []
            remapped_versions: list[str] = []
            url_map: list[tuple[str, str]] = []
            for entry in source_entries:
                source_version = str(entry.get("version_id") or "")
                local_version = version_map.get(source_version)
                if not local_version:
                    raise SessionPackageError(
                        "completion delivery Artifact version could not be remapped"
                    )
                remapped_versions.append(local_version)
                url_map.append(
                    (
                        artifact_version_url(source_version),
                        artifact_version_url(local_version),
                    )
                )
            verified = service.build_manifest(
                root_frame_id=new_root,
                project_id=new_project,
                versions=remapped_versions,
            )
            # One pass is important for adversarial but valid source ids: a local
            # URL produced by replacing one source must never be interpreted as
            # another source URL later in the same import.
            remapped_content = _remap_delivery_urls(content, dict(url_map))
            source_branch = str(item.get("branch_id") or source_root)
            branch_id = branch_map.get(source_branch)
            if branch_id is None:
                raise SessionPackageError(
                    "completion delivery branch could not be remapped"
                )
            self.store.bind_imported_completion_delivery(
                idempotency_key=(
                    "session-package:"
                    + hashlib.sha256(source_delivery_id.encode("utf-8")).hexdigest()
                ),
                message_id=message_id,
                root_frame_id=new_root,
                branch_id=branch_id,
                frame_id=new_root,
                expected_current_content=_DELIVERY_IMPORT_PENDING_CONTENT,
                content=remapped_content,
                manifest=verified.value,
                status=str(item.get("status") or ""),
                created_at=int(item.get("created_at")),
                published_at=item.get("published_at"),
                snapshot_verifier=service.verify_snapshot,
            )

    def _import_lineage(
        self,
        lineage: Mapping[str, Any],
        *,
        version_map: Mapping[str, str],
        cell_map: Mapping[str, str],
        new_root: str,
    ) -> None:
        for edge in lineage.get("edges") or []:
            source = version_map.get(str(edge.get("input_version_id") or ""))
            target = version_map.get(str(edge.get("output_version_id") or ""))
            if source and target:
                self.store.add_lineage_edge(
                    input_version_id=source,
                    output_version_id=target,
                    producing_cell_id=cell_map.get(
                        str(edge.get("producing_cell_id") or "")
                    ),
                    frame_id=new_root,
                )

    def _import_generations(
        self,
        new_root: str,
        branch_map: Mapping[str, str],
        generations: list[Any],
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        ordered = sorted(
            generations,
            key=lambda item: (
                str(item.get("branch_id") or ""),
                str(item.get("language") or ""),
                int(item.get("ordinal") or 0),
            ),
        )
        for item in ordered:
            source_id = str(item.get("generation_id") or "")
            branch_id = branch_map.get(str(item.get("branch_id") or ""), new_root)
            record = self.store.create_kernel_generation(
                root_frame_id=new_root,
                branch_id=branch_id,
                language=str(item.get("language") or "python"),
                environment={
                    "imported": True,
                    "source_environment_name": _safe_text(
                        (item.get("environment") or {}).get("environment_name")
                        if isinstance(item.get("environment"), Mapping)
                        else ""
                    ),
                    "trusted": False,
                },
                bootstrap={
                    "imported": True,
                    "view_only": True,
                    "trusted": False,
                    "sidecars": [],
                    "init_hooks": [],
                },
                worker_pid=None,
                owner_instance_id=None,
                state="starting",
                started_at=item.get("started_at"),
            )
            source_started = item.get("started_at")
            source_ended = item.get("ended_at") or item.get("last_activity_at")
            finish_fields: dict[str, Any] = {}
            if source_started is not None or source_ended is not None:
                finish_fields["ended_at"] = max(
                    int(source_ended or source_started or 0),
                    int(source_started or 0),
                )
            self.store.finish_kernel_generation(
                record["generation_id"],
                state="released",
                reason="imported_historical_generation",
                **finish_fields,
            )
            if source_id:
                mapping[source_id] = str(record["generation_id"])
        return mapping

    def _import_workspace(
        self, snapshots: Mapping[str, Any], files: Mapping[str, bytes]
    ) -> dict[str, str]:
        projection = snapshots.get("workspace") or {}
        mapping: dict[str, str] = {}
        for source_id, tree_id in sorted((projection.get("tree_map") or {}).items()):
            tree = self._load_json(
                files[f"workspace/trees/{tree_id}.json"],
                f"workspace tree {tree_id}",
            )
            for entry in tree.get("entries") or []:
                digest = str(entry["blob"])
                actual = self.cas.put_blob(files[f"workspace/blobs/{digest}"])
                if actual != digest:
                    raise SessionPackageError("workspace blob import checksum mismatch")
            stored = self.cas.put_tree(
                tree.get("entries") or [], skipped=tree.get("skipped") or []
            )
            if stored["tree_id"] != tree_id:
                raise SessionPackageError("workspace tree import checksum mismatch")
            mapping[str(source_id)] = str(tree_id)
        return mapping

    def _import_snapshots(
        self,
        new_root: str,
        *,
        source_root: str,
        source_project: str,
        new_project: str,
        snapshots: Mapping[str, Any],
        branch_map: Mapping[str, str],
        tree_map: Mapping[str, str],
        artifact_map: Mapping[str, str],
        version_map: Mapping[str, str],
        generation_map: Mapping[str, str],
        cell_map: Mapping[str, str],
        message_map: Mapping[str, str],
        revision_map: Mapping[int, int],
    ) -> dict[str, str]:
        branches = list(snapshots.get("branches") or [])
        checkpoints = list(snapshots.get("checkpoints") or [])
        checkpoint_states = {
            str(item.get("checkpoint_id")): item
            for item in snapshots.get("checkpoint_states") or []
            if item.get("checkpoint_id")
        }
        checkpoint_map = {
            str(item["checkpoint_id"]): f"cp-{uuid.uuid4().hex[:16]}"
            for item in checkpoints
            if item.get("checkpoint_id")
        }
        self.store.ensure_session_branch(root_frame_id=new_root, branch_id=new_root)

        by_branch: dict[str, list[dict[str, Any]]] = {}
        for item in checkpoints:
            by_branch.setdefault(str(item.get("branch_id") or source_root), []).append(
                item
            )
        for items in by_branch.values():
            items.sort(
                key=lambda item: (
                    int(item.get("created_at") or 0),
                    str(item.get("checkpoint_id") or ""),
                )
            )

        branch_records = {str(item.get("branch_id")): item for item in branches}
        # The root chain establishes every base checkpoint a child branch may
        # reference.  Children are then created topologically from those exact
        # immutable bases; no branch or checkpoint is ever inserted twice.
        self._create_checkpoint_chain(
            new_root,
            source_root,
            by_branch.pop(source_root, []),
            branch_map=branch_map,
            checkpoint_map=checkpoint_map,
            tree_map=tree_map,
            version_map=version_map,
            artifact_map=artifact_map,
            generation_map=generation_map,
            cell_map=cell_map,
            message_map=message_map,
            revision_map=revision_map,
            checkpoint_states=checkpoint_states,
            source_root=source_root,
            source_project=source_project,
            new_project=new_project,
        )
        remaining = set(branch_map) - {source_root}
        while remaining:
            progressed = False
            for source_branch in sorted(tuple(remaining)):
                record = branch_records.get(source_branch)
                if record is None:
                    raise SessionPackageError("snapshot branch metadata is missing")
                parent = str(record.get("parent_branch_id") or source_root)
                base = str(record.get("base_checkpoint_id") or "")
                if parent not in (set(branch_map) - remaining):
                    continue
                mapped_base = checkpoint_map.get(base)
                if (
                    not mapped_base
                    or self.store.get_session_checkpoint(mapped_base) is None
                ):
                    raise SessionPackageError("snapshot branch base is unavailable")
                self.store.fork_session_branch(
                    root_frame_id=new_root,
                    from_checkpoint_id=mapped_base,
                    branch_id=branch_map[source_branch],
                    name=_safe_text(record.get("name") or "Imported branch"),
                )
                self._create_checkpoint_chain(
                    new_root,
                    source_branch,
                    by_branch.get(source_branch, []),
                    branch_map=branch_map,
                    checkpoint_map=checkpoint_map,
                    tree_map=tree_map,
                    version_map=version_map,
                    artifact_map=artifact_map,
                    generation_map=generation_map,
                    cell_map=cell_map,
                    message_map=message_map,
                    revision_map=revision_map,
                    checkpoint_states=checkpoint_states,
                    source_root=source_root,
                    source_project=source_project,
                    new_project=new_project,
                )
                if record.get("deleted_at") is not None:
                    # M-73: deleted at the source, deleted here. Its rows came
                    # along because the branches forked from it inherit them.
                    self.store.delete_session_branch(
                        root_frame_id=new_root, branch_id=branch_map[source_branch]
                    )
                remaining.remove(source_branch)
                progressed = True
            if not progressed:
                raise SessionPackageError(
                    "snapshot branch graph is cyclic or incomplete"
                )
        return checkpoint_map

    def _create_checkpoint_chain(
        self,
        new_root: str,
        source_branch: str,
        checkpoints: list[dict[str, Any]],
        **maps: Any,
    ) -> None:
        branch_map = maps["branch_map"]
        checkpoint_map = maps["checkpoint_map"]
        pending = list(checkpoints)
        while pending:
            current = self.store.get_session_branch(branch_map[source_branch])
            current_head = (current or {}).get("head_checkpoint_id")
            item = next(
                (
                    candidate
                    for candidate in pending
                    if (
                        checkpoint_map.get(
                            str(candidate.get("parent_checkpoint_id") or "")
                        )
                        if candidate.get("parent_checkpoint_id")
                        else None
                    )
                    == current_head
                ),
                None,
            )
            if item is None:
                raise SessionPackageError(
                    "checkpoint chain is cyclic, branching, or incomplete"
                )
            source_checkpoint = str(item.get("checkpoint_id") or "")
            parent = item.get("parent_checkpoint_id")
            mapped_parent = checkpoint_map.get(str(parent)) if parent else None
            source_kind = item.get("source_kind")
            source_id = item.get("source_id")
            if source_kind == "cell":
                source_id = maps["cell_map"].get(str(source_id or ""))
            elif source_kind == "message":
                source_id = maps["message_map"].get(str(source_id or ""))
            if source_kind and not source_id:
                source_kind = None
                source_id = None
            artifact_versions = [
                maps["version_map"][str(version)]
                for version in item.get("artifact_versions") or []
                if str(version) in maps["version_map"]
            ]
            cell_cursor = self._map_cursor(
                item.get("cell_cursor"), maps["revision_map"]
            )
            metadata = self._safe_import_checkpoint_metadata(
                item.get("metadata"),
                checkpoint_map=checkpoint_map,
                revision_map=maps["revision_map"],
            )
            self.store.create_session_checkpoint(
                root_frame_id=new_root,
                branch_id=branch_map[source_branch],
                checkpoint_id=checkpoint_map[source_checkpoint],
                parent_checkpoint_id=mapped_parent,
                reason=str(item.get("reason") or "imported"),
                workspace_tree_id=maps["tree_map"].get(
                    str(item.get("workspace_tree_id") or "")
                ),
                action_cursor=item.get("action_cursor"),
                message_cursor=item.get("message_cursor"),
                cell_cursor=cell_cursor,
                # Pre-Stage-2 packages have no Auto Mode boundary. Import that
                # absence as the empty prefix, never as "use the latest".
                auto_event_cursor=(item.get("auto_event_cursor") or 0),
                artifact_versions=artifact_versions,
                environment_pins={},
                generation_refs={},
                capability_state=self._safe_import_capabilities(
                    item.get("capability_state") or {},
                    maps["source_project"],
                    maps["new_project"],
                    maps["source_root"],
                    new_root,
                ),
                permission_state=self._safe_import_permissions(
                    item.get("permission_state") or {},
                    maps["source_project"],
                    maps["new_project"],
                    maps["source_root"],
                    new_root,
                ),
                recovery_recipe={
                    "version": 1,
                    "status": "quarantined_import",
                    "steps": [],
                    "required_symbols": [],
                    "uncertainties": ["untrusted_session_package"],
                    "replay_allowed": False,
                },
                metadata=metadata,
                source_kind=source_kind,
                source_id=source_id,
                internal=bool(item.get("internal")),
            )
            state = maps["checkpoint_states"].get(source_checkpoint)
            if state is not None:
                source_state_checkpoint = str(state.get("source_checkpoint_id") or "")
                mapped_source_state = (
                    checkpoint_map.get(source_state_checkpoint)
                    if source_state_checkpoint in maps["checkpoint_states"]
                    else None
                )
                self.store.import_quarantined_checkpoint_state(
                    dict(state),
                    checkpoint_id=checkpoint_map[source_checkpoint],
                    root_frame_id=new_root,
                    branch_id=branch_map[source_branch],
                    project_id=maps["new_project"],
                    artifact_id_map=maps["artifact_map"],
                    source_checkpoint_id=mapped_source_state,
                )
            pending.remove(item)

    def _import_policies(
        self,
        new_root: str,
        new_project: str,
        permissions: Mapping[str, Any],
        capabilities: Mapping[str, Any],
    ) -> None:
        for scope, scope_id, rows in (
            ("project", new_project, permissions.get("project") or []),
            ("conversation", new_root, permissions.get("conversation") or []),
        ):
            # R9-IMP-1: a deny is written last. Two rows of a package can be
            # one rule here (`*.example.org` and `*.example.org:443`), and
            # the row written later gave it its decision: an allow, which
            # is imported as an ask, made the deny before it an ask.
            for item in sorted(
                rows,
                key=lambda item: (
                    _import_permission_decision(item.get("decision")) == "deny"
                ),
            ):
                decision = _import_permission_decision(item.get("decision"))
                try:
                    self.store.set_permission_rule(
                        scope=scope,
                        scope_id=scope_id,
                        tool=str(item.get("tool") or "*"),
                        pattern=str(item.get("pattern") or "*"),
                        decision=decision,
                    )
                except NetworkRuleRefused:
                    # Item 14: a network rule that matches no request is not
                    # saved. Imported as a deny or an ask, it decided nothing.
                    continue
        for item in capabilities.get("states") or []:
            source_scope = str(item.get("scope") or "")
            if source_scope not in {"project", "session"}:
                continue
            requested = bool(item.get("enabled"))
            metadata = dict(item.get("metadata") or {})
            if source_scope == "session" and is_copy_of_settings(metadata):
                continue  # from an older release; Settings decide here
            metadata.update(
                {
                    "imported": True,
                    "imported_requested_enabled": requested,
                    "requires_explicit_enable": requested,
                }
            )
            self.store.set_capability_enabled(
                str(item.get("kind") or "skill"),
                str(item.get("name") or "imported"),
                False if requested else False,
                scope="project" if source_scope == "project" else "session",
                scope_id=new_project if source_scope == "project" else new_root,
                metadata=metadata,
            )

    def _read_activity_steps(
        self, files: Mapping[str, bytes], source_root: str
    ) -> list[dict[str, Any]] | None:
        """Validate ``runtime/activity.json`` before anything is written.

        None when the package predates it -- the review-only cards in
        ``review.json`` then stay the source, as they always were. When the
        member is present it is untrusted input like every other, so a
        malformed one rejects the package rather than half-rendering it.

        Only the source root's cards are kept: delegated children's cards were
        already relayed into the root's own rows at the time, and the root is
        the only frame an imported session has. A memory change's card keeps
        no undo (``_imported_memory_change``).
        """

        from openai4s.host.memory import STEP_KIND as MEMORY_STEP_KIND

        name = package_runtime.ACTIVITY_FILE
        if name not in files:
            return None
        document = self._load_json(files[name], name)
        _assert_secret_free(document, path=name)
        frames = document.get("frames")
        if not isinstance(frames, list):
            raise SessionPackageError(f"{name} frames must be a list")
        raw_steps: list[Any] = []
        for frame in frames:
            if not isinstance(frame, Mapping) or not isinstance(
                frame.get("steps"), list
            ):
                raise SessionPackageError(f"{name} contains an invalid frame")
            if frame.get("frame_id") == source_root:
                raw_steps.extend(frame["steps"])
        self._bounded_records("activity_steps", raw_steps)
        ceiling = int(time.time() * 1000) + 86_400_000
        steps: list[dict[str, Any]] = []
        for index, item in enumerate(raw_steps):
            if not isinstance(item, Mapping):
                raise SessionPackageError(f"{name} contains an invalid step")
            payloads: dict[str, Any] = {}
            for key in ("input", "output"):
                value = item.get(key)
                if value is None:
                    payloads[key] = None
                    continue
                if not isinstance(value, Mapping):
                    raise SessionPackageError(f"{name} step {key} must be an object")
                if len(_canonical_json(value)) > _MAX_IMPORTED_STEP_PAYLOAD:
                    value = {"omitted": "too_large_for_import"}
                payloads[key] = dict(value)
            kind = str(item.get("kind") or "")
            if not _STEP_KIND.fullmatch(kind):
                kind = "imported"
            if kind == MEMORY_STEP_KIND:
                payloads["output"] = _imported_memory_change(payloads["output"])
            stamps: list[int | None] = []
            for key in ("created_at", "updated_at"):
                value = item.get(key)
                stamps.append(
                    int(value)
                    if isinstance(value, int)
                    and not isinstance(value, bool)
                    and 0 < value <= ceiling
                    else None
                )
            steps.append(
                {
                    "order": index,
                    "kind": kind,
                    "title": _bounded_step_text(item.get("title")),
                    "summary": _bounded_step_text(item.get("summary")),
                    "status": _imported_step_status(item.get("status")),
                    "input": payloads["input"],
                    "output": payloads["output"],
                    "created_at": stamps[0],
                    "updated_at": stamps[1],
                }
            )
        return steps

    def _import_activity_steps(
        self,
        new_root: str,
        steps: list[dict[str, Any]],
        identity_map: Mapping[str, str],
    ) -> int:
        """Restore the source's cards with the times they originally had.

        The transcript interleaves cards with messages by ``created_at``, and
        imported messages keep theirs; cards stamped "now" would pile up after
        the last message. Artifact, version and Cell identities inside a card
        follow the import's remap, so a Saving card points at the imported
        version rather than at an id that exists only on the sender's machine.
        """

        fallback = int(time.time() * 1000)
        for step in sorted(
            steps,
            key=lambda item: (item["created_at"] or fallback, item["order"]),
        ):
            created = step["created_at"] or fallback
            updated = max(created, step["updated_at"] or created)
            self.store.import_step(
                step_id=f"s-{uuid.uuid4().hex[:12]}",
                frame_id=new_root,
                kind=step["kind"],
                title=(
                    self._scan_untrusted_text(step["title"])
                    if step["title"]
                    else step["title"]
                ),
                summary=(
                    self._scan_untrusted_text(step["summary"])
                    if step["summary"]
                    else step["summary"]
                ),
                input=self._remap_nested(step["input"], identity_map),
                output=self._remap_nested(step["output"], identity_map),
                status=step["status"],
                created_at=created,
                updated_at=updated,
            )
        return len(steps)

    def _import_plans_review_memory(
        self,
        new_root: str,
        new_project: str,
        *,
        plans: Mapping[str, Any],
        review: Mapping[str, Any],
        memories: Mapping[str, Any],
        artifact_map: Mapping[str, str],
        activity_restored: bool = False,
    ) -> None:
        for item in reversed(plans.get("plans") or []):
            plan = self.store.create_plan(
                frame_id=new_root,
                project_id=new_project,
                title=item.get("title"),
                rationale=item.get("rationale"),
                confidence=item.get("confidence"),
                steps=list(item.get("steps") or []),
                artifact_id=artifact_map.get(str(item.get("artifact_id") or "")),
                status=_imported_plan_status(item.get("status")),
            )
            if item.get("step_status"):
                self.store.update_plan(
                    plan["plan_id"], step_status=dict(item["step_status"])
                )
        # R1-MEM-29: a memory forgotten on this installation is not brought
        # back in effect by importing a package exported before the forget.
        from openai4s.server.memory_capture import closest
        from openai4s.storage.memories import FORGOTTEN, GLOBAL_SCOPE

        scopes = [str(p.get("project_id")) for p in self.store.list_projects()]
        forgotten = [
            row
            for row in self.store.memories.candidates(
                list(dict.fromkeys([*scopes, "default", GLOBAL_SCOPE]))
            )
            if row.get("status") == FORGOTTEN
        ]
        for item in memories.get("memories") or []:
            content = str(item.get("content") or "")
            if forgotten and closest(content, forgotten) is not None:
                continue
            try:
                self.store.add_memory(
                    project_id=new_project,
                    block=str(item.get("block") or "general"),
                    content=content,
                )
            except MemoryLimitError:
                # An imported package is someone else's data and may carry rows
                # this installation's write limits refuse. Skip that row rather
                # than abort the import: one over-long memory would otherwise
                # make a whole session permanently unimportable, and accepting
                # it would let an import plant an item no live write could.
                continue
        for item in review.get("annotations") or []:
            artifact_id = artifact_map.get(str(item.get("artifact_id") or ""))
            if not artifact_id:
                continue
            annotation = self.store.add_annotation(
                root_frame_id=new_root,
                artifact_id=artifact_id,
                artifact_name=item.get("artifact_name"),
                rel_x=float(item.get("rel_x") or 0),
                rel_y=float(item.get("rel_y") or 0),
                body=str(item.get("body") or ""),
            )
            # Normalised on the way in. A package can carry a row that still
            # names a holder -- an older export, or one taken mid-flight -- and
            # the request that held it did not survive the transfer. Left
            # as-is, `reserved` would be rejected outright by the public status
            # whitelist, and an import would fail on a session that is
            # otherwise perfectly valid.
            status = str(restore_annotation(item).get("status") or "open")
            if status != "open":
                self.store.update_annotation(annotation["annotation_id"], status=status)
        # `runtime/activity.json` carries every card, review cards included, so
        # when it was restored these would only be duplicates.
        for item in [] if activity_restored else review.get("activity_steps") or []:
            source_status = str(item.get("status") or "done").casefold()
            status = (
                "done"
                if source_status in {"done", "completed", "pass", "passed"}
                else (
                    "error"
                    if source_status in {"error", "failed", "failure"}
                    else "stopped"
                )
            )
            step_id = f"s-{uuid.uuid4().hex[:12]}"
            self.store.add_step(
                step_id=step_id,
                frame_id=new_root,
                kind=str(item.get("kind") or "review"),
                title=_safe_text(item.get("title") or "Imported evidence review"),
                input=(
                    dict(item.get("input") or {})
                    if isinstance(item.get("input"), Mapping)
                    else {}
                ),
                status=status,
            )
            self.store.update_step(
                step_id,
                status=status,
                output=(
                    dict(item.get("output") or {})
                    if isinstance(item.get("output"), Mapping)
                    else {}
                ),
                summary=_safe_text(item.get("summary") or ""),
            )
        settings = review.get("settings") or {}
        requested_auto = settings.get("auto_review")
        requested_model = settings.get("reviewer_model")
        has_settings_step = any(
            str(item.get("kind") or "").casefold() == "review_settings"
            for item in review.get("activity_steps") or []
        )
        if (requested_auto is not None or requested_model) and not has_settings_step:
            step_id = f"s-{uuid.uuid4().hex[:12]}"
            self.store.add_step(
                step_id=step_id,
                frame_id=new_root,
                kind="review_settings",
                title="Imported review settings (inactive)",
                input={
                    "requested_auto_review": bool(requested_auto),
                    "requested_reviewer_model": _safe_text(requested_model or ""),
                    "active": False,
                },
                status="done",
            )
            self.store.update_step(
                step_id,
                status="done",
                output={"active": False, "reason": "untrusted_session_package"},
                summary="Review automation remains disabled after import",
            )

    def _import_operations_and_recovery(
        self,
        new_root: str,
        *,
        snapshots: Mapping[str, Any],
        branch_map: Mapping[str, str],
        checkpoint_map: Mapping[str, str],
        generation_map: Mapping[str, str],
    ) -> None:
        for item in reversed(snapshots.get("operations") or []):
            branch = branch_map.get(str(item.get("branch_id") or ""), new_root)
            self.store.record_snapshot_operation(
                root_frame_id=new_root,
                branch_id=branch,
                kind=str(item.get("kind") or "imported"),
                status=str(item.get("status") or "completed"),
                preview=item.get("preview") or {},
                source_checkpoint_id=checkpoint_map.get(
                    str(item.get("source_checkpoint_id") or "")
                ),
                target_checkpoint_id=checkpoint_map.get(
                    str(item.get("target_checkpoint_id") or "")
                ),
                error=item.get("error"),
                finished=item.get("finished_at") is not None,
            )
        recovery_ids: dict[str, str] = {}
        for item in snapshots.get("recovery_journal") or []:
            source_recovery = str(item.get("recovery_id") or "imported")
            recovery_ids.setdefault(
                source_recovery, f"recovery-{uuid.uuid4().hex[:16]}"
            )
            self.store.append_recovery_event(
                recovery_id=recovery_ids[source_recovery],
                root_frame_id=new_root,
                branch_id=branch_map.get(str(item.get("branch_id") or ""), new_root),
                phase=str(item.get("phase") or "imported"),
                status=str(item.get("status") or "partial"),
                detail=item.get("detail") or {},
                source_generation_id=generation_map.get(
                    str(item.get("source_generation_id") or "")
                ),
                candidate_generation_id=generation_map.get(
                    str(item.get("candidate_generation_id") or "")
                ),
                sequence=int(item.get("sequence") or 0),
                created_at=item.get("created_at"),
            )

    @staticmethod
    def _safe_import_permissions(
        state: Any,
        source_project: str,
        new_project: str,
        source_root: str,
        new_root: str,
    ) -> dict[str, Any]:
        if not isinstance(state, Mapping):
            return {}
        output: dict[str, Any] = {}
        for scope in ("project", "conversation"):
            rows = []
            for raw in state.get(scope) or []:
                item = dict(raw)
                item["scope_id"] = new_project if scope == "project" else new_root
                item["decision"] = _import_permission_decision(item.get("decision"))
                rows.append(item)
            output[scope] = rows
        del source_project, source_root
        return output

    @staticmethod
    def _safe_import_capabilities(
        state: Any,
        source_project: str,
        new_project: str,
        source_root: str,
        new_root: str,
    ) -> dict[str, Any]:
        if not isinstance(state, Mapping):
            return {}
        rows = []
        for raw in state.get("states") or []:
            item = dict(raw)
            scope = item.get("scope")
            if scope == "project" and item.get("scope_id") == source_project:
                item["scope_id"] = new_project
            elif scope == "session" and item.get("scope_id") == source_root:
                item["scope_id"] = new_root
            else:
                continue
            item["metadata"] = {
                **dict(item.get("metadata") or {}),
                "imported_requested_enabled": bool(item.get("enabled")),
                "requires_explicit_enable": bool(item.get("enabled")),
            }
            item["enabled"] = False
            rows.append(item)
        return {"version": 1, "states": rows}

    @classmethod
    def _safe_import_checkpoint_metadata(
        cls,
        state: Any,
        *,
        checkpoint_map: Mapping[str, str],
        revision_map: Mapping[int, int],
    ) -> dict[str, Any]:
        """Preserve only branch-projection semantics from untrusted metadata."""

        source = state if isinstance(state, Mapping) else {}
        output: dict[str, Any] = {
            "imported": True,
            "explicit_recovery_required": True,
            "trust_state": "quarantined",
        }
        for field in ("reverted_to", "undo_checkpoint_id"):
            value = source.get(field)
            if isinstance(value, str) and value in checkpoint_map:
                output[field] = checkpoint_map[value]
        projection = source.get("history_projection")
        if isinstance(projection, Mapping):
            base = projection.get("base_checkpoint_id")
            cursors = projection.get("resume_cursors")
            if (
                isinstance(base, str)
                and base in checkpoint_map
                and isinstance(cursors, Mapping)
            ):
                output["history_projection"] = {
                    "version": 1,
                    "base_checkpoint_id": checkpoint_map[base],
                    "resume_cursors": {
                        "action_cursor": cls._safe_integer_cursor(
                            cursors.get("action_cursor")
                        ),
                        "message_cursor": cls._safe_integer_cursor(
                            cursors.get("message_cursor")
                        ),
                        "cell_cursor": cls._map_cursor(
                            cursors.get("cell_cursor"), revision_map
                        ),
                        "auto_event_cursor": cls._safe_integer_cursor(
                            cursors.get("auto_event_cursor")
                        )
                        or 0,
                    },
                }
        return output

    @staticmethod
    def _safe_integer_cursor(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise SessionPackageError("checkpoint history cursor is invalid")
        cursor = int(value)
        if cursor < 0:
            raise SessionPackageError("checkpoint history cursor is invalid")
        return cursor

    @staticmethod
    def _map_cursor(value: Any, revision_map: Mapping[int, int]) -> int | None:
        if value is None:
            return None
        source = int(value)
        eligible = [mapped for old, mapped in revision_map.items() if old <= source]
        return max(eligible) if eligible else 0

    @classmethod
    def _remap_nested(cls, value: Any, mapping: Mapping[str, str]) -> Any:
        if isinstance(value, Mapping):
            return {
                str(key): cls._remap_nested(item, mapping)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [cls._remap_nested(item, mapping) for item in value]
        if isinstance(value, str):
            return mapping.get(value, value)
        return value

    @staticmethod
    def _source_branch_head(
        source_branch: str,
        branches: list[dict[str, Any]],
        checkpoint_map: Mapping[str, str],
    ) -> str | None:
        for branch in branches:
            if str(branch.get("branch_id")) == source_branch:
                return checkpoint_map.get(str(branch.get("head_checkpoint_id") or ""))
        return None

    def _workspace_blob_ids(
        self, workspace: Mapping[str, Any], files: Mapping[str, bytes]
    ) -> set[str]:
        output: set[str] = set()
        for tree_id in (workspace.get("tree_map") or {}).values():
            tree = self._load_json(
                files[f"workspace/trees/{tree_id}.json"],
                f"workspace tree {tree_id}",
            )
            output.update(
                str(entry.get("blob"))
                for entry in tree.get("entries") or []
                if entry.get("blob")
            )
        return output

    @staticmethod
    def _materialize_live_artifacts(
        workspace: Path, artifacts: list[tuple[str, bytes]]
    ) -> None:
        workspace = workspace.expanduser().resolve()
        for filename, payload in artifacts:
            safe_name = _safe_artifact_filename(filename)
            target = (workspace / safe_name).resolve()
            try:
                target.relative_to(workspace)
            except ValueError as error:
                raise SessionPackageError(
                    "artifact live path escapes the imported workspace"
                ) from error
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            os.chmod(target, 0o600)

    def _release_import_cas(self, tree_ids: set[str], blob_ids: set[str]) -> None:
        if not tree_ids and not blob_ids:
            return
        self.cas.release_trees(
            tree_ids,
            retained_tree_ids_provider=self.store.retained_workspace_tree_ids,
        )
        with self.cas.locked():
            referenced: set[str] = set()
            for manifest_path in self.cas.trees_dir.glob("*.json"):
                try:
                    tree = json.loads(manifest_path.read_text("utf-8"))
                except (OSError, TypeError, ValueError):
                    continue
                referenced.update(
                    str(entry.get("blob"))
                    for entry in tree.get("entries") or []
                    if isinstance(entry, Mapping) and entry.get("blob")
                )
            for blob_id in blob_ids - referenced:
                (self.cas.blobs_dir / blob_id).unlink(missing_ok=True)

    @staticmethod
    def _remove_private_import_root(path: Path) -> None:
        """Remove only the service-created data-dir import staging tree."""

        SessionPackageService._remove_private_tree(path)

    @staticmethod
    def _remove_private_workspace(path: Path) -> None:
        """Remove only the fresh workspace allocated to a failed import."""

        SessionPackageService._remove_private_tree(path)

    @staticmethod
    def _remove_private_tree(path: Path) -> None:
        if not path.exists() and not path.is_symlink():
            return
        for child in sorted(
            path.rglob("*"), key=lambda item: len(item.parts), reverse=True
        ):
            if child.is_symlink() or child.is_file():
                child.unlink(missing_ok=True)
            elif child.is_dir():
                child.rmdir()
        path.rmdir()


class _ArchiveOnlyStore:
    """What the import preflight asks of a Store, answered with no Store.

    No setting is configured, so only credential-shaped text and this
    process's own environment secrets count as secret material. The
    checkpoint-state check is the repository's pure one, over a throwaway
    in-memory connection.
    """

    def get_setting(self, _key: str) -> None:
        return None

    def get_secret_setting(self, _key: str) -> None:
        return None

    def validate_checkpoint_state_import(
        self, source: dict, *, include_state: bool = False
    ) -> dict:
        from openai4s.storage.checkpoint_state import CheckpointStateRepository

        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        try:
            return CheckpointStateRepository(
                connection, threading.RLock(), clock_ms=lambda: 0
            ).validate_checkpoint_state_import(source, include_state=include_state)
        finally:
            connection.close()


def import_refusal(data: bytes) -> str | None:
    """Why the importer would refuse ``data``, judged from the archive alone.

    Runs the preflight `import_bytes` runs before it writes anything, with no
    Store, data directory or network, and returns its refusal -- or None when
    the package would be admitted. An installation can still refuse for
    reasons the archive cannot show: a file containing one of *its* configured
    secrets, or its own storage failing.
    """

    service = SessionPackageService(
        _ArchiveOnlyStore(),
        data_dir=Path("."),
        workspace=lambda _root, _branch: Path("."),
        cas=None,  # type: ignore[arg-type] - the preflight never reads the CAS
    )
    try:
        service._preflight(data)
    except SessionPackageError as error:
        return str(error)
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return "session package records are inconsistent"
    return None


__all__ = [
    "MAX_ARCHIVE_BYTES",
    "PACKAGE_FORMAT",
    "PACKAGE_SCHEMA_VERSION",
    "SessionPackageError",
    "SessionPackageService",
    "import_refusal",
]
