"""Redacted diagnostic bundle and log retention.

When a user reports "it failed", the useful reply is a single command whose
output can be pasted into an issue. Doing that by hand means deciding, under
time pressure, which of the daemon's files are safe to share — and the failure
mode of getting that wrong is a credential in a public tracker. So the bundle is
assembled by code that knows what must never go in, and the redaction runs on
the way out rather than being left to the person in a hurry.

What it contains is deliberately narrow: postures, versions and the closed-set
codes recent turns stopped with, not data. The database holds research work
and credentials and is never included. Log lines pass through the same
shape-based redaction as the structured logger, so an opaque credential is
replaced by a fingerprint wherever it appears — including in a line some
future code emits without thinking about this module.

Retention: structured logs rotate by size with a bounded number of generations.
Unbounded logs are not a neutral default — they are a slow disk-full that
arrives at the least convenient moment, and on a long-lived daemon they also
accumulate an ever-larger record of activity nobody decided to keep.
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Mapping

from openai4s import doctor as doctor_mod
from openai4s.observability import (
    fingerprint,
    redact,
    redact_identities,
    redact_text,
)

# One generation is a size, not a duration: a daemon can be quiet for a week or
# chatty for an hour, and bytes are what actually run out.
LOG_MAX_BYTES = 8 * 1024 * 1024
LOG_KEEP = 3

#: Web bundle cap. The CLI path stays unbounded: an operator at a terminal
#: chose the destination. The HTTP path is a DoS surface, so 32 MiB is hard.
BUNDLE_MAX_BYTES = 32 * 1024 * 1024
BUNDLE_FILENAME = "openai4s-diagnostics.zip"
BUNDLE_TEMP_PREFIX = "openai4s-diagnostics-"

# Never collected, whatever the caller asks for. The database carries research
# work and (until fully brokered) credentials; the keychain-backed store is not
# ours to export at all.
_NEVER_COLLECT = (
    "openai4s.db",
    "openai4s.db-wal",
    "openai4s.db-shm",
    "openai4s.db-journal",
)

# What the daemon's log is actually called. `app.out` is the redirection every
# packaged launcher uses -- macOS, Linux and Windows all `exec ... serve >>
# "$OPENAI4S_DATA_DIR/logs/app.out" 2>&1` -- and it is where
# `observability.log_event` lands, because that writes to stderr. It does not
# match `*.log*`, so a bundle from a real install used to carry no logs at all
# while its MANIFEST listed what it did include and so read as complete.
# `*.log*` stays for anything an operator drops in beside it.
_LOG_PATTERNS = ("*.log*", "app.out*")


#: Per-field validators, and every one is a closed set, a number, a fixed
#: literal or a fingerprint. Nothing is admitted for matching a pattern.
#:
#: Two rounds got this wrong the same way. First one shared "short enough"
#: regex, which admitted spaces, `/` and `.` -- prose in `detail`, a path in
#: `surface`, a command in `status`. Then per-field *patterns*, which admitted
#: `PRIVATE_COHORT_ALPHA_SEVEN`: a legal identifier, no digits, so it satisfies
#: every identifier rule and never reads as opaque. Syntax is not provenance.
#: Membership of a set written down here is.

#: The events this repository emits, from the `log_event` call sites.
_ARCHIVE_EVENTS = frozenset(
    {
        "unhandled_exception",
        "http_request",
        "compute_ssh_command",
        "compute_scp_upload",
        "compute_scp_download",
    }
)

#: The surfaces passed to `record_diagnostic`, from its call sites. Anything
#: else is fingerprinted -- including `jobs:_run:<job id>`, whose variable half
#: is an internal id with no business in a shared archive.
_ARCHIVE_SURFACES = frozenset(
    {
        "agent:pending_env",
        "artifact_refs:materialise",
        "artifact_refs:read",
        "artifacts:restore",
        "artifacts:upload:stage",
        "artifacts:write",
        "cell:attempt",
        "compute:provider",
        "compute:refresh",
        "connector:call",
        "jobs:submit",
        "kernel:restart_after_install",
        "web",
        "web:turn",
        # `openai4s run`'s crash record (CLI-33).
        "cli:run",
        "unknown",
    }
)
_ARCHIVE_LEVELS = frozenset(
    {"debug", "info", "warning", "warn", "error", "critical", "fatal"}
)
_ARCHIVE_STATUSES = frozenset(
    {"ok", "unavailable", "degraded", "failed", "skipped", "partial", "unknown"}
)


def _v_number(value: Any) -> Any:
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


def _v_bool(value: Any) -> Any:
    return value if isinstance(value, bool) else None


def _exact_str(value: Any) -> bool:
    """`type(x) is str`, deliberately not `isinstance`.

    A `str` subclass is accepted by `isinstance` and may define `__eq__`,
    `__hash__`, `lower`, `__str__` and `encode`. Every one of those is a method
    the *value* owns, so a membership test downstream of an `isinstance` gate
    asks the attacker whether it is allowed — and it says yes, while the JSON
    encoder writes the real buffer. Measured: an `Alias(str)` whose content was
    a private phrase and whose `__eq__` claimed to be `Darwin` reached the
    archive as both a value and a key.

    So the exact type is checked *first*, before any membership, hash,
    equality, fingerprint, encode or lower.
    """
    return type(value) is str


def _v_enum(allowed: frozenset) -> Any:
    """Membership, returning the repository's own literal.

    Returning the *input* is what lets a subclass through even once the type
    check is right: the object itself travels onward and something downstream
    writes its buffer. Returning the source literal makes that unreachable
    rather than merely caught.
    """
    canonical = {str(item): str(item) for item in allowed}

    def check(value: Any) -> Any:
        if not _exact_str(value):
            return None
        return canonical.get(value)

    return check


def _v_lower_enum(allowed: frozenset) -> Any:
    canonical = {str(item): str(item) for item in allowed}

    def check(value: Any) -> Any:
        # `value.lower()` is the value's own method; call it only after the
        # exact-type check has established there is no override.
        if not _exact_str(value):
            return None
        return canonical.get(value.lower())

    return check


def _v_identity(value: Any) -> Any:
    """A variable id: never kept, always fingerprinted, never dropped.

    Request and correlation ids ARE server-generated in the daemon, which makes
    keeping a value that matches the server's own 16-hex shape tempting. But
    the archive reads them out of `app.out`, and a line in a file can carry any
    string of that shape -- a 16- or 32-hex secret among them. Dropping them
    would lose the one thing tying a bundle to a ticket; the fingerprint keeps
    that, because support can fingerprint the id the user quotes and match.
    """
    if not _exact_str(value) or not value:
        return None
    return f"<redacted:{fingerprint(value)}>"


def _v_type_name(value: Any) -> Any:
    from openai4s.server.errors import _KNOWN_EXCEPTIONS, UNKNOWN_TYPE_NAME

    if not _exact_str(value):
        return None
    for known in _KNOWN_EXCEPTIONS:
        if value == known:
            return str(known)
    return UNKNOWN_TYPE_NAME if value == UNKNOWN_TYPE_NAME else None


def _v_detail(value: Any) -> Any:
    """Exactly the one sentence, or nothing."""
    from openai4s.server.errors import DIAGNOSTIC_DETAIL

    if not _exact_str(value):
        return None
    return DIAGNOSTIC_DETAIL if value == DIAGNOSTIC_DETAIL else None


def _v_version(value: Any) -> Any:
    """Only the parsed numeric components, or nothing.

    A version is the one genuinely variable string here that is genuinely worth
    keeping, so it is *reduced* rather than matched: split on dots, keep the
    leading run of all-digit components. `3.12.13` keeps its meaning,
    `6.5.0-15-generic` becomes `6.5` (parsing stops at the first component that
    is not a number, rather than trying to salvage the rest), and
    `3.privatecohortalpha` becomes nothing.
    """
    if not _exact_str(value) or not value:
        return None
    parts: list[str] = []
    for chunk in value.split("."):
        if chunk.isdigit() and len(chunk) <= 6:
            parts.append(chunk)
        else:
            break
    return ".".join(parts) if parts else None


#: `platform.machine()` on the platforms this project supports.
_ARCHITECTURES = frozenset(
    {
        "x86_64",
        "amd64",
        "arm64",
        "aarch64",
        "i386",
        "i686",
        "armv7l",
        "armv6l",
        "ppc64le",
        "s390x",
        "riscv64",
        "",
    }
)
#: `platform.system()`.
_SYSTEMS = frozenset({"Darwin", "Linux", "Windows", "Java", ""})
#: `sys.platform`.
_SYS_PLATFORMS = frozenset(
    {"darwin", "linux", "win32", "cygwin", "aix", "freebsd", "openbsd", "netbsd", ""}
)
#: `SecretBroker` backend names.
_SECRET_BACKENDS = frozenset(
    {
        "none",
        "macos-keychain",
        "secret-service",
        "windows-dpapi",
        "env-injection",
        "plaintext-db",
        "memory",
        "",
    }
)


#: The posture knobs are a closed vocabulary, so they are an enum rather than a
#: token: the value comes from the process environment, which an operator can
#: set to anything, and echoing an unrecognised one back into a shared archive
#: is the same "it looked short enough" mistake in a smaller place. `(default)`
#: is the literal `security_posture` writes when the variable is unset.
_POSTURE_MODES = frozenset(
    {
        "(default)",
        "auto",
        "enforce",
        "off",
        "on",
        "keychain",
        "env",
        "plaintext",
        "allowlist",
        "ask",
        "deny",
        "allow",
        "0",
        "1",
        "true",
        "false",
        "yes",
        "no",
    }
)
_v_posture_mode = _v_enum(_POSTURE_MODES)
#: G-76: every reason `_resolved_kernel_network` can give (kept in step with
#: `security.egress_proxy.CELL_NETWORK_REASONS` by a test).
_KERNEL_NETWORK_REASONS = frozenset(
    {
        "raw_network_or_no_sandbox",
        "egress_off",
        "network_disabled",
        "team_mode",
        "seatbelt_loopback_proxy",
        "bubblewrap_unix_socket_bridge",
        "wsl_no_bridge",
        "unsupported_backend",
        "sandbox_setting_invalid",
        "sandbox_unavailable",
        "allowlist_needs_sandbox",
        "platform_unsupported",
    }
)
#: Its states (`CELL_NETWORK_STATES`), and `unknown` where it could not say.
_v_kernel_network = _v_enum(frozenset({"open", "proxy", "none", "no_cells", "unknown"}))


#: How many of the most recent top-level turns the bundle describes.
TURN_WINDOW = 20

#: Why a turn ended, as the Action Ledger's terminal event records it: the
#: Engine's own stops, an executor's (`plan`), the gateway's two fallbacks, the
#: model-call failures a stopped turn can be continued from, and the Auto Mode
#: budget refusals. A reason outside this set is counted as `other`; its text
#: never leaves.
_TURN_REASONS = frozenset(
    {
        "submitted",
        "max_turns",
        "cancelled",
        "no_progress",
        "plan",
        "unknown",
        "runtime_error",
        "llm_stream_timeout",
        "llm_stream_interrupted",
        "llm_deadline_exceeded",
        "llm_response_too_large",
        "budget_exhausted",
        "budget_measurement_unavailable",
        "loop_detected",
        "legacy_run_readonly",
        "other",
    }
)
#: `agent.progress_circuit.PROGRESS_REASONS`, plus `other`.
_PROGRESS_REASONS = frozenset(
    {
        "same_action",
        "same_target",
        "consecutive_malformed",
        "similar_tool_error",
        "long_text_repeat",
        "empty_reply_repeat",
        "announced_cell_repeat",
        "other",
    }
)
#: `llm.SUPPORTED_WIRES`, plus `unknown` for a provider this process cannot
#: resolve.
_WIRE_FAMILIES = frozenset({"openai", "anthropic", "gemini", "responses", "unknown"})
#: Why the ledger was not read. `interrupted_write` is the schema probe's code
#: for the same hot journal.
_TURN_SKIP_CODES = frozenset({"no_database", "no_ledger", "interrupted_write"})
#: A top-level frame's status as the frames table records it, plus `other`.
_FRAME_STATUSES = frozenset(
    {"processing", "done", "failed", "cancelled", "awaiting_user_response", "other"}
)
#: `doctor.OK` / `WARN` / `FAIL`.
_DOCTOR_VERDICTS = frozenset({"ok", "warn", "fail"})
_v_turn_reason = _v_enum(_TURN_REASONS)
_v_progress_reason = _v_enum(_PROGRESS_REASONS)
_v_wire_family = _v_enum(_WIRE_FAMILIES)


_ARCHIVE_FIELDS: dict[str, Any] = {
    "ts": _v_number,
    "event": _v_enum(_ARCHIVE_EVENTS),
    "level": _v_lower_enum(_ARCHIVE_LEVELS),
    "correlation_id": _v_identity,
    "request_id": _v_identity,
    "surface": _v_enum(_ARCHIVE_SURFACES),
    "exception": _v_type_name,
    "error_type": _v_type_name,
    # Re-fingerprinted, not checked for hex. A fingerprint *looks* like a safe
    # thing, which is exactly why this was the last field still judged by
    # shape -- and a line in `app.out` can put any 6-64 hex string there.
    # Fingerprinting is stable, so correlation survives.
    "error_class": _v_identity,
    "status": _v_lower_enum(_ARCHIVE_STATUSES),
    "detail": _v_detail,
    "fields_omitted": _v_number,
}


#: How an unstructured line is described when it cannot be quoted. Stable
#: labels, so two reports of the same failure look alike.
_ARCHIVE_LINE_CLASSES = (
    ("traceback", re.compile(r"^\s*Traceback \(most recent call last\)")),
    ("traceback_frame", re.compile(r'^\s+File "')),
    ("openai4s_notice", re.compile(r"^\[openai4s\]")),
    ("error", re.compile(r"(?i)\berror\b|^[A-Za-z_.]+Error\b")),
    ("warning", re.compile(r"(?i)\bwarn(ing)?\b")),
)


def _stable_repr(value: Any) -> str:
    """A fingerprint input that never depends on an object's own `__repr__`.

    `json.dumps(..., default=str)` used to stringify anything the encoder did
    not understand, which is the same "call str() and hope" the diagnostic
    record itself stopped doing -- an object whose `__repr__` returns a path
    and a command was rendered into the archive by the serializer.
    """
    if _exact_str(value):
        return value
    try:
        return f"{type(value).__module__}.{type(value).__qualname__}"
    except Exception:  # noqa: BLE001
        return "unknown"


def _archive_field(key: str, value: Any) -> Any:
    validator = _ARCHIVE_FIELDS.get(key)
    if validator is None:
        return f"<omitted:{fingerprint(_stable_repr(value))}>"
    checked = validator(value)
    if checked is None:
        return f"<omitted:{fingerprint(_stable_repr(value))}>"
    return checked


def _archive_structured(record: Mapping[str, Any]) -> dict:
    """A structured log line reduced to validated, bounded metadata."""
    out: dict[str, Any] = {}
    dropped = 0
    for key, value in record.items():
        if not _exact_str(key) or key not in _ARCHIVE_FIELDS:
            dropped += 1
            continue
        out[key] = _archive_field(key, value)
    if dropped:
        out["fields_omitted"] = dropped
    return out


def _classify_plain(line: str) -> str:
    for name, pattern in _ARCHIVE_LINE_CLASSES:
        if pattern.search(line):
            return name
    return "other"


def _archive_plain(lines: list[str]) -> list[str]:
    """A plain log line is never shared verbatim.

    `app.out` is the daemon's entire stdout and stderr: every `print`, every
    `traceback.print_exc`, every dependency's chatter. There is no pattern set
    that makes arbitrary text safe -- the canary matrix that produced this
    change had an English sentence, a `/srv` path and a shell command survive
    every scrubber in the module. So the archive carries what can be counted
    and classified instead of what someone hoped could be scrubbed: how many
    lines there were, of what kind, and a fingerprint that still ties two
    reports of the same failure together.
    """
    counts: dict[str, int] = {}
    for line in lines:
        counts[_classify_plain(line)] = counts.get(_classify_plain(line), 0) + 1
    out = [
        json.dumps(
            {
                "archive_note": "unstructured lines are summarised, never shared",
                "lines": len(lines),
                "classes": dict(sorted(counts.items())),
                "fingerprint": fingerprint("\n".join(lines)),
            },
            ensure_ascii=False,
        )
    ]
    return out


def _safe_error_type(exc: BaseException) -> str:
    """The same category rule the rest of the boundary uses."""
    from openai4s.server.errors import safe_type_name

    return safe_type_name(exc)


def _safe_read_tail(path: Path, limit: int = 512 * 1024) -> str:
    """The last `limit` bytes of a log, reduced to what is safe to share.

    Two layers, and the distinction matters. `redact`/`redact_text`/
    `redact_identities`/`redact_url` still run first -- they are what make the
    *local* operator log safer to read, and nothing here reduces its richness
    on disk. This function is the second layer, and it is the one standing
    between a user's disk and a public issue tracker, so it is deny-by-default
    rather than pattern-based.
    """
    try:
        size = path.stat().st_size
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            if size > limit:
                handle.seek(size - limit)
                handle.readline()  # discard the partial first line
            lines = handle.readlines()
    except OSError as e:
        # `str(e)` on an OSError names the path it failed on, and this string
        # goes straight into the archive.
        return json.dumps(
            {
                "archive_note": "log could not be read",
                "error_type": _safe_error_type(e),
            }
        )
    out: list[str] = []
    plain: list[str] = []
    for line in lines:
        stripped = line.rstrip("\n")
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            plain.append(stripped)
            continue
        if not isinstance(parsed, dict):
            plain.append(stripped)
            continue
        scrubbed = redact_identities(
            json.dumps(redact(_archive_structured(parsed)), ensure_ascii=False)
        )
        out.append(redact_text(scrubbed))
    out.extend(_archive_plain(plain) if plain else [])
    return "\n".join(out)


#: The report is built to a declared shape rather than walked generically.
#:
#: A generic walk has to answer "is this value safe" with one rule, and that is
#: the question that cannot be answered without knowing the field: a 35-char
#: token and a version string are the same shape. So the schema names what may
#: appear, and everything else is counted rather than rendered. Nothing here
#: calls `str()` or `repr()` on a value or a key -- an object the encoder does
#: not understand is dropped, not stringified, because `default=str` was
#: exactly that bypass.
_REPORT_SCHEMA: dict[str, Any] = {
    "environment": {
        "python": _v_version,
        "platform": _v_enum(_SYSTEMS),
        "release": _v_version,
        "machine": _v_enum(_ARCHITECTURES),
        "openai4s": _v_version,
        "wsl": _v_bool,
    },
    "security": {
        "permissions": {
            "supported": _v_bool,
            "platform": _v_enum(_SYS_PLATFORMS),
            "data_dir_owner_only": _v_bool,
            "db_owner_only": _v_bool,
            "status": _v_lower_enum(_ARCHIVE_STATUSES),
            "error_type": _v_type_name,
        },
        "schema": {
            "code": _v_enum({"future_schema", "upgrade_pending", "interrupted_write"}),
            "version": _v_number,
            "expected": _v_number,
            "current": _v_bool,
            # Counts, not rows (`_applied_summary`). The name in each row is
            # text from a table this archive does not own, so it could only
            # travel fingerprinted -- 43 rows of `<redacted:…>` were most of
            # the report and said less than these numbers do.
            "applied": {
                "count": _v_number,
                "first": _v_number,
                "last": _v_number,
                "missing": _v_number,
                "checksum_mismatches": _v_number,
                "last_applied_at": _v_number,
            },
            "status": _v_lower_enum(_ARCHIVE_STATUSES),
            "error_type": _v_type_name,
        },
        "secret_store": {
            "mode": _v_posture_mode,
            "backend": _v_enum(_SECRET_BACKENDS),
            "secure": _v_bool,
            "persistent": _v_bool,
            "status": _v_lower_enum(_ARCHIVE_STATUSES),
            "error_type": _v_type_name,
        },
        "kernel_sandbox": _v_posture_mode,
        "compute_confinement": _v_posture_mode,
        "secret_store_mode": _v_posture_mode,
        "egress": _v_posture_mode,
        "structured_logs": _v_posture_mode,
        # SET-3: what those knobs resolve to (`passive_security_posture`).
        "resolved": {
            "kernel_sandbox": {
                "mode": _v_enum(frozenset({"auto", "enforce", "off", "invalid"})),
                "backend": _v_enum(frozenset({"seatbelt", "bubblewrap", "none"})),
                "self_test": _v_enum(frozenset({"not_run", "failed"})),
            },
            "egress": {"mode": _v_enum(frozenset({"allowlist", "ask", "off"}))},
            # G-76: what a new local kernel's Cells can reach.
            "kernel_network": {
                "state": _v_kernel_network,
                "reason": _v_enum(_KERNEL_NETWORK_REASONS | {"unknown"}),
                "if_self_test_fails": _v_kernel_network,
            },
            "secret_store": {
                "mode": _v_enum(
                    frozenset({"auto", "keychain", "env", "plaintext", "invalid"})
                ),
                "backend": _v_enum(_SECRET_BACKENDS | {"not_resolved"}),
                "secure": _v_bool,
            },
        },
    },
    # Counts keyed by the codes themselves, so the schema is the allowlist: a
    # key outside these sets is counted in `fields_omitted`, never rendered.
    "agent_turns": {
        "status": _v_lower_enum(_ARCHIVE_STATUSES),
        "code": _v_enum(_TURN_SKIP_CODES),
        "error_type": _v_type_name,
        "window": _v_number,
        "terminals": _v_number,
        "reasons": {reason: _v_number for reason in sorted(_TURN_REASONS)},
        "progress_reasons": {reason: _v_number for reason in sorted(_PROGRESS_REASONS)},
        "wires": {wire: _v_number for wire in sorted(_WIRE_FAMILIES)},
        "latest": {
            "reason": _v_turn_reason,
            "progress_reason": _v_progress_reason,
            "wire": _v_wire_family,
        },
        "frames": {status: _v_number for status in sorted(_FRAME_STATUSES)},
    },
    # `openai4s doctor`'s verdict per check (the CLI bundle only). The names
    # are doctor's own probe list, so a check added there travels without an
    # edit here; its detail text never does.
    "doctor": {
        "status": _v_enum(_DOCTOR_VERDICTS),
        "checks": {
            name: _v_enum(_DOCTOR_VERDICTS) for name, _probe in doctor_mod._CHECKS
        },
    },
}


def _archive_to_schema(value: Any, schema: Any) -> tuple[Any, int]:
    """Project `value` onto `schema`. Returns the value and how much was cut."""
    dropped = 0
    if isinstance(schema, dict):
        if not isinstance(value, Mapping):
            return None, 1
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not _exact_str(key) or key not in schema:
                # Never `str(key)`: a mapping key can be an object whose
                # `__str__` this report does not own.
                dropped += 1
                continue
            projected, cut = _archive_to_schema(item, schema[key])
            dropped += cut
            if projected is not None:
                out[key] = projected
        if dropped:
            out["fields_omitted"] = dropped
        return out, 0
    if isinstance(schema, list):
        if not isinstance(value, (list, tuple)):
            return None, 1
        items = []
        for item in value:
            projected, cut = _archive_to_schema(item, schema[0])
            dropped += cut
            if projected is not None:
                items.append(projected)
        return items, dropped
    checked = schema(value)
    return (checked, 0) if checked is not None else (None, 1)


def archive_safe(report: Mapping[str, Any]) -> dict:
    """The shareable projection of the in-process report."""
    projected, _dropped = _archive_to_schema(report, _REPORT_SCHEMA)
    return projected if isinstance(projected, dict) else {}


def environment_report() -> dict:
    """Versions and platform. No paths that reveal a home directory."""
    return {
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "openai4s": _version(),
        "wsl": _is_wsl(),
    }


def _version() -> str:
    """This install's version: its metadata, else the package's own literal.

    `importlib.metadata` needs the dist-info an installer writes, and a tree
    run in place -- or a bundle that ships the package without one -- has
    none. The `unknown` returned then is not a version, so `_v_version`
    dropped it, and a WSL user's bundle arrived without the one fact support
    asks for first, visible only as `environment.fields_omitted: 1`.
    `openai4s.__version__` is the number the release bumps, and it ships with
    the code that is actually running.
    """
    try:
        from importlib.metadata import version

        return version("openai4s")
    except Exception:  # noqa: BLE001 - a missing version must not break support
        pass
    try:
        from openai4s import __version__
    except Exception:  # noqa: BLE001
        return "unknown"
    return __version__ if _exact_str(__version__) and __version__ else "unknown"


#: The kernel's build banner. A module attribute so a test can point it at a
#: file it controls.
_PROC_VERSION = Path("/proc/version")


def _is_wsl() -> bool:
    """Whether this Linux kernel is WSL's.

    The release says so -- `6.6.87.2-microsoft-standard-WSL2` on WSL 2,
    `4.4.0-19041-Microsoft` on WSL 1 -- and so does `/proc/version`. But a
    release leaves the machine as its numeric prefix only, `6.6.87`, which is
    all `_v_version` should keep of free text, so a WSL report read like any
    other Linux host. Only this answer is added; the strings it was read from
    stay here. A container on Docker Desktop's WSL 2 backend runs on that
    kernel, and reports true as well.
    """
    if platform.system() != "Linux":
        return False
    if "microsoft" in platform.release().lower():
        return True
    try:
        with _PROC_VERSION.open("r", encoding="utf-8", errors="replace") as handle:
            banner = handle.read(4096)
    except OSError:
        return False
    return "microsoft" in banner.lower()


def _probe_failure(exc: BaseException) -> dict:
    """What a failed posture probe is allowed to say in a shareable report."""
    from openai4s.server.errors import safe_type_name

    return {"status": "unavailable", "error_type": safe_type_name(exc)}


def passive_security_posture(cfg: Any) -> dict:
    """Env knobs plus permission stats. Does not open the Store.

    `security_posture()` still probes schema and the secret broker for the
    CLI bundle, which needs the live answer. A page-load GET cannot: opening
    the database is a business write on a fresh install (and a WAL touch on
    an existing one). Schema and broker state therefore stay off this path.
    """
    report: dict[str, Any] = {}
    try:
        from openai4s.security.permissions import posture

        report["permissions"] = posture(Path(cfg.data_dir), Path(cfg.db_path))
    except Exception as e:  # noqa: BLE001
        report["permissions"] = _probe_failure(e)
    for name, env in (
        ("kernel_sandbox", "OPENAI4S_KERNEL_SANDBOX"),
        ("compute_confinement", "OPENAI4S_COMPUTE_CONFINEMENT"),
        ("secret_store_mode", "OPENAI4S_SECRET_STORE"),
        ("egress", "OPENAI4S_EGRESS"),
        ("structured_logs", "OPENAI4S_STRUCTURED_LOGS"),
    ):
        report[name] = os.environ.get(env, "(default)")
    report["resolved"] = {
        "kernel_sandbox": _resolved_sandbox(),
        "egress": _resolved_egress(),
        "kernel_network": _resolved_kernel_network(),
        "secret_store": _resolved_secret_store(cfg),
    }
    return report


def _resolved_sandbox(
    platform_name: str | None = None, which: Any = None
) -> dict[str, str]:
    """SET-3: the kernel sandbox the knob resolves to, without running it.

    The mode as the kernel reads it, and the backend binary it would use
    (a `which` lookup, no child process). The self-test is the kernel's own
    and needs a child process, so it is ``not_run`` here -- "Run checks"
    runs it -- unless this daemon's last one for that backend failed. That is
    the evidence `_resolved_kernel_network` goes by too.
    """
    import shutil

    from openai4s.kernel.constraints import expected_posture
    from openai4s.security import sandbox

    try:
        mode = sandbox._sandbox_mode(None)
    except sandbox.SandboxConfigurationError:
        return {"mode": "invalid", "backend": "none", "self_test": "not_run"}
    if mode == "off":
        return {"mode": "off", "backend": "none", "self_test": "not_run"}
    platform_name = platform_name or sys.platform
    which = which or shutil.which
    backend, _executable, _detail = sandbox._detect_backend(
        platform_name=platform_name, which=which
    )
    posture = expected_posture(platform=platform_name, which=which)
    self_test = "failed" if posture["self_test_passed"] is False else "not_run"
    return {"mode": mode, "backend": backend or "none", "self_test": self_test}


def _resolved_egress() -> dict[str, str]:
    """SET-3: the egress mode application requests are held to."""
    from openai4s.egress import egress_mode

    return {"mode": egress_mode()}


def _resolved_kernel_network() -> dict[str, str]:
    """G-76: what the Cells of a kernel nobody has started yet will reach.

    Configuration and what this daemon has already seen, like
    ``_resolved_sandbox``: ``proxy`` (Seatbelt, or bubblewrap through its
    bridge; single-user, not WSL, egress mode not off), ``none`` (team mode,
    WSL, egress off, network disabled), ``open`` (no enforced sandbox, or raw
    network allowed) or ``no_cells`` (the kernel does not start, or refuses
    every Cell), each with its reason. ``if_self_test_fails`` is the state
    where the sandbox's self-test fails when the kernel starts. A running
    kernel's measured answer is its sandbox status.
    """
    from openai4s.security.egress_proxy import expected_cell_network

    try:
        return dict(expected_cell_network())
    except Exception:  # noqa: BLE001 - a passive read never fails the page
        return dict.fromkeys(("state", "reason", "if_self_test_fails"), "unknown")


def _resolved_secret_store(cfg: Any) -> dict[str, Any]:
    """SET-3: the credential store this daemon resolved, if it has.

    Resolving a broker runs a keychain round trip and needs the Store, so a
    page-load read does neither: it reads the broker the daemon's own Store
    already resolved (`Store.secrets`), and says ``not_resolved`` otherwise.
    """
    from openai4s.security.secret_broker import SecretBrokerError
    from openai4s.security.secret_broker import _mode as secret_mode

    try:
        mode = secret_mode()
    except SecretBrokerError:
        mode = "invalid"
    try:
        from openai4s.store import open_store

        store = open_store(Path(cfg.db_path))
        broker = getattr(store, "_secret_broker", None) if store is not None else None
        posture = broker.posture() if broker is not None else None
    except Exception:  # noqa: BLE001 - a passive read never fails the page
        posture = None
    if not isinstance(posture, Mapping) or not _exact_str(posture.get("backend")):
        return {"mode": mode, "backend": "not_resolved"}
    return {
        "mode": mode,
        "backend": posture["backend"],
        "secure": posture.get("secure") is True,
    }


def security_posture(cfg: Any) -> dict:
    """Every boundary's self-reported state, in one place.

    Assembled from the same functions the runtime uses, not a separate summary:
    a posture that could disagree with the code would be worse than none, since
    it would be believed.
    """
    # The passive projection is the base: the same permission stats and the
    # same env knobs, so the CLI bundle and the web GET cannot disagree about
    # a knob one of them forgot. (`_probe_failure` on a failed permissions
    # probe: `str(e)` here once landed in `report.json` -- path, command and
    # all -- and the type is the part that is bounded and actionable.)
    report: dict[str, Any] = passive_security_posture(cfg)
    store = None
    try:
        from openai4s.doctor import unopened_database
        from openai4s.storage.migrations import SCHEMA_VERSION

        # Opening the Store is not a read: on a database older than this
        # release it is the upgrade, and this bundle is what someone whose
        # upgrade is pending or failed attaches to a report. The version is
        # read the read-only way, and a database the open would upgrade (or
        # whose version cannot be read without that open) is left closed.
        unopened = unopened_database(cfg)
        if unopened is not None and unopened.get("error") is not None:
            # The refusal the open would have raised, recorded without it.
            raise unopened["error"]
        if unopened is not None:
            report["schema"] = {
                "status": "skipped",
                "code": unopened["reason"],
                "expected": unopened.get("supported_schema_version", SCHEMA_VERSION),
                "current": False,
            }
            if "schema_version" in unopened:
                report["schema"]["version"] = unopened["schema_version"]
            report["secret_store"] = {"status": "skipped"}
        else:
            from openai4s.store import get_store

            store = get_store(cfg.db_path)
            state = store.schema_state()
            state["applied"] = _applied_summary(state.get("applied"))
            report["schema"] = state
    except Exception as e:  # noqa: BLE001
        # The database never opened, so neither probe below it ran. Both keys
        # record that same failure rather than one of them going missing.
        report["schema"] = _probe_failure(e)
        from openai4s.storage.migrations import FutureSchemaError

        if isinstance(e, FutureSchemaError):
            report["schema"].update(
                code=e.code,
                version=e.actual_version,
                expected=e.supported_version,
                current=False,
            )
        report["secret_store"] = _probe_failure(e)
    if store is not None:
        # Its own clause, deliberately: `store.secrets` resolves a SecretBroker,
        # which fails closed on a host with no secure store -- every headless
        # Linux server without libsecret, every container. Sharing the schema
        # probe's `except` meant that on exactly the hosts an operator runs
        # `doctor` on, an absent secret store overwrote a schema state that had
        # already been read successfully, so the report blamed the schema probe
        # for the secret store's absence and dropped `secret_store` entirely --
        # a misattributed failure in the one file the bundle always ships.
        try:
            report["secret_store"] = store.secrets.posture()
        except Exception as e:  # noqa: BLE001
            report["secret_store"] = _probe_failure(e)
    return report


def _applied_summary(rows: Any) -> dict:
    """Which migrations a database has run, as numbers only.

    Each row's checksum is derived from its name and version
    (`migrations.checksum`), so a row whose checksum does not match was
    written by different code -- the one fact a fingerprinted name could not
    show. `missing` counts versions absent between the first and the last.
    """
    from openai4s.storage.migrations import checksum

    versions: list[int] = []
    mismatched = 0
    latest_at = None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        version = row.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            continue
        versions.append(version)
        name = row.get("name")
        recorded = row.get("checksum")
        if not (
            _exact_str(name)
            and _exact_str(recorded)
            and recorded == checksum(name, str(version))
        ):
            mismatched += 1
        applied_at = _v_number(row.get("applied_at"))
        if applied_at is not None and (latest_at is None or applied_at > latest_at):
            latest_at = applied_at
    summary: dict[str, Any] = {
        "count": len(versions),
        "checksum_mismatches": mismatched,
    }
    if versions:
        first, last = min(versions), max(versions)
        summary.update(
            first=first, last=last, missing=(last - first + 1) - len(set(versions))
        )
    if latest_at is not None:
        summary["last_applied_at"] = latest_at
    return summary


def turn_stop_report(cfg: Any, *, window: int = TURN_WINDOW) -> dict:
    """How the most recent top-level turns ended, as closed-set codes.

    A bundle attached to "it stopped after two steps" carried postures,
    versions and log-line counts, and nothing about the stop, so the only way
    to learn why was the database this bundle rightly refuses to ship. The
    Action Ledger records every turn's terminal -- its `reason` and, for a
    no-progress stop, the circuit's `progress_reason` -- so those are counted
    here, with the wire family each turn's provider speaks. A code outside the
    sets written down in this module is counted as `other`; the provider id
    and the model name are not reported at all, because an operator names both.

    Only turns whose frame has no parent are counted: a delegated child records
    its own terminals under its own frame, and one fan-out would otherwise push
    the user's own turns out of the window.

    The database is read through a `mode=ro` handle, the way the schema probe
    reads the version, so this cannot upgrade, recover or otherwise write it. A
    hot journal is left for the read-write open that replays it.
    """
    import sqlite3
    import stat

    from openai4s.storage.migrations import _is_readonly_refusal

    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        window = TURN_WINDOW
    db_path = getattr(cfg, "db_path", None)
    if db_path is None:
        return {"status": "skipped", "code": "no_database"}
    path = Path(db_path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return {"status": "skipped", "code": "no_database"}
    except OSError as e:
        return _probe_failure(e)
    if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
        return {"status": "skipped", "code": "no_database"}
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    except Exception as e:  # noqa: BLE001
        return _probe_failure(e)
    try:
        rows = _ledger_terminals(connection, window)
        frames = _frame_statuses(connection, window) if rows is not None else None
    except sqlite3.OperationalError as e:
        if _is_readonly_refusal(e):
            return {"status": "skipped", "code": "interrupted_write"}
        return _probe_failure(e)
    except Exception as e:  # noqa: BLE001
        return _probe_failure(e)
    finally:
        connection.close()
    if rows is None:
        return {"status": "skipped", "code": "no_ledger"}
    report = _count_terminals(rows, window)
    if frames:
        report["frames"] = frames
    return report


def _frame_statuses(connection: Any, window: int) -> dict[str, int]:
    """How the newest top-level frames (sessions, `openai4s run`s) stand.

    A run that failed before its turn recorded a terminal -- a provider that
    answered 401, a Ctrl-C -- leaves no ledger row, so it was absent from the
    terminal counts above: the bundle attached to "run crashed" did not show
    the crash. The frame row still says `failed` / `cancelled`.
    """
    counts: dict[str, int] = {}
    for (status,) in connection.execute(
        "SELECT status FROM frames WHERE parent_id IS NULL "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (window,),
    ):
        key = status if _exact_str(status) and status in _FRAME_STATUSES else "other"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _ledger_terminals(connection: Any, window: int) -> list[tuple[Any, Any]] | None:
    """`(provider, terminal payload)` for the newest top-level terminals.

    None when the database predates the Action Ledger.
    """
    tables = {
        name
        for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('action_groups', 'action_events', 'frames')"
        )
    }
    if tables != {"action_groups", "action_events", "frames"}:
        return None
    groups = connection.execute(
        "SELECT g.group_id, g.provider FROM action_groups AS g "
        "LEFT JOIN frames AS f ON f.frame_id = g.root_frame_id "
        "WHERE g.kind = 'terminal' AND f.parent_id IS NULL "
        "ORDER BY g.created_at DESC, g.rowid DESC LIMIT ?",
        (window,),
    ).fetchall()
    payloads: dict[Any, Any] = {}
    if groups:
        marks = ",".join("?" for _ in groups)
        for group_id, result in connection.execute(
            "SELECT group_id, result FROM action_events WHERE group_id IN ("
            + marks
            + ") ORDER BY group_id, sequence",
            [group_id for group_id, _provider in groups],
        ):
            payloads.setdefault(group_id, result)
    return [(provider, payloads.get(group_id)) for group_id, provider in groups]


def _terminal_payload(raw: Any) -> dict:
    if not _exact_str(raw):
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _wire_family(provider: Any) -> str:
    """The wire a ledger row's provider speaks -- never the provider id.

    A custom provider is named by its operator, so the id is free text; the
    wire it was registered with is one of the few adapters this repository
    ships. A provider this process cannot resolve is `unknown`, not guessed
    from its name.
    """
    if not _exact_str(provider) or not provider:
        return "unknown"
    try:
        from openai4s.llm.registry import provider_spec

        wire = provider_spec(provider).get("wire")
    except Exception:  # noqa: BLE001 - an unresolvable provider is a finding
        return "unknown"
    return _v_wire_family(wire) or "unknown"


def _count_terminals(rows: list[tuple[Any, Any]], window: int) -> dict:
    reasons: dict[str, int] = {}
    progress_reasons: dict[str, int] = {}
    wires: dict[str, int] = {}
    wire_of: dict[str, str] = {}
    latest: dict[str, str] | None = None
    for provider, raw in rows:
        payload = _terminal_payload(raw)
        reason = _v_turn_reason(payload.get("reason")) or "other"
        reasons[reason] = reasons.get(reason, 0) + 1
        entry = {"reason": reason}
        if payload.get("progress_reason") is not None:
            progress = _v_progress_reason(payload.get("progress_reason")) or "other"
            progress_reasons[progress] = progress_reasons.get(progress, 0) + 1
            entry["progress_reason"] = progress
        key = provider if _exact_str(provider) else ""
        if key not in wire_of:
            wire_of[key] = _wire_family(provider)
        wires[wire_of[key]] = wires.get(wire_of[key], 0) + 1
        entry["wire"] = wire_of[key]
        if latest is None:
            latest = entry
    report: dict[str, Any] = {"status": "ok", "window": window, "terminals": len(rows)}
    for name, counts in (
        ("reasons", reasons),
        ("progress_reasons", progress_reasons),
        ("wires", wires),
    ):
        if counts:
            report[name] = dict(sorted(counts.items()))
    if latest is not None:
        report["latest"] = latest
    return report


def rotate_log(
    path: Path, *, max_bytes: int = LOG_MAX_BYTES, keep: int = LOG_KEEP
) -> bool:
    """Roll `path` when it exceeds `max_bytes`, keeping `keep` generations.

    Returns True if a rotation happened. Oldest generation is deleted, which is
    the retention policy: bounded by construction rather than by someone
    remembering to prune.
    """
    try:
        if not path.exists() or path.stat().st_size <= max_bytes:
            return False
    except OSError:
        return False
    try:
        oldest = path.with_suffix(path.suffix + f".{keep}")
        if oldest.exists():
            oldest.unlink()
        for index in range(keep - 1, 0, -1):
            src = path.with_suffix(path.suffix + f".{index}")
            if src.exists():
                src.rename(path.with_suffix(path.suffix + f".{index + 1}"))
        path.rename(path.with_suffix(path.suffix + ".1"))
    except OSError:
        return False
    return True


class BundleTooLarge(Exception):
    """The archive would exceed the web bundle cap. Never sent to a client."""


class _CappedIO:
    """A seekable binary file that refuses to grow past `limit` bytes."""

    def __init__(self, fh: BinaryIO, limit: int) -> None:
        self._fh = fh
        self._limit = limit
        self.bytes_written = 0

    def write(self, data: bytes) -> int:  # noqa: D401 - file-like
        n = len(data)
        self.bytes_written += n
        if self.bytes_written > self._limit:
            raise BundleTooLarge(f"diagnostic bundle exceeds {self._limit} bytes")
        return self._fh.write(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._fh.seek(offset, whence)

    def tell(self) -> int:
        return self._fh.tell()

    def flush(self) -> None:
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:
        return self._fh.read(n)

    @property
    def name(self) -> str:
        return str(getattr(self._fh, "name", ""))


def _populate_bundle(
    cfg: Any, bundle: zipfile.ZipFile, *, doctor_report: Mapping | None = None
) -> dict[str, Any]:
    """Write the deny-by-default archive into an open ZipFile."""
    data_dir = Path(cfg.data_dir)
    included: list[str] = []
    excluded: list[dict[str, str]] = []
    report: dict[str, Any] = {
        "environment": environment_report(),
        "security": security_posture(cfg),
        "agent_turns": turn_stop_report(cfg),
    }
    if doctor_report is not None:
        # Verdicts only. `kernel_sandbox: "(default)"` above is the knob; the
        # `isolation` verdict is whether the sandbox actually held.
        report["doctor"] = {
            "status": doctor_report.get("status"),
            "checks": {
                check.get("name"): check.get("status")
                for check in doctor_report.get("checks") or []
                if isinstance(check, Mapping) and _exact_str(check.get("name"))
            },
        }
    # `default=str` rendered any object the encoder did not understand,
    # which is the same "call str() and hope" the diagnostic record
    # stopped doing. `archive_safe` reduces the structure first, so by
    # the time json sees it every leaf is already a validated scalar.
    bundle.writestr("report.json", json.dumps(archive_safe(report), indent=2))
    included.append("report.json")
    logs_dir = data_dir / "logs"
    if logs_dir.is_dir():
        collected = {
            path for pattern in _LOG_PATTERNS for path in logs_dir.glob(pattern)
        }
        # Numbered by the archive, never named after the file on disk. A
        # log's *name* is attacker-influenced the moment anything writes
        # one named after a token, and it lands in two places no content
        # scrubber looks: the ZIP member name and the MANIFEST listing it.
        for index, log in enumerate(sorted(collected), start=1):
            if not log.is_file():
                continue
            member = f"logs/log-{index:04d}.json"
            bundle.writestr(member, _safe_read_tail(log))
            included.append(member)
    for name in _NEVER_COLLECT:
        if (data_dir / name).exists():
            excluded.append(
                {"path": name, "reason": "may contain research data or credentials"}
            )
    bundle.writestr(
        "MANIFEST.json",
        json.dumps({"included": included, "excluded": excluded}, indent=2),
    )
    return {"included": included, "excluded": excluded}


def _harden(path: Path) -> None:
    try:
        from openai4s.security.permissions import harden_file

        harden_file(path)
    except Exception:  # noqa: BLE001 - hardening is best-effort
        pass


def build_bundle(
    cfg: Any, destination: Path, *, doctor_report: Mapping | None = None
) -> dict:
    """Write a redacted diagnostic zip. Returns a manifest of what went in.

    The CLI destination is caller-chosen. The web path must not take a
    destination: it uses `write_bundle_file` on a process-owned temp file.
    ``doctor_report`` is `doctor.report()`'s result; only its verdicts go in.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as bundle:
        result = _populate_bundle(cfg, bundle, doctor_report=doctor_report)
    _harden(destination)
    return {"path": str(destination), **result}


def write_bundle_file(
    cfg: Any, path: Path, *, max_bytes: int = BUNDLE_MAX_BYTES
) -> dict:
    """Write a capped archive to `path`. Raises `BundleTooLarge` over `max_bytes`.

    `path` is created by the caller (a temp file the HTTP handler will
    unlink on every exit, including client disconnect). This function
    never chooses a user-supplied location.
    """
    target = Path(path)
    with target.open("w+b") as handle:
        capped = _CappedIO(handle, max_bytes)
        with zipfile.ZipFile(capped, "w", zipfile.ZIP_DEFLATED) as bundle:
            result = _populate_bundle(cfg, bundle)
    _harden(target)
    return {"path": str(target), **result}


__all__ = [
    "BUNDLE_FILENAME",
    "BUNDLE_MAX_BYTES",
    "BUNDLE_TEMP_PREFIX",
    "BundleTooLarge",
    "LOG_KEEP",
    "LOG_MAX_BYTES",
    "TURN_WINDOW",
    "archive_safe",
    "build_bundle",
    "environment_report",
    "passive_security_posture",
    "rotate_log",
    "security_posture",
    "turn_stop_report",
    "write_bundle_file",
]
