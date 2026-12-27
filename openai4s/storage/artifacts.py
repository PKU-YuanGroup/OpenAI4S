"""Artifact, version, environment, and lineage persistence.

The repository shares its owning ``Store`` connection and re-entrant lock.  A
few callbacks are deliberately late-bound by the Store facade: the legacy
methods called ``self.get_artifact()``, ``self.get_frame()``, ``self._exec()``,
and related helpers dynamically, so wiring lambdas preserves monkeypatch and
subclass behavior instead of freezing bound methods during construction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
import zlib
from pathlib import Path
from typing import Any, Callable, Iterator

# The restore refusal type, imported rather than duplicated: these three
# raises are author-written refusals on the same restore transaction the
# service owns, and the caller distinguishes them from an OS-layer failure
# by type. `artifact_restore` imports nothing from storage, so this is a
# leaf dependency rather than a cycle.
from openai4s.artifact_restore import ArtifactRestoreRefused
from openai4s.storage.artifact_observations import (
    CAPTURE_KIND_HEAD_CHECKSUM_REUSED,
    CAPTURE_KIND_SAME_CELL_MERGE,
    CAPTURE_KIND_VERSION_CREATED,
    MAX_DELIVERY_OBSERVATIONS,
    ArtifactObservationRepository,
)
from openai4s.storage.frames import visible_session_clause
from openai4s.storage.like import like_contains

#: Human file categories for the Files filter (ART-12), in precedence order:
#: a file belongs to the first category whose extension or content-type prefix
#: matches, and ``other`` is everything none of them claims. The workbench
#: applies the same table (``frontend/src/features/artifacts/files-index.ts``).
ARTIFACT_KINDS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "table",
        ("csv", "tsv", "tab", "xlsx", "xls", "parquet", "feather", "arrow"),
        (
            "text/csv",
            "text/tab-separated-values",
            "application/vnd.openxmlformats-officedocument.spreadsheetml",
            "application/vnd.ms-excel",
        ),
    ),
    (
        "image",
        ("png", "jpg", "jpeg", "gif", "webp", "svg", "tif", "tiff", "bmp"),
        ("image/",),
    ),
    (
        "report",
        (
            "md",
            "markdown",
            "rst",
            "pdf",
            "html",
            "htm",
            "docx",
            "doc",
            "tex",
            "ipynb",
            "txt",
            # H-28: a requested PowerPoint was listed as "other".
            "pptx",
            "ppt",
            "odp",
            "odt",
            "rtf",
        ),
        (
            "text/markdown",
            "application/pdf",
            "text/html",
            "application/x-ipynb+json",
            "application/vnd.openxmlformats-officedocument.presentationml",
            "application/vnd.ms-powerpoint",
        ),
    ),
    (
        "code",
        (
            "py",
            "r",
            "sh",
            "bash",
            "js",
            "ts",
            "sql",
            "jl",
            "m",
            "c",
            "cpp",
            "h",
            "java",
            "rs",
            "go",
            "yaml",
            "yml",
            "toml",
        ),
        ("text/x-python", "text/x-r", "application/x-sh"),
    ),
    # SCI-26: molecules, structures, sequences and alignments were all "other".
    (
        "structure",
        (
            "pdb",
            "cif",
            "mmcif",
            "ent",
            "xyz",
            "mol",
            "mol2",
            "sdf",
            "smi",
            "smiles",
            "fasta",
            "fa",
            "faa",
            "fna",
            "fastq",
            "fq",
            "aln",
            "a2m",
            "a3m",
            "sto",
            "stockholm",
            "gb",
            "gbk",
        ),
        ("chemical/",),
    ),
)
ARTIFACT_KIND_NAMES = tuple(name for name, _ext, _ct in ARTIFACT_KINDS) + ("other",)

#: H-28: how much of a PDF is read to tell a figure from a document.
_PDF_SNIFF_BYTES = 4 * 1024 * 1024
_PDF_PAGE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
#: R1-ART-2: the work is bounded. No pattern scans "from an opening to
#: wherever the closing is": with many openings and no closing that rescanned
#: the rest of the file once per opening (a 4 MB file took hours, holding the
#: GIL). Streams and text objects are found by one search for the opening and
#: one for the closing; only the first producer strings are read, each at most
#: 256 bytes deep; and the stream bodies searched for text (raw and inflated
#: together) stop at ``_PDF_SCAN_BUDGET`` bytes.
_PDF_STREAM_OPEN = re.compile(rb"stream\r?\n")
_PDF_STREAM_CLOSE = re.compile(rb"\r?\nendstream")
_PDF_TEXT_OPEN = re.compile(rb"\bBT\b")
_PDF_TEXT_SHOW = re.compile(rb"Tj|TJ|'|\"")
_PDF_PRODUCER = re.compile(rb"/(?:Producer|Creator)\s*\(([^)]{0,256})")
_PDF_PRODUCERS_READ = 16
_PDF_SCAN_BUDGET = 4 * _PDF_SNIFF_BYTES
#: Producers whose one-page PDF is a plot: its text is axis labels.
_PDF_PLOTTER = re.compile(
    rb"matplotlib|\bR\b|ggplot|cairo|plotly|kaleido|gnuplot|graphpad|prism|origin",
    re.IGNORECASE,
)


def kind_by_name(filename: str | None, content_type: str | None = None) -> str:
    """The first ``ARTIFACT_KINDS`` category the name or content type matches."""

    name = str(filename or "").lower()
    ctype = str(content_type or "").lower()
    for kind, extensions, prefixes in ARTIFACT_KINDS:
        if any(name.endswith("." + ext) for ext in extensions):
            return kind
        if any(ctype.startswith(prefix) for prefix in prefixes):
            return kind
    return "other"


def pdf_is_figure(path: str | Path) -> bool | None:
    """H-28: a one-page PDF with no text layer, or one a plotting library
    wrote, is a figure; anything else is a document. None when the file is
    not a readable PDF. Standard library only: the page count and whether any
    content stream (inflated where it is Flate-compressed) shows text."""

    try:
        # R1-ART-11: a version without a snapshot is read at its workspace
        # path, where a Cell can leave a FIFO; a plain open() waits forever
        # for a writer. Non-blocking, then only a regular file is read.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            head = handle.read(_PDF_SNIFF_BYTES)
    except OSError:
        return None
    if not head.startswith(b"%PDF"):
        return None
    if len(_PDF_PAGE.findall(head)) != 1:
        return False
    for count, producer in enumerate(_PDF_PRODUCER.finditer(head)):
        if count >= _PDF_PRODUCERS_READ:
            break
        if _PDF_PLOTTER.search(producer.group(1)):
            return True
    budget = _PDF_SCAN_BUDGET
    for raw in _pdf_streams(head):
        for body in (raw, _inflate(raw)):
            budget -= len(body)
            if budget < 0:
                # No text within the budget: what a page with no text is.
                return True
            if body and _shows_text(body):
                return False
    return True


def _pdf_streams(head: bytes) -> Iterator[bytes]:
    """Each ``stream ... endstream`` body, nearest closing first, in one pass."""

    position = 0
    while True:
        opening = _PDF_STREAM_OPEN.search(head, position)
        if opening is None:
            return
        closing = _PDF_STREAM_CLOSE.search(head, opening.end())
        if closing is None:
            return
        yield head[opening.end() : closing.start()]
        position = closing.end()


def _shows_text(body: bytes) -> bool:
    """Whether a text object (``BT``) is followed by a text-showing operator.

    Any operator after a later ``BT`` is also after the first one, so the
    first ``BT`` alone decides."""

    opening = _PDF_TEXT_OPEN.search(body)
    return (
        opening is not None and _PDF_TEXT_SHOW.search(body, opening.end()) is not None
    )


def _inflate(raw: bytes) -> bytes:
    try:
        return zlib.decompressobj().decompress(raw, _PDF_SNIFF_BYTES)
    except zlib.error:
        return b""


#: H-28: a PDF's verdict by the checksum of the version it was read from, so a
#: project listing filtered by kind does not read the same bytes on every page.
_PDF_FIGURE_BY_CHECKSUM: dict[str, bool] = {}
_PDF_FIGURE_CACHE_MAX = 4096


def file_kind(
    filename: str | None,
    content_type: str | None = None,
    *,
    path: str | Path | None = None,
    size_bytes: int | None = None,
    checksum: str | None = None,
) -> str:
    """The human category of one stored file, by content where the name is
    not enough (H-28): an empty file is ``other`` whatever its extension, and
    a PDF is an ``image`` or a ``report`` by :func:`pdf_is_figure`.
    ``checksum``, when given, is the sha256 of the bytes at ``path``; a
    verdict already reached for it is reused."""

    if size_bytes == 0:
        return "other"
    kind = kind_by_name(filename, content_type)
    if path and str(filename or "").lower().endswith(".pdf"):
        key = str(checksum or "")
        figure = _PDF_FIGURE_BY_CHECKSUM.get(key) if key else None
        if figure is None:
            figure = pdf_is_figure(path)
            if key and figure is not None:
                if len(_PDF_FIGURE_BY_CHECKSUM) >= _PDF_FIGURE_CACHE_MAX:
                    _PDF_FIGURE_BY_CHECKSUM.clear()
                _PDF_FIGURE_BY_CHECKSUM[key] = figure
        if figure is not None:
            return "image" if figure else "report"
    return kind


#: H-90: a PDF figure's first page as a small PNG, frozen beside the version's
#: snapshot (``<snapshot>.preview.png``) by ``server/artifacts.py``.
PAGE_PREVIEW_SUFFIX = ".preview.png"


def page_preview_path(meta: dict | None) -> Path | None:
    """Where a version's page preview lives: beside its snapshot, or nowhere."""

    snapshot = (meta or {}).get("snapshot_path")
    return Path(str(snapshot) + PAGE_PREVIEW_SUFFIX) if snapshot else None


def has_page_preview(meta: dict | None) -> bool:
    """Whether a version (or a listing row carrying ``snapshot_path``) has a
    page preview on disk. The route that serves it checks it again."""

    target = page_preview_path(meta)
    try:
        return target is not None and target.is_file()
    except OSError:
        return False


def row_kind(row: dict) -> str:
    """H-28: the category of one listing row (``browse_artifacts``) as its
    card shows it: by content for a PDF or an empty file, else by name."""

    size = row.get("size_bytes")
    return file_kind(
        row.get("filename"),
        row.get("content_type"),
        path=row.get("snapshot_path") or row.get("path"),
        size_bytes=size if isinstance(size, int) else None,
        checksum=row.get("checksum"),
    )


def _kind_match_sql(
    extensions: tuple[str, ...], prefixes: tuple[str, ...]
) -> tuple[str, list[Any]]:
    parts = ["lower(a.filename) LIKE ?" for _ in extensions]
    parts += ["lower(COALESCE(a.content_type,'')) LIKE ?" for _ in prefixes]
    params: list[Any] = [f"%.{ext}" for ext in extensions]
    params += [f"{prefix}%" for prefix in prefixes]
    return "(" + " OR ".join(parts) + ")", params


def artifact_kind_clause(kind: str) -> tuple[str, list[Any]]:
    """SQL (over alias ``a``) selecting one human category, with precedence."""
    if kind not in ARTIFACT_KIND_NAMES:
        raise ValueError("kind must be one of " + ", ".join(ARTIFACT_KIND_NAMES))
    earlier: list[tuple[str, list[Any]]] = []
    for name, extensions, prefixes in ARTIFACT_KINDS:
        match = _kind_match_sql(extensions, prefixes)
        if name == kind:
            sql, params = match
            for prior_sql, prior_params in earlier:
                sql += " AND NOT " + prior_sql
                params = params + prior_params
            return sql, params
        earlier.append(match)
    sql = " AND ".join("NOT " + prior_sql for prior_sql, _ in earlier)
    params = [param for _, prior_params in earlier for param in prior_params]
    return "(" + sql + ")", params


def artifact_kind_candidates(kind: str) -> tuple[str, list[Any]]:
    """H-28: SQL (over ``a`` and its latest version ``v``) for the rows that
    may be of ``kind``. The name decided alone, so an empty ``notes.txt`` was
    a report and a PDF figure was never an image. Empty files are ``other``;
    every PDF is a candidate for ``image`` and ``report``, whose content
    decides between the two; :func:`row_kind` then decides each row."""

    sql, params = artifact_kind_clause(kind)
    if kind in ("image", "report"):
        sql = "(" + sql + " OR lower(a.filename) LIKE ?)"
        params = [*params, "%.pdf"]
    if kind == "other":
        return "(" + sql + " OR v.size_bytes=0)", params
    return "(" + sql + " AND COALESCE(v.size_bytes,-1)<>0)", params


Clock = Callable[[], int]
Execute = Callable[[str, tuple], None]
GetFrame = Callable[[str], dict | None]
ResolveFrameScope = Callable[..., dict]
ResolveArtifactWriteScope = Callable[..., tuple[bool, str | None, str]]
GetArtifact = Callable[[str], dict | None]
GetEnvironmentSnapshot = Callable[[str], dict | None]
FileIdentity = Callable[[str], str | None]
SameFilePath = Callable[[str, str], bool]
DeleteArtifactRelated = Callable[[str], None]
PublishUpload = Callable[[str, str], str]

# Stay under SQLite's default variable limit when a frame observed many versions.
_SQL_VARIABLE_CHUNK = 200

_VERSION_EVIDENCE_SQL = (
    "SELECT v.version_id AS version_id, v.artifact_id AS artifact_id, "
    "COALESCE(NULLIF(v.filename, ''), a.filename) AS filename, "
    "v.checksum AS checksum, v.size_bytes AS size_bytes, "
    "v.snapshot_path AS snapshot_path, v.path AS path, "
    "v.producing_cell_id AS producing_cell_id, v.frame_id AS frame_id, "
    "v.created_at AS created_at, v.content_type AS content_type "
    "FROM artifact_versions v JOIN artifacts a ON a.artifact_id=v.artifact_id"
)


class ArtifactDeliveryReferenceError(RuntimeError):
    """A durable completion message still addresses this Artifact's bytes."""


#: Kernel protocol modes (``Kernel.mode``) that supervisors up to openai4s
#: 0.2.x persisted as a Python generation's ``runtime``. They name the worker's
#: host facade, not a language: an R kernel recorded ``r``.
LEGACY_PYTHON_KERNEL_MODES = frozenset({"repl", "script", "analysis"})


def _legacy_mode_verdict(kind: str) -> str:
    """The sentence 0.2.x capture wrote for a runtime it did not recognise."""
    return f"{kind} kernel: Python distribution metadata does not apply"


def file_identity(path: str) -> str | None:
    """Best-effort physical identity for legacy or aliased artifact paths."""
    try:
        raw = os.fsdecode(os.fspath(path))
        return os.path.normcase(os.path.realpath(raw))
    except (TypeError, ValueError, OSError):
        return None


def same_file_path(left: str, right: str) -> bool:
    """Return whether two stored paths identify the same physical file."""
    if left == right:
        return True
    left_identity = file_identity(left)
    right_identity = file_identity(right)
    return (
        left_identity is not None
        and right_identity is not None
        and left_identity == right_identity
    )


def env_snapshot_id(
    *,
    kind: Any,
    python_version: Any,
    implementation: Any,
    platform: Any,
    interpreter: Any,
    environment_name: Any,
    generation_id: Any,
    packages_json: str,
    remote_json: str,
) -> str:
    """The content address of one environment observation.

    The interpreter and environment name are part of the identity, not
    decoration: without them an R kernel and a Python one in a conda env
    collapse onto the same row whenever their package lists happen to match --
    and which environment produced a result is precisely what provenance is
    for.

    So is the **generation**. ``upsert_env_snapshot`` never updates an existing
    row, so with the generation left out of the basis, a kernel restarted into
    an unchanged environment produced the same id — and the row already on disk
    kept naming the *first* generation. Every artifact from generation 2 then
    pointed at a snapshot recorded as generation 1, and nothing else on the
    artifact carries a generation, so there was no second source to catch it:
    the record was silently, confidently wrong about which kernel lifetime
    produced the file. Including it costs one row per kernel restart and makes
    ``generation_id`` mean what it says.

    Shared with the numbered migration that repairs legacy rows, so the two
    cannot drift.
    """
    basis = "|".join(
        [
            str(kind or ""),
            str(python_version or ""),
            str(implementation or ""),
            str(platform or ""),
            str(interpreter or ""),
            str(environment_name or ""),
            str(generation_id or ""),
            packages_json,
            remote_json,
        ]
    )
    return "env-" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _encode_source(source: Any) -> str | None:
    """Store a retrieval envelope as canonical JSON, or nothing at all.

    Canonical so two versions derived from the same retrieval compare equal as
    text -- "these came from the same data" should be checkable rather than a
    matter of key ordering.
    """
    if source in (None, "", {}, []):
        return None
    if isinstance(source, str):
        return source
    try:
        return json.dumps(
            source, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    except (TypeError, ValueError):
        return None


def create_dataset_verification_schema(connection: sqlite3.Connection) -> None:
    """Install Host-owned receipts without committing the enclosing migration."""
    connection.execute("""CREATE TABLE IF NOT EXISTS dataset_verification_receipts (
            version_id TEXT PRIMARY KEY,
            source_sha256 TEXT NOT NULL,
            checksum TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
            snapshot_path TEXT NOT NULL,
            root_frame_id TEXT,
            project_id TEXT NOT NULL,
            verified_at INTEGER NOT NULL,
            FOREIGN KEY(version_id) REFERENCES artifact_versions(version_id)
                ON DELETE CASCADE
        )""")


class ArtifactRepository:
    """Own artifacts, versions, environment snapshots, and lineage edges."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        *,
        clock_ms: Clock,
        get_frame: GetFrame,
        resolve_frame_scope: ResolveFrameScope,
        resolve_artifact_write_scope: ResolveArtifactWriteScope | None = None,
        execute: Execute | None = None,
        get_artifact: GetArtifact | None = None,
        get_env_snapshot: GetEnvironmentSnapshot | None = None,
        identify_file: FileIdentity | None = None,
        paths_match: SameFilePath | None = None,
        delete_related: DeleteArtifactRelated | None = None,
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._clock_ms = clock_ms
        self._get_frame = get_frame
        self._resolve_frame_scope = resolve_frame_scope
        self._resolve_artifact_write_scope = (
            resolve_artifact_write_scope or self.artifact_write_scope
        )
        self._execute_callback = execute
        self._get_artifact = get_artifact or self.get_artifact
        self._get_env_snapshot = get_env_snapshot or self.get_env_snapshot
        self._identify_file = identify_file or file_identity
        self._paths_match = paths_match or same_file_path
        self._delete_related = delete_related
        self._observations = ArtifactObservationRepository(connection)
        # SQLite's built-in lower/LIKE only fold ASCII. The composer's filename
        # search uses Unicode lowercasing; keep its paginated query equivalent.
        self._connection.create_function(
            "openai4s_filename_lower",
            1,
            lambda value: value.lower() if isinstance(value, str) else None,
            deterministic=True,
        )

    def get_artifact(self, artifact_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT a.*, v.size_bytes, v.checksum, v.path "
                "FROM artifacts a LEFT JOIN artifact_versions v "
                "ON a.latest_version_id=v.version_id WHERE a.artifact_id=?",
                (artifact_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_artifact(self, artifact_id: str) -> list[str]:
        """Remove an artifact and return paths no surviving version references."""
        with self._lock:
            delivered = self._connection.execute(
                "SELECT 1 FROM completion_delivery_artifacts "
                "WHERE artifact_id=? LIMIT 1",
                (artifact_id,),
            ).fetchone()
            if delivered is not None:
                raise ArtifactDeliveryReferenceError(
                    "Artifact is referenced by a durable completion message"
                )
            rows = self._connection.execute(
                "SELECT version_id,path,snapshot_path,env_snapshot_id "
                "FROM artifact_versions WHERE artifact_id=?",
                (artifact_id,),
            ).fetchall()
            observation_env_rows = self._connection.execute(
                "SELECT env_snapshot_id FROM artifact_capture_observations "
                "WHERE artifact_id=? AND env_snapshot_id IS NOT NULL",
                (artifact_id,),
            ).fetchall()
            version_ids = tuple(str(row["version_id"]) for row in rows)
            env_snapshot_ids = tuple(
                dict.fromkeys(
                    str(row["env_snapshot_id"])
                    for row in (*rows, *observation_env_rows)
                    if row["env_snapshot_id"]
                )
            )
            paths = {
                path
                for row in rows
                for path in (row["path"], row["snapshot_path"])
                if path
            }
            try:
                self._connection.execute("SAVEPOINT artifact_delete")
                if self._delete_related is not None:
                    self._delete_related(artifact_id)
                self._connection.execute(
                    "DELETE FROM artifact_capture_observations WHERE artifact_id=?",
                    (artifact_id,),
                )
                if version_ids:
                    marks = "(" + ",".join("?" for _ in version_ids) + ")"
                    self._connection.execute(
                        "DELETE FROM lineage_edges WHERE input_version_id IN "
                        f"{marks} OR output_version_id IN {marks}",
                        version_ids + version_ids,
                    )
                self._connection.execute(
                    "DELETE FROM artifact_versions WHERE artifact_id=?", (artifact_id,)
                )
                self._connection.execute(
                    "DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,)
                )
                self._connection.execute(
                    "DELETE FROM annotations WHERE artifact_id=?", (artifact_id,)
                )
                self._connection.execute(
                    "UPDATE plans SET artifact_id=NULL WHERE artifact_id=?",
                    (artifact_id,),
                )
                if env_snapshot_ids:
                    marks = "(" + ",".join("?" for _ in env_snapshot_ids) + ")"
                    self._connection.execute(
                        "DELETE FROM env_snapshots WHERE snapshot_id IN "
                        f"{marks} AND NOT EXISTS (SELECT 1 FROM artifact_versions "
                        "WHERE artifact_versions.env_snapshot_id="
                        "env_snapshots.snapshot_id) AND NOT EXISTS (SELECT 1 FROM "
                        "artifact_capture_observations WHERE "
                        "artifact_capture_observations.env_snapshot_id="
                        "env_snapshots.snapshot_id)",
                        env_snapshot_ids,
                    )
                self._connection.execute("RELEASE SAVEPOINT artifact_delete")
                self._connection.commit()
            except Exception:
                self._connection.execute("ROLLBACK TO SAVEPOINT artifact_delete")
                self._connection.execute("RELEASE SAVEPOINT artifact_delete")
                raise
            surviving_rows = self._connection.execute(
                "SELECT path,snapshot_path FROM artifact_versions"
            ).fetchall()
            surviving_paths = tuple(
                value
                for row in surviving_rows
                for value in (row["path"], row["snapshot_path"])
                if value
            )
            keep = {
                path
                for path in paths
                if any(self._paths_match(path, other) for other in surviving_paths)
            }
        return [path for path in paths if path not in keep]

    def mark_user_inputs(self, artifact_ids: list[str]) -> None:
        """Record Artifacts as inputs the person provided (UP-5).

        A file copied in from the project folder is the person's data, like an
        upload, not something the agent produced: it belongs beside uploads
        (``is_user_upload``), not under "generated".
        """
        ids = [str(item) for item in artifact_ids if item]
        if not ids:
            return
        with self._lock:
            self._connection.executemany(
                "UPDATE artifacts SET is_user_upload=1 WHERE artifact_id=?",
                [(item,) for item in ids],
            )
            self._connection.commit()

    def move_artifact(
        self,
        artifact_id: str,
        filename: str,
        *,
        old_path: str,
        new_path: str,
    ) -> None:
        """Rename an Artifact whose live file moved, in one transaction (ART-12).

        Every version that recorded the old live path now records the new one:
        the version row's path is the authority for exact edits, restores and
        read lineage, and it must keep naming the file the rename moved.
        Frozen snapshots are untouched.
        """
        now = self._clock_ms()
        with self._lock:
            self._connection.execute(
                "UPDATE artifacts SET filename=?, updated_at=? WHERE artifact_id=?",
                (filename, now, artifact_id),
            )
            self._connection.execute(
                "UPDATE artifact_versions SET filename=? WHERE artifact_id=?",
                (filename, artifact_id),
            )
            self._connection.execute(
                "UPDATE artifact_versions SET path=? WHERE artifact_id=? AND path=?",
                (new_path, artifact_id, old_path),
            )
            self._connection.commit()

    def rename_artifact(self, artifact_id: str, filename: str) -> None:
        now = self._clock_ms()
        with self._lock:
            self._connection.execute(
                "UPDATE artifacts SET filename=?, updated_at=? WHERE artifact_id=?",
                (filename, now, artifact_id),
            )
            self._connection.execute(
                "UPDATE artifact_versions SET filename=? WHERE artifact_id=?",
                (filename, artifact_id),
            )
            self._connection.commit()

    def artifact_by_filename(
        self,
        filename: str,
        root_frame_id: str | None = None,
        *,
        strict: bool = False,
    ) -> dict | None:
        with self._lock:
            if root_frame_id:
                row = self._connection.execute(
                    "SELECT artifact_id FROM artifacts WHERE filename=? AND "
                    "root_frame_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
                    (filename, root_frame_id),
                ).fetchone()
                if row:
                    return self._get_artifact(row["artifact_id"])
                if strict:
                    return None
            row = self._connection.execute(
                "SELECT artifact_id FROM artifacts WHERE filename=? "
                "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                (filename,),
            ).fetchone()
        return self._get_artifact(row["artifact_id"]) if row else None

    def artifact_by_unique_filename(
        self, filename: str, root_frame_id: str | None = None
    ) -> dict | None:
        """Resolve a filename only when exactly one artifact carries it.

        With ``root_frame_id`` the question is asked within one frame, which
        is how a report's relative ``<img src="figure.png">`` is meant to be
        read: the file *next to* the report, not any file of that name
        anywhere. Both preview routes ask through this one method so they
        cannot answer the same reference differently.

        The unscoped lookup above answers "the most recently created artifact
        with this name, anywhere" -- so `GET /artifacts/report.pdf` served
        whichever *project* last happened to make a `report.pdf`. A caller
        asking by name got an arbitrary cross-project match, with the right
        content-type and no indication anything was chosen.

        For a tool whose artifacts are research data, quietly serving the wrong
        file is worse than serving none. Two matches is an ambiguous question,
        and the honest answer to an ambiguous question is not one of the
        candidates.
        """
        sql = "SELECT artifact_id FROM artifacts WHERE filename=?"
        params: tuple = (filename,)
        if root_frame_id is not None:
            sql += " AND root_frame_id=?"
            params = (filename, root_frame_id)
        with self._lock:
            rows = self._connection.execute(sql + " LIMIT 2", params).fetchall()
        if len(rows) != 1:
            return None
        return self._get_artifact(rows[0]["artifact_id"])

    def artifact_by_scope_filename(
        self,
        filename: str,
        *,
        root_frame_id: str | None,
        project_id: str,
    ) -> dict | None:
        """Resolve an upload target in one exact nullable-root scope."""

        root_clause = (
            "root_frame_id=?" if root_frame_id is not None else "root_frame_id IS NULL"
        )
        root_args = (root_frame_id,) if root_frame_id is not None else ()
        with self._lock:
            row = self._connection.execute(
                "SELECT artifact_id FROM artifacts WHERE filename=? AND project_id=? "
                f"AND {root_clause} ORDER BY created_at DESC,rowid DESC LIMIT 1",
                (filename, project_id, *root_args),
            ).fetchone()
        return self._get_artifact(row["artifact_id"]) if row else None

    def artifact_path_versioned_since(
        self,
        paths: list[str],
        since: int,
        *,
        except_version_ids: tuple[str, ...] = (),
    ) -> bool:
        """Whether a live file got another version at or after ``since``."""

        named = ",".join("?" * len(paths))
        others = ",".join("?" * len(except_version_ids))
        with self._lock:
            row = self._connection.execute(
                f"SELECT 1 FROM artifact_versions WHERE path IN ({named}) "
                f"AND created_at>=? AND version_id NOT IN ({others}) LIMIT 1",
                (*paths, since, *except_version_ids),
            ).fetchone()
        return row is not None

    def artifact_write_scope(
        self,
        *,
        frame_id: str | None,
        root_frame_id: str | None,
        project_id: str | None,
    ) -> tuple[bool, str | None, str]:
        """Resolve and validate producer, root, and project ownership."""
        explicit_scope = any(
            value is not None for value in (frame_id, root_frame_id, project_id)
        )
        actor = self._get_frame(frame_id) if frame_id else None
        scope_source = frame_id if actor else (root_frame_id or frame_id)
        scope = self._resolve_frame_scope(
            scope_source,
            fallback_project=project_id or "default",
        )
        if actor:
            if root_frame_id is not None and root_frame_id != scope["root_frame_id"]:
                raise ValueError("root_frame_id conflicts with producer frame")
            if project_id is not None and project_id != scope["project_id"]:
                raise ValueError("project_id conflicts with producer frame")
            resolved_root = scope["root_frame_id"]
        else:
            resolved_root = root_frame_id or scope["root_frame_id"] or frame_id
        return explicit_scope, resolved_root, scope["project_id"]

    def save_artifact(
        self,
        *,
        path: str,
        filename: str,
        content_type: str | None,
        size_bytes: int,
        checksum: str | None,
        producing_cell_id: str | None = None,
        frame_id: str | None = None,
        root_frame_id: str | None = None,
        project_id: str | None = None,
        artifact_id: str | None = None,
        is_user_upload: bool = False,
        priority: int = 0,
        env_snapshot_id: str | None = None,
        snapshot_path: str | None = None,
        source: Any = None,
    ) -> dict:
        (
            explicit_scope,
            resolved_root,
            resolved_project,
        ) = self._resolve_artifact_write_scope(
            frame_id=frame_id,
            root_frame_id=root_frame_id,
            project_id=project_id,
        )
        now = self._clock_ms()
        version_id = f"v-{uuid.uuid4().hex[:12]}"
        new_artifact = artifact_id is None
        if new_artifact:
            artifact_id = f"a-{uuid.uuid4().hex[:12]}"
        with self._lock:
            if not new_artifact:
                current = self._connection.execute(
                    "SELECT project_id,root_frame_id FROM artifacts "
                    "WHERE artifact_id=?",
                    (artifact_id,),
                ).fetchone()
                if current is None:
                    raise KeyError(f"no such artifact {artifact_id!r}")
                if not explicit_scope:
                    resolved_root = current["root_frame_id"]
                    resolved_project = current["project_id"]
                if (
                    current["root_frame_id"] is not None
                    and resolved_root is not None
                    and current["root_frame_id"] != resolved_root
                ):
                    raise ValueError("artifact belongs to a different root frame")
                if (
                    current["root_frame_id"] is not None
                    and current["project_id"] != resolved_project
                ):
                    raise ValueError("artifact belongs to a different project")
            self._connection.execute(
                "INSERT INTO artifact_versions(version_id,artifact_id,filename,"
                "content_type,size_bytes,checksum,path,snapshot_path,"
                "producing_cell_id,frame_id,created_at,env_snapshot_id,source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    version_id,
                    artifact_id,
                    filename,
                    content_type,
                    size_bytes,
                    checksum,
                    path,
                    snapshot_path,
                    producing_cell_id,
                    frame_id,
                    now,
                    env_snapshot_id,
                    _encode_source(source),
                ),
            )
            if new_artifact:
                self._connection.execute(
                    "INSERT INTO artifacts(artifact_id,project_id,root_frame_id,"
                    "filename,content_type,is_user_upload,priority,"
                    "latest_version_id,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        artifact_id,
                        resolved_project,
                        resolved_root,
                        filename,
                        content_type,
                        1 if is_user_upload else 0,
                        priority,
                        version_id,
                        now,
                        now,
                    ),
                )
            else:
                self._connection.execute(
                    "UPDATE artifacts SET latest_version_id=?,updated_at=? "
                    "WHERE artifact_id=?",
                    (version_id, now, artifact_id),
                )
            self._connection.commit()
        return {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": filename,
            "path": path,
            "content_type": content_type,
            "size_bytes": size_bytes,
            "checksum": checksum,
            "created_at": now,
        }

    def commit_artifact_upload(
        self,
        *,
        path: str,
        filename: str,
        content_type: str | None,
        size_bytes: int,
        checksum: str,
        frame_id: str | None,
        project_id: str | None,
        artifact_id: str | None,
        expected_previous_version_id: str | None,
        expected_previous_updated_at: int | None,
        publish: PublishUpload,
    ) -> dict:
        """Commit one upload only after its snapshot and live bytes publish.

        ``publish`` performs the filesystem half while the new version and head
        are still protected by this SQLite savepoint.  If it raises, neither
        row is visible.  The caller owns a durable filesystem journal and can
        therefore restore the previous live file if the process exits after a
        rename but before SQLite commits.
        """

        explicit_scope, resolved_root, resolved_project = (
            self._resolve_artifact_write_scope(
                frame_id=frame_id,
                root_frame_id=None,
                project_id=project_id,
            )
        )
        now = self._clock_ms()
        version_id = f"v-{uuid.uuid4().hex[:12]}"
        new_artifact = artifact_id is None
        if new_artifact:
            artifact_id = f"a-{uuid.uuid4().hex[:12]}"
        assert artifact_id is not None

        with self._lock:
            try:
                self._connection.execute("SAVEPOINT artifact_upload")
                if not new_artifact:
                    current = self._connection.execute(
                        "SELECT project_id,root_frame_id,latest_version_id,updated_at "
                        "FROM artifacts "
                        "WHERE artifact_id=?",
                        (artifact_id,),
                    ).fetchone()
                    if current is None:
                        raise KeyError(f"no such artifact {artifact_id!r}")
                    if not explicit_scope:
                        resolved_root = current["root_frame_id"]
                        resolved_project = current["project_id"]
                    if (
                        current["root_frame_id"] is not None
                        and resolved_root is not None
                        and current["root_frame_id"] != resolved_root
                    ):
                        raise ValueError("artifact belongs to a different root frame")
                    if (
                        current["root_frame_id"] is not None
                        and current["project_id"] != resolved_project
                    ):
                        raise ValueError("artifact belongs to a different project")
                    if (
                        current["latest_version_id"] != expected_previous_version_id
                        or current["updated_at"] != expected_previous_updated_at
                    ):
                        raise RuntimeError("artifact changed before upload publication")
                else:
                    root_clause = (
                        "root_frame_id=?"
                        if resolved_root is not None
                        else "root_frame_id IS NULL"
                    )
                    root_args = (resolved_root,) if resolved_root is not None else ()
                    raced = self._connection.execute(
                        "SELECT 1 FROM artifacts WHERE filename=? AND project_id=? "
                        f"AND {root_clause} LIMIT 1",
                        (filename, resolved_project, *root_args),
                    ).fetchone()
                    if raced is not None:
                        raise RuntimeError(
                            "artifact appeared before upload publication"
                        )

                self._connection.execute(
                    "INSERT INTO artifact_versions(version_id,artifact_id,filename,"
                    "content_type,size_bytes,checksum,path,snapshot_path,"
                    "producing_cell_id,frame_id,created_at,env_snapshot_id,source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        version_id,
                        artifact_id,
                        filename,
                        content_type,
                        size_bytes,
                        checksum,
                        path,
                        None,
                        None,
                        frame_id,
                        now,
                        None,
                        None,
                    ),
                )
                if new_artifact:
                    self._connection.execute(
                        "INSERT INTO artifacts(artifact_id,project_id,root_frame_id,"
                        "filename,content_type,is_user_upload,priority,"
                        "latest_version_id,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            artifact_id,
                            resolved_project,
                            resolved_root,
                            filename,
                            content_type,
                            1,
                            0,
                            version_id,
                            now,
                            now,
                        ),
                    )
                else:
                    self._connection.execute(
                        "UPDATE artifacts SET latest_version_id=?,updated_at=? "
                        "WHERE artifact_id=?",
                        (version_id, now, artifact_id),
                    )

                snapshot_path = publish(version_id, artifact_id)
                self._connection.execute(
                    "UPDATE artifact_versions SET snapshot_path=? "
                    "WHERE version_id=?",
                    (snapshot_path, version_id),
                )
                self._connection.execute("RELEASE SAVEPOINT artifact_upload")
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.execute("ROLLBACK TO SAVEPOINT artifact_upload")
                    self._connection.execute("RELEASE SAVEPOINT artifact_upload")
                except sqlite3.Error:
                    self._connection.rollback()
                raise
        return {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": filename,
            "path": path,
            "content_type": content_type,
            "size_bytes": size_bytes,
            "checksum": checksum,
            "created_at": now,
        }

    def rollback_artifact_upload(
        self,
        *,
        artifact_id: str,
        version_id: str,
        previous_version_id: str | None,
        previous_updated_at: int | None,
        previous_filename: str | None,
        previous_content_type: str | None,
    ) -> bool:
        """Remove exactly one incomplete upload during startup recovery.

        Without a ``previous_filename`` the upload made the Artifact, which goes too,
        unless it has other versions by now: then nothing changes. With one but no
        ``previous_version_id`` the Artifact had no current version before.
        """

        with self._lock:
            try:
                self._connection.execute("SAVEPOINT artifact_upload_rollback")
                artifact = self._connection.execute(
                    "SELECT latest_version_id FROM artifacts WHERE artifact_id=?",
                    (artifact_id,),
                ).fetchone()
                version = self._connection.execute(
                    "SELECT 1 FROM artifact_versions WHERE version_id=? "
                    "AND artifact_id=?",
                    (version_id, artifact_id),
                ).fetchone()
                if artifact is None or version is None:
                    self._connection.execute(
                        "RELEASE SAVEPOINT artifact_upload_rollback"
                    )
                    self._connection.commit()
                    return False
                if artifact["latest_version_id"] != version_id:
                    raise RuntimeError(
                        "incomplete upload is no longer the Artifact head"
                    )
                self._connection.execute(
                    "DELETE FROM lineage_edges WHERE input_version_id=? "
                    "OR output_version_id=?",
                    (version_id, version_id),
                )
                self._connection.execute(
                    "DELETE FROM artifact_capture_observations WHERE version_id=?",
                    (version_id,),
                )
                self._connection.execute(
                    "DELETE FROM artifact_versions WHERE version_id=?",
                    (version_id,),
                )
                if previous_version_id is None and previous_filename is None:
                    other = self._connection.execute(
                        "SELECT 1 FROM artifact_versions WHERE artifact_id=? LIMIT 1",
                        (artifact_id,),
                    ).fetchone()
                    if other is not None:
                        raise RuntimeError("the Artifact has other versions by now")
                    self._connection.execute(
                        "DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,)
                    )
                else:
                    if not previous_filename:
                        raise RuntimeError("previous upload metadata is unavailable")
                    previous = self._connection.execute(
                        "SELECT 1 FROM artifact_versions WHERE version_id=? "
                        "AND artifact_id=?",
                        (previous_version_id, artifact_id),
                    ).fetchone()
                    if previous is None and previous_version_id is not None:
                        raise RuntimeError("previous upload head is unavailable")
                    self._connection.execute(
                        "UPDATE artifacts SET filename=?,content_type=?,"
                        "latest_version_id=?,updated_at=? "
                        "WHERE artifact_id=?",
                        (
                            previous_filename,
                            previous_content_type,
                            previous_version_id,
                            previous_updated_at,
                            artifact_id,
                        ),
                    )
                self._connection.execute("RELEASE SAVEPOINT artifact_upload_rollback")
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.execute(
                        "ROLLBACK TO SAVEPOINT artifact_upload_rollback"
                    )
                    self._connection.execute(
                        "RELEASE SAVEPOINT artifact_upload_rollback"
                    )
                except sqlite3.Error:
                    self._connection.rollback()
                raise
        return True

    def _is_open_branch(self, root_frame_id: str | None, branch_id: str | None) -> bool:
        """Whether a session is on ``branch_id`` now. Without one it is not asked."""
        if branch_id is None or root_frame_id is None:
            return True
        row = self._connection.execute(
            "SELECT current_branch_id FROM session_branch_selection "
            "WHERE root_frame_id=?",
            (root_frame_id,),
        ).fetchone()
        # A session that was never switched is on its main line.
        return branch_id == (row["current_branch_id"] if row else root_frame_id)

    def record_cell_artifact(
        self,
        *,
        path: str,
        filename: str,
        content_type: str | None,
        size_bytes: int,
        checksum: str | None,
        producing_cell_id: str | None,
        frame_id: str | None,
        root_frame_id: str | None = None,
        project_id: str | None = None,
        env_snapshot_id: str | None = None,
        snapshot_path: str | None = None,
        input_version_ids: list[str] | tuple[str, ...] | None = None,
        source: Any = None,
        preserve_filename: bool = False,
        preserve_content_type: bool = False,
        reuse_policy: str = "any",
        reuse_matching_head: bool = False,
        branch_id: str | None = None,
    ) -> dict:
        """Atomically record or finalize one cell's physical file write.

        A version is a byte identity, while an observation is a producer
        identity.  With ``reuse_matching_head`` enabled, the current head may
        therefore be reused when a new Cell producer and an equal checksum are
        explicit.  The current head may have originated outside a Cell (for
        example, an upload or a native writing tool); its absent producer stays
        absent while the new Cell gets a durable observation.  We never search
        historical versions for this optimization and never rewrite the reused
        version's original provenance.  The default keeps the pre-rollout
        versioning behavior, including its return shape and lack of observation
        writes. Trusted callers opt into both the reuse rule and its required
        durable capture audit with the same flag.

        ``branch_id`` is the branch whose folder the file is in. When another
        one is open by now, as for a remote job's files that were still on their
        way, the version is kept but is nobody's current one (``listed`` is
        False): the open branch does not have this file. Opening the branch
        again makes it current.
        """
        if reuse_policy not in {"any", "provisional"}:
            raise ValueError(f"unknown cell artifact reuse policy: {reuse_policy!r}")
        _explicit, resolved_root, resolved_project = self._resolve_artifact_write_scope(
            frame_id=frame_id,
            root_frame_id=root_frame_id,
            project_id=project_id,
        )
        now = self._clock_ms()
        version_id: str
        artifact_id: str
        created_at = now
        stored_version: sqlite3.Row
        capture_kind = CAPTURE_KIND_VERSION_CREATED
        version_created = True
        observation: dict | None = None
        producer_frame_id = frame_id
        with self._lock:
            try:
                self._connection.execute("SAVEPOINT artifact_record_cell")
                listed = self._is_open_branch(resolved_root, branch_id)
                artifact = None
                candidate = None
                root_clause = (
                    "a.root_frame_id=?"
                    if resolved_root is not None
                    else "a.root_frame_id IS NULL"
                )
                root_args = (resolved_root,) if resolved_root is not None else ()
                validated_input_ids: list[str] = []
                for input_version_id in input_version_ids or ():
                    if not input_version_id:
                        continue
                    if not isinstance(input_version_id, str):
                        raise TypeError("input version ids must be strings")
                    if input_version_id in validated_input_ids:
                        continue
                    available = self._connection.execute(
                        "SELECT 1 FROM artifact_versions v JOIN artifacts a "
                        "ON a.artifact_id=v.artifact_id WHERE v.version_id=? "
                        "AND a.project_id=? AND " + root_clause + " LIMIT 1",
                        (input_version_id, resolved_project, *root_args),
                    ).fetchone()
                    if available is None:
                        # Missing and foreign share one refusal.  This check is
                        # inside the output savepoint so a deleted/re-scoped
                        # input cannot race a successful lineage insert.
                        raise KeyError(
                            f"no artifact version {input_version_id!r} "
                            "in the current session"
                        )
                    validated_input_ids.append(input_version_id)

                if listed and producing_cell_id and checksum is not None:
                    exact_rows = self._connection.execute(
                        "SELECT v.*,"
                        "CASE WHEN a.filename=? THEN 0 ELSE 1 END AS filename_rank "
                        "FROM artifact_versions v JOIN artifacts a "
                        "ON a.artifact_id=v.artifact_id WHERE a.project_id=? AND "
                        + root_clause
                        + " AND v.version_id=a.latest_version_id "
                        "AND v.producing_cell_id=? AND v.checksum=? "
                        "ORDER BY filename_rank,v.created_at DESC,v.rowid DESC",
                        (
                            filename,
                            resolved_project,
                            *root_args,
                            producing_cell_id,
                            checksum,
                        ),
                    ).fetchall()
                    for row in exact_rows:
                        if self._paths_match(row["path"], path):
                            candidate = row
                            break

                same_cell_reuse = candidate is not None and (
                    reuse_policy == "any" or not candidate["snapshot_path"]
                )

                if same_cell_reuse:
                    artifact = self._connection.execute(
                        "SELECT rowid AS artifact_rowid,* FROM artifacts "
                        "WHERE artifact_id=?",
                        (candidate["artifact_id"],),
                    ).fetchone()
                else:
                    artifact = self._connection.execute(
                        "SELECT a.rowid AS artifact_rowid,a.*,"
                        "v.version_id AS head_version_id,"
                        "v.filename AS head_filename,"
                        "v.content_type AS head_content_type,"
                        "v.checksum AS head_checksum,"
                        "v.producing_cell_id AS head_producing_cell_id,"
                        "v.created_at AS head_created_at "
                        "FROM artifacts a LEFT JOIN artifact_versions v "
                        "ON v.version_id=a.latest_version_id "
                        "WHERE a.filename=? AND a.project_id=? AND "
                        + root_clause
                        + " ORDER BY a.created_at DESC,a.rowid DESC LIMIT 1",
                        (filename, resolved_project, *root_args),
                    ).fetchone()

                cross_cell_head_reuse = bool(
                    listed
                    and reuse_matching_head
                    and not same_cell_reuse
                    and artifact is not None
                    and producing_cell_id
                    and checksum is not None
                    and artifact["head_version_id"]
                    and artifact["head_checksum"] == checksum
                    and artifact["head_producing_cell_id"] != producing_cell_id
                )

                if same_cell_reuse:
                    artifact_id = candidate["artifact_id"]
                    version_id = candidate["version_id"]
                    created_at = candidate["created_at"]
                    capture_kind = CAPTURE_KIND_SAME_CELL_MERGE
                    version_created = False
                    producer_frame_id = candidate["frame_id"]
                    stored_filename = (
                        (candidate["filename"] or artifact["filename"])
                        if preserve_filename
                        else filename
                    )
                    stored_content_type = (
                        candidate["content_type"]
                        if preserve_content_type and candidate["content_type"]
                        else content_type
                    )
                    self._connection.execute(
                        "UPDATE artifact_versions SET filename=?,"
                        "content_type=COALESCE(?,content_type),size_bytes=?,"
                        "checksum=?,path=?,snapshot_path=COALESCE(snapshot_path,?),"
                        "env_snapshot_id=COALESCE(env_snapshot_id,?),"
                        "source=COALESCE(source,?) "
                        "WHERE version_id=?",
                        (
                            stored_filename,
                            stored_content_type,
                            size_bytes,
                            checksum,
                            path,
                            snapshot_path,
                            env_snapshot_id,
                            _encode_source(source),
                            version_id,
                        ),
                    )
                elif cross_cell_head_reuse:
                    # The version still belongs to its original Cell.  In
                    # particular, do not fill a missing env/source from this
                    # later producer: that would turn deduplication into false
                    # provenance.  The observation below owns the new facts.
                    artifact_id = artifact["artifact_id"]
                    version_id = artifact["head_version_id"]
                    created_at = artifact["head_created_at"]
                    capture_kind = CAPTURE_KIND_HEAD_CHECKSUM_REUSED
                    version_created = False
                    stored_filename = artifact["head_filename"] or artifact["filename"]
                    stored_content_type = (
                        artifact["head_content_type"] or artifact["content_type"]
                    )
                    if snapshot_path:
                        self._connection.execute(
                            "UPDATE artifact_versions SET "
                            "snapshot_path=COALESCE(snapshot_path,?) "
                            "WHERE version_id=?",
                            (snapshot_path, version_id),
                        )
                else:
                    stored_filename = filename
                    stored_content_type = content_type
                    version_id = f"v-{uuid.uuid4().hex[:12]}"
                    artifact_id = (
                        artifact["artifact_id"]
                        if artifact is not None
                        else f"a-{uuid.uuid4().hex[:12]}"
                    )
                    self._connection.execute(
                        "INSERT INTO artifact_versions(version_id,artifact_id,"
                        "filename,content_type,size_bytes,checksum,path,"
                        "snapshot_path,producing_cell_id,frame_id,created_at,"
                        "env_snapshot_id,source) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            version_id,
                            artifact_id,
                            filename,
                            content_type,
                            size_bytes,
                            checksum,
                            path,
                            snapshot_path,
                            producing_cell_id,
                            frame_id,
                            now,
                            env_snapshot_id,
                            _encode_source(source),
                        ),
                    )
                    if artifact is None:
                        self._connection.execute(
                            "INSERT INTO artifacts(artifact_id,project_id,"
                            "root_frame_id,filename,content_type,is_user_upload,"
                            "priority,latest_version_id,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (
                                artifact_id,
                                resolved_project,
                                resolved_root,
                                filename,
                                stored_content_type,
                                0,
                                0,
                                version_id if listed else None,
                                now,
                                now,
                            ),
                        )

                if cross_cell_head_reuse:
                    self._connection.execute(
                        "UPDATE artifacts SET updated_at=? WHERE artifact_id=?",
                        (now, artifact_id),
                    )
                elif listed:
                    self._connection.execute(
                        "UPDATE artifacts SET filename=?,"
                        "content_type=COALESCE(?,content_type),latest_version_id=?,"
                        "updated_at=? WHERE artifact_id=?",
                        (
                            stored_filename,
                            stored_content_type,
                            version_id,
                            now,
                            artifact_id,
                        ),
                    )
                seen_inputs: set[str] = set()
                recorded_inputs: list[Any] = []
                for input_version_id in validated_input_ids:
                    if (
                        not input_version_id
                        or input_version_id == version_id
                        or input_version_id in seen_inputs
                    ):
                        continue
                    seen_inputs.add(input_version_id)
                    recorded_inputs.append(input_version_id)
                    exists = self._connection.execute(
                        "SELECT 1 FROM lineage_edges WHERE input_version_id=? "
                        "AND output_version_id=? AND producing_cell_id IS ? "
                        "LIMIT 1",
                        (
                            input_version_id,
                            version_id,
                            producing_cell_id,
                        ),
                    ).fetchone()
                    if exists:
                        continue
                    self._connection.execute(
                        "INSERT INTO lineage_edges(edge_id,input_version_id,"
                        "output_version_id,producing_cell_id,frame_id,created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (
                            f"e-{uuid.uuid4().hex[:12]}",
                            input_version_id,
                            version_id,
                            producing_cell_id,
                            producer_frame_id,
                            now,
                        ),
                    )
                stored_version = self._connection.execute(
                    "SELECT * FROM artifact_versions WHERE version_id=?",
                    (version_id,),
                ).fetchone()
                if producing_cell_id and reuse_matching_head:
                    observation = self._observations.upsert(
                        artifact_id=artifact_id,
                        version_id=version_id,
                        producing_cell_id=producing_cell_id,
                        frame_id=producer_frame_id,
                        capture_kind=capture_kind,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        checksum=checksum,
                        path=path,
                        # Point at the snapshot retained by the exact version,
                        # not a later caller's pre-freeze candidate that the
                        # Artifact manager is allowed to clean up.
                        snapshot_path=stored_version["snapshot_path"],
                        env_snapshot_id=env_snapshot_id,
                        source=_encode_source(source),
                        input_version_ids=recorded_inputs,
                        now=now,
                    )
                self._connection.execute("RELEASE SAVEPOINT artifact_record_cell")
                self._connection.commit()
            except Exception:
                try:
                    self._connection.execute(
                        "ROLLBACK TO SAVEPOINT artifact_record_cell"
                    )
                    self._connection.execute("RELEASE SAVEPOINT artifact_record_cell")
                except sqlite3.Error:
                    self._connection.rollback()
                raise
        result = {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": stored_version["filename"],
            "path": stored_version["path"],
            "content_type": stored_version["content_type"],
            "size_bytes": stored_version["size_bytes"],
            "checksum": stored_version["checksum"],
            "created_at": created_at,
        }
        if not listed:
            result["listed"] = False
        if reuse_matching_head:
            result.update(
                observation_id=(
                    observation["observation_id"] if observation is not None else None
                ),
                observation_ordinal=(
                    observation["ordinal"] if observation is not None else None
                ),
                ordinal=(observation["ordinal"] if observation is not None else None),
                version_created=version_created,
                capture_kind=capture_kind,
            )
        return result

    def materialise_artifact_version(
        self,
        *,
        source_version_id: str,
        artifact_id: str,
        version_id: str,
        filename: str,
        path: str,
        snapshot_path: str | None,
        frame_id: str | None,
        root_frame_id: str,
        project_id: str,
        producing_cell_id: str | None = None,
        publish: PublishUpload | None = None,
    ) -> dict:
        """Copy another session's artifact version *into* this one, atomically.

        The third write beside `record_cell_artifact` and
        `record_artifact_restore`, and it exists so that nothing ever reads
        another session's file in place. A cross-session read leaves the
        borrowing session with an analysis whose input has no version in its own
        history: delete or revert the other session and the provenance of this
        one silently becomes unresolvable. Materialising gives the target its
        own Artifact and version, with a lineage edge back to the source, so
        "where did this come from" keeps an answer that does not depend on the
        other session still existing.

        Scope is enforced here rather than by the caller. Same project only, and
        a source in another project raises the same `KeyError` as a source that
        does not exist -- a distinct "forbidden" would confirm the object is
        there, which is the one bit a caller outside the project should not be
        able to read.

        Byte movement is owned by the caller's durable publish callback. It
        writes the exact upload journal before changing either final pathname;
        this transaction commits only after publication succeeds, and startup
        recovery can therefore distinguish an interrupted commit from a
        committed write awaiting cleanup.
        """
        if not version_id or version_id == source_version_id:
            raise ValueError("materialisation requires a fresh version id")
        now = self._clock_ms()
        with self._lock:
            try:
                self._connection.execute("SAVEPOINT artifact_materialise")
                source = self._connection.execute(
                    "SELECT v.*, a.project_id AS src_project, "
                    "a.root_frame_id AS src_root FROM artifact_versions v "
                    "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                    "WHERE v.version_id=?",
                    (source_version_id,),
                ).fetchone()
                # One message for "absent" and for "another project's", and
                # deliberately the SAME message the Host service raises. The
                # two checks are independent on purpose, but if they worded the
                # refusal differently then removing the outer one would turn
                # the inner one into the disclosure channel both exist to
                # close: a caller could tell "another project's" from "absent"
                # by which sentence came back.
                if source is None or source["src_project"] != project_id:
                    raise KeyError(
                        f"no artifact version {source_version_id!r} available"
                    )
                if source["src_root"] == root_frame_id:
                    raise ValueError("artifact version already belongs to this session")

                existing = self._connection.execute(
                    "SELECT * FROM artifacts WHERE artifact_id=?",
                    (artifact_id,),
                ).fetchone()
                if existing is None:
                    self._connection.execute(
                        "INSERT INTO artifacts(artifact_id,filename,content_type,"
                        "latest_version_id,root_frame_id,project_id,created_at,"
                        "updated_at) VALUES(?,?,?,?,?,?,?,?)",
                        (
                            artifact_id,
                            filename,
                            source["content_type"],
                            version_id,
                            root_frame_id,
                            project_id,
                            now,
                            now,
                        ),
                    )
                elif (
                    existing["root_frame_id"] != root_frame_id
                    or existing["project_id"] != project_id
                ):
                    raise ValueError("target artifact belongs to a different scope")

                source_envelope = None
                try:
                    source_envelope = source["source"]
                except (IndexError, KeyError):
                    source_envelope = None
                self._connection.execute(
                    "INSERT INTO artifact_versions(version_id,artifact_id,"
                    "filename,content_type,size_bytes,checksum,path,"
                    "snapshot_path,producing_cell_id,frame_id,created_at,"
                    "env_snapshot_id,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        version_id,
                        artifact_id,
                        filename,
                        source["content_type"],
                        source["size_bytes"],
                        source["checksum"],
                        path,
                        snapshot_path,
                        producing_cell_id,
                        frame_id,
                        now,
                        source["env_snapshot_id"],
                        source_envelope,
                    ),
                )
                self._connection.execute(
                    "UPDATE artifacts SET latest_version_id=?,updated_at=? "
                    "WHERE artifact_id=?",
                    (version_id, now, artifact_id),
                )
                # The edge is what makes this materialisation rather than a
                # copy: the target version knows which version it came from,
                # and the lineage walk crosses the session boundary even though
                # no read ever does.
                self._connection.execute(
                    "INSERT INTO lineage_edges(edge_id,input_version_id,"
                    "output_version_id,producing_cell_id,frame_id,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        f"e-{uuid.uuid4().hex[:12]}",
                        source_version_id,
                        version_id,
                        producing_cell_id,
                        frame_id,
                        now,
                    ),
                )
                if publish is not None:
                    snapshot_path = publish(version_id, artifact_id)
                    self._connection.execute(
                        "UPDATE artifact_versions SET snapshot_path=? "
                        "WHERE version_id=?",
                        (snapshot_path, version_id),
                    )
                self._connection.execute("RELEASE SAVEPOINT artifact_materialise")
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.execute(
                        "ROLLBACK TO SAVEPOINT artifact_materialise"
                    )
                    self._connection.execute("RELEASE SAVEPOINT artifact_materialise")
                except sqlite3.Error:
                    self._connection.rollback()
                raise
        return {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": filename,
            "path": path,
            "content_type": source["content_type"],
            "size_bytes": source["size_bytes"],
            "checksum": source["checksum"],
            "created_at": now,
            "materialised_from_version_id": source_version_id,
        }

    def record_artifact_restore(
        self,
        *,
        artifact_id: str,
        source_version_id: str,
        expected_latest_version_id: str,
        version_id: str,
        path: str,
        snapshot_path: str | None,
        size_bytes: int,
        checksum: str,
        frame_id: str | None,
        root_frame_id: str | None = None,
        project_id: str | None = None,
        publish: PublishUpload | None = None,
    ) -> dict:
        """Append one restored version and its lineage edge atomically.

        Restoring never makes the historical row current again.  The source
        version is read inside the same transaction, a fresh immutable version
        is inserted, and only that new identity becomes the Artifact head.
        Filesystem confinement and byte verification belong to the Host data
        service; this repository owns the exact persistence transaction.
        """
        if not version_id or version_id == source_version_id:
            raise ValueError("restore requires a fresh version id")
        _explicit, resolved_root, resolved_project = self._resolve_artifact_write_scope(
            frame_id=frame_id,
            root_frame_id=root_frame_id,
            project_id=project_id,
        )
        now = self._clock_ms()
        with self._lock:
            try:
                self._connection.execute("SAVEPOINT artifact_restore")
                artifact = self._connection.execute(
                    "SELECT * FROM artifacts WHERE artifact_id=?",
                    (artifact_id,),
                ).fetchone()
                source = self._connection.execute(
                    "SELECT * FROM artifact_versions WHERE version_id=? "
                    "AND artifact_id=?",
                    (source_version_id, artifact_id),
                ).fetchone()
                if artifact is None or source is None:
                    raise ArtifactRestoreRefused("artifact restore source not found")
                if artifact["latest_version_id"] != expected_latest_version_id:
                    raise ArtifactRestoreRefused(
                        "artifact changed concurrently during restore"
                    )
                if artifact["latest_version_id"] == source_version_id:
                    raise ArtifactRestoreRefused(
                        "restore source is already the latest version"
                    )
                if source["checksum"] != checksum or (
                    source["size_bytes"] is not None
                    and int(source["size_bytes"]) != int(size_bytes)
                ):
                    raise RuntimeError("restore bytes no longer match source metadata")
                if (
                    artifact["root_frame_id"] is not None
                    and resolved_root != artifact["root_frame_id"]
                ):
                    raise ValueError("artifact belongs to a different root frame")
                if artifact["project_id"] != resolved_project:
                    raise ValueError("artifact belongs to a different project")

                filename = source["filename"] or artifact["filename"]
                content_type = source["content_type"] or artifact["content_type"]
                # Carry the retrieval-provenance envelope forward too. A normal
                # version write persists `source`; the restore insert copied
                # only `env_snapshot_id`, so a restored retrieval-backed version
                # lost its request URL, timestamp and response hash in
                # latest-version exports and evidence checks — the restored bytes
                # would look unsourced even though the historical row was not.
                source_envelope = None
                try:
                    source_envelope = source["source"]
                except (IndexError, KeyError):
                    source_envelope = None
                self._connection.execute(
                    "INSERT INTO artifact_versions(version_id,artifact_id,"
                    "filename,content_type,size_bytes,checksum,path,"
                    "snapshot_path,producing_cell_id,frame_id,created_at,"
                    "env_snapshot_id,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        version_id,
                        artifact_id,
                        filename,
                        content_type,
                        int(size_bytes),
                        checksum,
                        path,
                        snapshot_path,
                        None,
                        frame_id,
                        now,
                        source["env_snapshot_id"],
                        source_envelope,
                    ),
                )
                self._connection.execute(
                    "UPDATE artifacts SET filename=?,content_type=COALESCE(?,"
                    "content_type),latest_version_id=?,updated_at=? "
                    "WHERE artifact_id=?",
                    (filename, content_type, version_id, now, artifact_id),
                )
                self._connection.execute(
                    "INSERT INTO lineage_edges(edge_id,input_version_id,"
                    "output_version_id,producing_cell_id,frame_id,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        f"e-{uuid.uuid4().hex[:12]}",
                        source_version_id,
                        version_id,
                        None,
                        frame_id,
                        now,
                    ),
                )
                if publish is not None:
                    snapshot_path = publish(version_id, artifact_id)
                    self._connection.execute(
                        "UPDATE artifact_versions SET snapshot_path=? "
                        "WHERE version_id=?",
                        (snapshot_path, version_id),
                    )
                self._connection.execute("RELEASE SAVEPOINT artifact_restore")
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.execute("ROLLBACK TO SAVEPOINT artifact_restore")
                    self._connection.execute("RELEASE SAVEPOINT artifact_restore")
                except sqlite3.Error:
                    self._connection.rollback()
                raise
        return {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": filename,
            "path": path,
            "content_type": content_type,
            "size_bytes": int(size_bytes),
            "checksum": checksum,
            "created_at": now,
            "restored_from_version_id": source_version_id,
        }

    def upsert_env_snapshot(self, snapshot: dict) -> str:
        packages = snapshot.get("packages") or []
        packages_json = json.dumps(packages, separators=(",", ":"))
        remote = snapshot.get("remote") or []
        remote_json = json.dumps(remote, separators=(",", ":"), sort_keys=True)
        snapshot_id = env_snapshot_id(
            kind=snapshot.get("kind"),
            python_version=snapshot.get("python_version"),
            implementation=snapshot.get("implementation"),
            platform=snapshot.get("platform"),
            interpreter=snapshot.get("interpreter"),
            environment_name=snapshot.get("environment_name"),
            generation_id=snapshot.get("generation_id"),
            packages_json=packages_json,
            remote_json=remote_json,
        )
        with self._lock:
            exists = self._connection.execute(
                "SELECT 1 FROM env_snapshots WHERE snapshot_id=?", (snapshot_id,)
            ).fetchone()
            if not exists:
                self._connection.execute(
                    "INSERT INTO env_snapshots(snapshot_id,created_at,kind,"
                    "python_version,implementation,platform,package_count,"
                    "packages_json,remote_json,interpreter,environment_name,"
                    "generation_id,generation_confidence,packages_unavailable,"
                    "provenance) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        snapshot_id,
                        self._clock_ms(),
                        snapshot.get("kind"),
                        snapshot.get("python_version"),
                        snapshot.get("implementation"),
                        snapshot.get("platform"),
                        int(snapshot.get("package_count") or len(packages)),
                        packages_json,
                        remote_json if remote else None,
                        snapshot.get("interpreter"),
                        snapshot.get("environment_name"),
                        snapshot.get("generation_id"),
                        # Local capture defaults to verified when its address
                        # includes a generation. Importers may explicitly
                        # lower that claim: a remapped local identity prevents
                        # cross-session references, but does not prove that
                        # package-authored environment metadata was measured
                        # by this installation.
                        (
                            snapshot.get("generation_confidence")
                            if "generation_confidence" in snapshot
                            else ("verified" if snapshot.get("generation_id") else None)
                        ),
                        snapshot.get("packages_unavailable"),
                        # Measured from a kernel generation, or assumed from
                        # this process? The fallback path has always said so
                        # and the INSERT dropped it.
                        snapshot.get("provenance"),
                    ),
                )
                self._connection.commit()
        return snapshot_id

    def delete_env_snapshots_if_unreferenced(self, snapshot_ids) -> int:
        """Delete only named snapshots that no Artifact version still uses."""

        identifiers = tuple(
            dict.fromkeys(str(value) for value in snapshot_ids if value)
        )
        if not identifiers:
            return 0
        marks = "(" + ",".join("?" for _ in identifiers) + ")"
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM env_snapshots WHERE snapshot_id IN "
                f"{marks} AND NOT EXISTS (SELECT 1 FROM artifact_versions "
                "WHERE artifact_versions.env_snapshot_id="
                "env_snapshots.snapshot_id) AND NOT EXISTS (SELECT 1 FROM "
                "artifact_capture_observations WHERE "
                "artifact_capture_observations.env_snapshot_id="
                "env_snapshots.snapshot_id)",
                identifiers,
            )
            self._connection.commit()
        return max(0, int(cursor.rowcount or 0))

    def get_env_snapshot(self, snapshot_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM env_snapshots WHERE snapshot_id=?", (snapshot_id,)
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        try:
            result["packages"] = json.loads(result.pop("packages_json") or "[]")
        except (ValueError, TypeError):
            result.pop("packages_json", None)
            result["packages"] = []
        try:
            result["remote"] = json.loads(result.pop("remote_json") or "[]")
        except (ValueError, TypeError):
            result.pop("remote_json", None)
            result["remote"] = []
        self._read_legacy_python_kernel(result)
        return result

    def _read_legacy_python_kernel(self, snapshot: dict) -> None:
        """Read a Python kernel that 0.2.x recorded under its protocol mode.

        0.2.x stored a Web Python generation's runtime as ``repl``, and its
        capture then froze ``kind: "repl"``, no packages and "repl kernel:
        Python distribution metadata does not apply" into the row. The capture
        path now reads such a generation as Python, but rows are frozen when a
        file is captured, so every artifact made before the upgrade kept
        serving that sentence -- about a Python kernel, labelled captured.

        Corrected here, on the one read every consumer shares (the environment
        route, the session package and the share projection), rather than by
        rewriting the row: ``kind`` is part of the content address, and the
        stored bytes remain the audit record of what 0.2.x wrote.

        Only the label is corrected. The packages were never read, and reading
        the interpreter now would describe it as it is today, not as it was
        when the file was produced -- so the package list is reported unknown,
        never filled in.
        """
        kind = str(snapshot.get("kind") or "")
        if (
            kind not in LEGACY_PYTHON_KERNEL_MODES
            or snapshot.get("packages")
            or snapshot.get("packages_unavailable") != _legacy_mode_verdict(kind)
        ):
            return
        generation_id = snapshot.get("generation_id")
        if generation_id:
            with self._lock:
                try:
                    row = self._connection.execute(
                        "SELECT language FROM kernel_generations "
                        "WHERE generation_id=?",
                        (generation_id,),
                    ).fetchone()
                except sqlite3.Error:
                    row = None
            # The generation is the authority when it survives. A missing one
            # (a deleted session's, or an import that dropped it) leaves the
            # mode name, which 0.2.x only ever gave to Python kernels.
            if row is not None and str(row[0] or "").lower() not in {"", "python"}:
                return
        snapshot["kind"] = "python"
        snapshot["packages_unavailable"] = (
            f"openai4s 0.2.x recorded this Python kernel by its {kind!r} mode "
            "and did not read its packages; the package list is unknown"
        )

    def env_snapshot_for_artifact(
        self, artifact_id: str, version_id: str | None = None
    ) -> dict | None:
        with self._lock:
            if version_id:
                row = self._connection.execute(
                    "SELECT env_snapshot_id FROM artifact_versions "
                    "WHERE version_id=? AND artifact_id=?",
                    (version_id, artifact_id),
                ).fetchone()
            else:
                row = self._connection.execute(
                    "SELECT v.env_snapshot_id FROM artifacts a "
                    "JOIN artifact_versions v ON a.latest_version_id=v.version_id "
                    "WHERE a.artifact_id=?",
                    (artifact_id,),
                ).fetchone()
        snapshot_id = row["env_snapshot_id"] if row else None
        return self._get_env_snapshot(snapshot_id) if snapshot_id else None

    def list_artifacts(self, filters: dict | None = None) -> list[dict]:
        filters = filters or {}
        sql = (
            "SELECT a.artifact_id,a.filename,a.content_type,a.is_user_upload,"
            "a.priority,a.latest_version_id,a.root_frame_id,a.project_id,"
            "a.created_at,v.size_bytes,v.checksum "
            "FROM artifacts a LEFT JOIN artifact_versions v "
            "ON a.latest_version_id=v.version_id"
        )
        clauses, params = [], []
        for key in (
            "project_id",
            "content_type",
            "filename",
            "artifact_id",
            "root_frame_id",
        ):
            if key in filters:
                clauses.append(f"a.{key}=?")
                params.append(filters[key])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY a.created_at DESC"
        with self._lock:
            rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def browse_artifacts(
        self,
        *,
        project_id: str,
        filename_query: str | None = None,
        content_type: str | None = None,
        origin: str | None = None,
        before: tuple[int, str] | None = None,
        limit: int = 50,
        visible_to_user_id: str | None = None,
        kind: str | None = None,
        include_hidden: bool = False,
    ) -> list[dict]:
        """Newest-first keyset page of one project's artifacts.

        ``kind`` is a human category (``ARTIFACT_KINDS``) and
        ``include_hidden`` lists rows hidden from the list (``priority < 0``)
        too, so a hidden file can be found and shown again (ART-12). H-28:
        ``kind`` is the category the card shows (:func:`row_kind`): a PDF or
        an empty file is checked by content after the read, and the read
        continues until the page is full, so the page is never short of rows
        a later read would have found.

        ``before`` is the ``(created_at, artifact_id)`` of the last row of
        the previous page, not an offset. ``created_at`` is a millisecond
        clock and two captures in the same millisecond are ordinary (a
        fixture, a batch harvest), so the ``artifact_id`` tiebreaker is
        what makes the cursor sound: ordering by timestamp alone leaves
        the rest of a tie undefined and a cursor can drop it.

        Priority and team visibility are WHERE conjuncts, not post-filters. Keyset
        ``has_more`` is observed from row counts, so filtering after
        ``LIMIT`` turns a page of hidden rows into a phantom end-of-list.

        ``filename_query`` is a Unicode-lowercased escaped substring match on
        ``filename`` only — never path, checksum, or content type. ``origin`` is
        derived from ``is_user_upload`` (``uploaded`` / ``generated``).
        """
        clauses, params = self._browse_filters(
            project_id=project_id,
            filename_query=filename_query,
            content_type=content_type,
            origin=origin,
            visible_to_user_id=visible_to_user_id,
            kind=kind,
            include_hidden=include_hidden,
        )
        page_size = max(1, int(limit))

        def read(cursor: tuple[int, str] | None) -> list[dict]:
            where = list(clauses)
            values = list(params)
            if cursor is not None:
                before_created, before_id = cursor
                where.append(
                    "(a.created_at < ? OR (a.created_at = ? AND a.artifact_id < ?))"
                )
                values.extend([before_created, before_created, before_id])
            sql = (
                "SELECT a.artifact_id,a.filename,a.content_type,a.is_user_upload,"
                "a.priority,a.latest_version_id,a.root_frame_id,a.project_id,"
                "a.created_at,v.size_bytes,v.checksum,"
                "v.snapshot_path AS snapshot_path,v.path AS path "
                "FROM artifacts a LEFT JOIN artifact_versions v "
                "ON a.latest_version_id=v.version_id WHERE "
                + " AND ".join(where)
                + " ORDER BY a.created_at DESC, a.artifact_id DESC LIMIT ?"
            )
            with self._lock:
                rows = self._connection.execute(sql, (*values, page_size)).fetchall()
            return [dict(row) for row in rows]

        if not kind:
            return read(before)
        # H-28: a PDF or an empty file is filed by its content, which SQL
        # cannot read, so those candidates are checked here. Reads continue
        # past a rejected candidate until the page is full or the listing
        # ends, so the caller's row-count `has_more` stays observed.
        out: list[dict] = []
        cursor = before
        while True:
            batch = read(cursor)
            for row in batch:
                if row_kind(row) != kind:
                    continue
                out.append(row)
                if len(out) == page_size:
                    return out
            if len(batch) < page_size:
                return out
            tail = batch[-1]
            cursor = (int(tail["created_at"] or 0), str(tail["artifact_id"]))

    def browse_artifact_filenames(
        self,
        *,
        project_id: str,
        filename_query: str | None = None,
        content_type: str | None = None,
        origin: str | None = None,
        visible_to_user_id: str | None = None,
        kind: str | None = None,
        include_hidden: bool = False,
    ) -> list[str | None]:
        """R1-UIB-12: the filename of every row ``browse_artifacts`` pages
        through for the same filter, in one unpaged read, so the index can
        say how many match. ``kind`` is decided per row exactly as there (a
        PDF's verdict is reused by checksum)."""
        clauses, params = self._browse_filters(
            project_id=project_id,
            filename_query=filename_query,
            content_type=content_type,
            origin=origin,
            visible_to_user_id=visible_to_user_id,
            kind=kind,
            include_hidden=include_hidden,
        )
        sql = (
            "SELECT a.filename,a.content_type,v.size_bytes,v.checksum,"
            "v.snapshot_path AS snapshot_path,v.path AS path "
            "FROM artifacts a LEFT JOIN artifact_versions v "
            "ON a.latest_version_id=v.version_id WHERE " + " AND ".join(clauses)
        )
        with self._lock:
            rows = [dict(row) for row in self._connection.execute(sql, tuple(params))]
        return [
            row.get("filename") for row in rows if not kind or row_kind(row) == kind
        ]

    def _browse_filters(
        self,
        *,
        project_id: str,
        filename_query: str | None,
        content_type: str | None,
        origin: str | None,
        visible_to_user_id: str | None,
        kind: str | None,
        include_hidden: bool,
    ) -> tuple[list[str], list[Any]]:
        """The WHERE conjuncts of one project listing filter (no cursor)."""
        clauses: list[str] = ["a.project_id=?"]
        params: list[Any] = [project_id]
        if not include_hidden:
            clauses.append("COALESCE(a.priority,0)>=0")
        if kind:
            kind_sql, kind_params = artifact_kind_candidates(kind)
            clauses.append(kind_sql)
            params.extend(kind_params)
        query = (filename_query or "").strip()
        if query:
            clauses.append("openai4s_filename_lower(a.filename) LIKE ? ESCAPE '\\'")
            # An unescaped ``%`` in a filename query would match every filename.
            params.append(like_contains(query.lower()))
        if content_type:
            clauses.append("a.content_type=?")
            params.append(content_type)
        if origin == "uploaded":
            clauses.append("a.is_user_upload=1")
        elif origin == "generated":
            clauses.append("a.is_user_upload=0")
        elif origin:
            raise ValueError("origin must be uploaded or generated")
        if visible_to_user_id is not None:
            clause, clause_params = visible_session_clause(
                visible_to_user_id,
                table="a",
                session_expr="a.root_frame_id",
            )
            clauses.append(clause)
            params.extend(clause_params)
        return clauses, params

    def list_artifact_names(self) -> list[dict]:
        """Store-wide ``(filename, artifact_id, latest_version_id)`` rows.

        The submission-evidence gatherer needs exactly these three columns
        per artifact. ``list_artifacts`` joins versions and sorts by
        recency for the UI's benefit — work that path discards, on a call
        that runs while the kernel worker blocks on the host-call lock.
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT filename,artifact_id,latest_version_id FROM artifacts"
            ).fetchall()
        return [dict(row) for row in rows]

    def artifact_names_for_frame(self, frame_id: str) -> list[str]:
        """Distinct artifact filenames whose captures this frame produced.

        The delegation envelope's ``artifacts`` field and the
        ``require_artifacts`` boundary check read this instead of trusting the
        child's claims.  A newly created version carries its producer on
        ``artifact_versions``.  A later Cell that emits byte-identical output
        intentionally reuses that version and carries its producer on
        ``artifact_capture_observations`` instead; both are durable capture
        evidence and neither may be omitted from the boundary check.
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT a.filename AS filename FROM artifact_versions v "
                "JOIN artifacts a ON v.artifact_id=a.artifact_id "
                "WHERE v.frame_id=? "
                "UNION "
                "SELECT o.filename AS filename "
                "FROM artifact_capture_observations o WHERE o.frame_id=? "
                "ORDER BY filename",
                (frame_id, frame_id),
            ).fetchall()
        return [row["filename"] for row in rows]

    def artifact_evidence_rows_for_frame(
        self, frame_id: str, *, limit: int
    ) -> dict[str, Any]:
        """Raw version, observation, and Cell rows for one producer frame.

        A version counts when its own ``frame_id`` is this frame, or when a
        capture observation on this frame names that ``version_id`` (a reused
        head keeps the original version's frame). Same filename on another
        frame is not a row. ``total`` is the distinct version count before
        ``limit``. Rows are ordered by the frame's capture time descending,
        then ``version_id``: an owned version uses its own ``created_at``; a
        version reached only through an observation uses that observation's
        ``created_at``. No verdict is decided here, and no content hash is
        computed. There is no ``frame_id`` index; this scans, like
        ``artifact_names_for_frame``.
        """
        empty: dict[str, Any] = {
            "versions": [],
            "observations": [],
            "cells": {},
            "total": 0,
        }
        if not isinstance(frame_id, str) or not frame_id.strip():
            return empty
        frame_id = frame_id.strip()
        cap = max(0, int(limit))
        with self._lock:
            versions = [
                dict(row)
                for row in self._connection.execute(
                    _VERSION_EVIDENCE_SQL + " WHERE v.frame_id=?",
                    (frame_id,),
                ).fetchall()
            ]
            observations = [
                dict(row)
                for row in self._connection.execute(
                    "SELECT observation_id,artifact_id,version_id,"
                    "producing_cell_id,frame_id,capture_kind,filename,checksum,"
                    "size_bytes,snapshot_path,created_at "
                    "FROM artifact_capture_observations WHERE frame_id=?",
                    (frame_id,),
                ).fetchall()
            ]
            by_id = {str(row["version_id"]): row for row in versions}
            extra_ids = [
                str(row["version_id"])
                for row in observations
                if str(row["version_id"]) not in by_id
            ]
            for row in self._version_rows_by_id(list(dict.fromkeys(extra_ids))):
                by_id.setdefault(str(row["version_id"]), row)
            obs_by_version: dict[str, list[dict[str, Any]]] = {}
            for row in observations:
                obs_by_version.setdefault(str(row["version_id"]), []).append(row)

            def capture_time(version_id: str) -> int:
                version = by_id[version_id]
                if version.get("frame_id") == frame_id:
                    return int(version.get("created_at") or 0)
                stamps = [
                    int(item.get("created_at") or 0)
                    for item in obs_by_version.get(version_id, ())
                ]
                if stamps:
                    return max(stamps)
                return int(version.get("created_at") or 0)

            ordered = sorted(
                by_id,
                key=lambda version_id: (-capture_time(version_id), version_id),
            )
            total = len(ordered)
            kept = ordered[:cap]
            kept_set = set(kept)
            cell_ids: list[str] = []
            for version_id in kept:
                cell_id = by_id[version_id].get("producing_cell_id")
                if isinstance(cell_id, str) and cell_id:
                    cell_ids.append(cell_id)
            kept_observations = [
                row for row in observations if str(row["version_id"]) in kept_set
            ]
            for row in kept_observations:
                cell_id = row.get("producing_cell_id")
                if isinstance(cell_id, str) and cell_id:
                    cell_ids.append(cell_id)
            return {
                "versions": [by_id[version_id] for version_id in kept],
                "observations": kept_observations,
                "cells": self._execution_cells(list(dict.fromkeys(cell_ids))),
                "total": total,
            }

    def _version_rows_by_id(self, version_ids: list[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for start in range(0, len(version_ids), _SQL_VARIABLE_CHUNK):
            chunk = version_ids[start : start + _SQL_VARIABLE_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            fetched = self._connection.execute(
                _VERSION_EVIDENCE_SQL + f" WHERE v.version_id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            rows.extend(dict(row) for row in fetched)
        return rows

    def _execution_cells(self, cell_ids: list[str]) -> dict[str, dict[str, Any]]:
        cells: dict[str, dict[str, Any]] = {}
        for start in range(0, len(cell_ids), _SQL_VARIABLE_CHUNK):
            chunk = cell_ids[start : start + _SQL_VARIABLE_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            fetched = self._connection.execute(
                "SELECT producing_cell_id,status,frame_id FROM execution_log "
                f"WHERE producing_cell_id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for row in fetched:
                cells[str(row["producing_cell_id"])] = {
                    "status": row["status"],
                    "frame_id": row["frame_id"],
                }
        return cells

    def resolve_artifact_path(self, ident: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT COALESCE(snapshot_path, path) AS p FROM artifact_versions "
                "WHERE version_id=?",
                (ident,),
            ).fetchone()
            if row:
                return row["p"]
            row = self._connection.execute(
                "SELECT COALESCE(v.snapshot_path, v.path) AS p FROM artifacts a "
                "JOIN artifact_versions v ON a.latest_version_id=v.version_id "
                "WHERE a.artifact_id=?",
                (ident,),
            ).fetchone()
        return row["p"] if row else None

    def version_for_path(
        self, path: str, *, root_frame_id: str | None, project_id: str
    ) -> str | None:
        """The version a live path or frozen snapshot belongs to, in one session.

        Scope is keyword-only and required, so an unscoped call is
        unrepresentable rather than defaulted. It has to be: `artifact_versions`
        carries no project column, this was the one artifact read keyed on a
        filesystem path rather than an id, and the identity fallback below scans
        *every* row in the database. An agent could hand it any absolute path
        and learn whether another project held a version for it -- and the id it
        got back then passed unvalidated into `prov_record`, whose lineage read
        returns the input version's filename and path. An existence oracle that
        escalates to disclosure.

        The predicates go into both SELECTs rather than filtering afterwards.
        Post-filtering is wrong and not merely slower: this returns one best
        candidate, so discarding a foreign winner would answer None even when an
        in-scope version for the same path exists further down the list.
        """
        root_clause = (
            "a.root_frame_id=?"
            if root_frame_id is not None
            else "a.root_frame_id IS NULL"
        )
        root_args: tuple = (root_frame_id,) if root_frame_id is not None else ()
        scope_args = (project_id, *root_args)
        with self._lock:
            # host.artifact_path(version_id) returns this version's immutable
            # snapshot. Resolve it before the mutable path's latest version;
            # otherwise a real kernel read cannot recover its input identity.
            snapshot = self._connection.execute(
                "SELECT v.version_id FROM artifact_versions v "
                "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                f"WHERE a.project_id=? AND {root_clause} AND v.snapshot_path=? "
                "ORDER BY v.created_at DESC, v.rowid DESC LIMIT 1",
                (*scope_args, str(path)),
            ).fetchone()
            if snapshot:
                return snapshot["version_id"]
            exact = self._connection.execute(
                "SELECT v.version_id,v.created_at,v.rowid AS version_rowid "
                "FROM artifact_versions v "
                "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                f"WHERE a.project_id=? AND {root_clause} AND v.path=? "
                "ORDER BY v.created_at DESC, v.rowid DESC LIMIT 1",
                (*scope_args, str(path)),
            ).fetchone()
            identity = self._identify_file(path)
            if identity is None:
                return exact["version_id"] if exact else None
            if exact:
                candidates = self._connection.execute(
                    "SELECT v.version_id,v.path,v.snapshot_path FROM artifact_versions v "
                    "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                    f"WHERE a.project_id=? AND {root_clause} AND "
                    "(v.created_at>? OR (v.created_at=? AND v.rowid>?)) "
                    "ORDER BY v.created_at DESC, v.rowid DESC",
                    (
                        *scope_args,
                        exact["created_at"],
                        exact["created_at"],
                        exact["version_rowid"],
                    ),
                ).fetchall()
            else:
                candidates = self._connection.execute(
                    "SELECT v.version_id,v.path,v.snapshot_path FROM artifact_versions v "
                    "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                    f"WHERE a.project_id=? AND {root_clause} "
                    "ORDER BY v.created_at DESC, v.rowid DESC",
                    scope_args,
                ).fetchall()
        for candidate in candidates:
            snapshot_path = candidate["snapshot_path"]
            if self._identify_file(candidate["path"]) == identity or (
                snapshot_path is not None
                # A snapshot is a regular file, so resolving it keeps its stored
                # basename: skip the realpath for every row that cannot match.
                and os.path.normcase(os.path.basename(snapshot_path))
                == os.path.basename(identity)
                and self._identify_file(snapshot_path) == identity
            ):
                return candidate["version_id"]
        return exact["version_id"] if exact else None

    def version_meta(self, version_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM artifact_versions WHERE version_id=?", (version_id,)
            ).fetchone()
        return dict(row) if row else None

    def record_dataset_verification(
        self,
        version_id: str,
        source: Any,
        *,
        root_frame_id: str | None,
        project_id: str,
    ) -> None:
        """Consume one native import receipt after its frozen capture committed.

        Only the trusted native committer calls this method. Source JSON is a
        declaration, not authority: its exact bytes and the captured version
        must match before this separate receipt is written. There is no Host
        RPC, package-import field or agent SQL write path to this table.
        """
        encoded = _encode_source(source)
        dataset = source.get("dataset") if isinstance(source, dict) else None
        with self._lock:
            row = self._connection.execute(
                "SELECT v.source,v.checksum,v.size_bytes,v.snapshot_path "
                "FROM artifact_versions v JOIN artifacts a "
                "ON a.artifact_id=v.artifact_id WHERE v.version_id=? "
                "AND a.root_frame_id IS ? AND a.project_id=?",
                (version_id, root_frame_id, project_id),
            ).fetchone()
            if (
                row is None
                or not isinstance(encoded, str)
                or row["source"] != encoded
                or not row["snapshot_path"]
                or not isinstance(dataset, dict)
                or not isinstance(row["checksum"], str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", row["checksum"]) is None
                or source.get("kind") != "dataset_input"
                or source.get("database") != "zenodo"
                or dataset.get("provider") != "zenodo"
                or dataset.get("access_right") != "open"
                or not isinstance(dataset.get("record_id"), str)
                or re.fullmatch(r"[1-9][0-9]{0,19}", dataset["record_id"]) is None
                or not isinstance(dataset.get("file_key"), str)
                or not dataset["file_key"].strip()
                or len(dataset["file_key"]) > 512
                or not isinstance(dataset.get("declared_checksum"), str)
                or re.fullmatch(
                    r"md5:[0-9a-fA-F]{32}|sha256:[0-9a-fA-F]{64}",
                    dataset["declared_checksum"],
                )
                is None
                or dataset.get("file_verification")
                != "size_and_source_checksum_verified"
                or dataset.get("local_sha256") != row["checksum"]
                or type(dataset.get("downloaded_bytes")) is not int
                or dataset["downloaded_bytes"] != row["size_bytes"]
                or type(dataset.get("declared_size_bytes")) is not int
                or dataset["declared_size_bytes"] != row["size_bytes"]
            ):
                raise ValueError(
                    "native dataset receipt does not match its Artifact version"
                )
            expected = (
                hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
                row["checksum"],
                row["size_bytes"],
                row["snapshot_path"],
                root_frame_id,
                project_id,
            )
            existing = self._connection.execute(
                "SELECT source_sha256,checksum,size_bytes,snapshot_path,root_frame_id,project_id "
                "FROM dataset_verification_receipts WHERE version_id=?",
                (version_id,),
            ).fetchone()
            if existing is not None:
                if tuple(existing) != expected:
                    raise ValueError("dataset verification receipt is immutable")
                return
            try:
                self._connection.execute(
                    "INSERT INTO dataset_verification_receipts "
                    "(version_id,source_sha256,checksum,size_bytes,snapshot_path,root_frame_id,project_id,verified_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (version_id, *expected, self._clock_ms()),
                )
                self._connection.commit()
            except BaseException:
                # A later audit write shares this connection and must not
                # commit verification authority from a failed native import.
                self._connection.rollback()
                raise

    def dataset_input_is_verified(
        self, version: dict | None, *, root_frame_id: str | None, project_id: str
    ) -> bool:
        """Verify the exact version metadata being projected, not a newer read."""
        if not isinstance(version, dict):
            return False
        with self._lock:
            row = self._connection.execute(
                "SELECT v.source,v.checksum,v.size_bytes,v.snapshot_path,r.source_sha256,"
                "r.checksum AS verified_checksum,r.size_bytes AS verified_size,"
                "r.snapshot_path AS verified_snapshot "
                "FROM dataset_verification_receipts r JOIN artifact_versions v "
                "ON v.version_id=r.version_id JOIN artifacts a "
                "ON a.artifact_id=v.artifact_id WHERE v.version_id=? "
                "AND a.root_frame_id IS ? AND a.project_id=? "
                "AND r.root_frame_id IS a.root_frame_id AND r.project_id=a.project_id",
                (version.get("version_id"), root_frame_id, project_id),
            ).fetchone()
        return bool(
            row is not None
            and isinstance(row["source"], str)
            and version.get("source") == row["source"]
            and version.get("checksum") == row["checksum"]
            and type(version.get("size_bytes")) is int
            and version["size_bytes"] == row["size_bytes"]
            and hashlib.sha256(row["source"].encode("utf-8")).hexdigest()
            == row["source_sha256"]
            and row["checksum"] == row["verified_checksum"]
            and row["size_bytes"] == row["verified_size"]
            and row["snapshot_path"] == row["verified_snapshot"]
        )

    def set_version_source(self, version_id: str, source: Any) -> None:
        """Bind harvest/retrieval provenance onto an existing version."""

        encoded = _encode_source(source)
        with self._lock:
            self._connection.execute(
                "UPDATE artifact_versions SET source=? WHERE version_id=?",
                (encoded, version_id),
            )
            self._connection.commit()

    def list_capture_observations(
        self,
        *,
        artifact_id: str | None = None,
        version_id: str | None = None,
    ) -> list[dict]:
        """Return capture audit rows in their durable global order."""
        with self._lock:
            return self._observations.list(
                artifact_id=artifact_id,
                version_id=version_id,
            )

    def capture_observation_cursor(
        self,
        *,
        root_frame_id: str | None = None,
        project_id: str | None = None,
    ) -> int:
        with self._lock:
            return self._observations.cursor(
                root_frame_id=root_frame_id,
                project_id=project_id,
            )

    def capture_observations_since(
        self,
        cursor: int,
        *,
        root_frame_id: str | None,
        project_id: str,
        limit: int = MAX_DELIVERY_OBSERVATIONS,
    ) -> list[dict]:
        with self._lock:
            bounded = max(1, min(int(limit), MAX_DELIVERY_OBSERVATIONS))
            rows = self._observations.since(
                cursor,
                root_frame_id=root_frame_id,
                project_id=project_id,
                limit=bounded + 1,
            )
            if len(rows) > bounded:
                raise RuntimeError(
                    "Artifact capture observation delta exceeds the safe limit"
                )
            return rows

    def list_root_artifact_versions(self, root_frame_id: str) -> dict[str, list[dict]]:
        """Every version of one session's Artifacts in a single read, keyed by
        Artifact and newest first, with the snapshot path ``list_versions``
        omits and the live ``path`` it was captured from (H-23), and when it
        was saved (R1-UIB-11)."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT v.version_id,v.artifact_id,v.filename,v.checksum,"
                "v.snapshot_path,v.path,v.created_at "
                "FROM artifact_versions v JOIN artifacts a "
                "ON a.artifact_id=v.artifact_id WHERE a.root_frame_id=? "
                "ORDER BY v.created_at DESC, v.rowid DESC",
                (root_frame_id,),
            ).fetchall()
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(str(row["artifact_id"]), []).append(dict(row))
        return grouped

    def artifact_ids_versioned_since(
        self, root_frame_id: str, since_ms: int
    ) -> set[str]:
        """The session's artifacts that gained a version at or after ``since_ms``.

        A file created then has its first version then; one only rewritten
        then has a later version than its row's ``created_at`` says (M-59).
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT DISTINCT v.artifact_id FROM artifact_versions v "
                "JOIN artifacts a ON a.artifact_id=v.artifact_id "
                "WHERE a.root_frame_id=? AND v.created_at>=?",
                (root_frame_id, int(since_ms)),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def list_versions(self, artifact_id: str) -> list[dict]:
        with self._lock:
            latest = self._connection.execute(
                "SELECT latest_version_id FROM artifacts WHERE artifact_id=?",
                (artifact_id,),
            ).fetchone()
            rows = self._connection.execute(
                # `source` is the retrieval provenance envelope. It was
                # written on every retrieved version and selected by nothing,
                # so a figure built on a live API fetch was indistinguishable
                # from one computed out of thin air. The gateway projects it
                # through an allowlist before any of it reaches a client.
                "SELECT version_id,filename,content_type,size_bytes,checksum,"
                "producing_cell_id,frame_id,created_at,source FROM "
                "artifact_versions WHERE artifact_id=? "
                "ORDER BY created_at DESC, rowid DESC",
                (artifact_id,),
            ).fetchall()
        latest_version_id = latest["latest_version_id"] if latest else None
        result = []
        for index, row in enumerate(rows):
            item = dict(row)
            item["is_latest"] = row["version_id"] == latest_version_id
            item["ordinal"] = len(rows) - index
            result.append(item)
        return result

    def update_version_path(
        self,
        version_id: str,
        path: str,
        size_bytes: int | None = None,
        checksum: str | None = None,
    ) -> None:
        sets = ["path=?"]
        params: list = [path]
        if size_bytes is not None:
            sets.append("size_bytes=?")
            params.append(size_bytes)
        if checksum is not None:
            sets.append("checksum=?")
            params.append(checksum)
        params.append(version_id)
        self._execute(
            f"UPDATE artifact_versions SET {','.join(sets)} WHERE version_id=?",
            tuple(params),
        )

    def set_version_snapshot(self, version_id: str, snapshot_path: str) -> None:
        self._execute(
            "UPDATE artifact_versions SET snapshot_path=? WHERE version_id=?",
            (snapshot_path, version_id),
        )

    def set_priority(self, artifact_id: str, priority: int) -> dict | None:
        self._execute(
            "UPDATE artifacts SET priority=?,updated_at=? WHERE artifact_id=?",
            (int(priority), self._clock_ms(), artifact_id),
        )
        return self._get_artifact(artifact_id)

    def set_latest_version(self, artifact_id: str, version_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT version_id FROM artifact_versions WHERE version_id=? "
                "AND artifact_id=?",
                (version_id, artifact_id),
            ).fetchone()
        if not row:
            return None
        self._execute(
            "UPDATE artifacts SET latest_version_id=?,updated_at=? "
            "WHERE artifact_id=?",
            (version_id, self._clock_ms(), artifact_id),
        )
        return self._get_artifact(artifact_id)

    def add_lineage_edge(
        self,
        *,
        input_version_id: str,
        output_version_id: str,
        producing_cell_id: str | None = None,
        frame_id: str | None = None,
    ) -> None:
        self._execute(
            "INSERT INTO lineage_edges(edge_id,input_version_id,"
            "output_version_id,producing_cell_id,frame_id,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                f"e-{uuid.uuid4().hex[:12]}",
                input_version_id,
                output_version_id,
                producing_cell_id,
                frame_id,
                self._clock_ms(),
            ),
        )

    def lineage_inputs(
        self,
        version_id: str,
        *,
        producing_cell_id: str | None = None,
    ) -> list[dict]:
        producer_clause = (
            " AND le.producing_cell_id IS ?" if producing_cell_id is not None else ""
        )
        params: tuple[Any, ...] = (
            (version_id, producing_cell_id)
            if producing_cell_id is not None
            else (version_id,)
        )
        with self._lock:
            rows = self._connection.execute(
                "SELECT DISTINCT le.input_version_id, av.filename, av.path "
                "FROM lineage_edges le LEFT JOIN artifact_versions av "
                "ON le.input_version_id=av.version_id "
                "WHERE le.output_version_id=?" + producer_clause,
                params,
            ).fetchall()
        return [
            {
                "version_id": row["input_version_id"],
                "filename": row["filename"],
                "path": row["path"],
            }
            for row in rows
        ]

    def lineage_edges_for(self, version_id: str, direction: str) -> list[dict]:
        column_from = "output_version_id" if direction == "up" else "input_version_id"
        column_to = "input_version_id" if direction == "up" else "output_version_id"
        with self._lock:
            rows = self._connection.execute(
                f"SELECT DISTINCT {column_to} AS nxt FROM lineage_edges "
                f"WHERE {column_from}=?",
                (version_id,),
            ).fetchall()
        return [row["nxt"] for row in rows]

    def producing_cell_for_version(self, version_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT el.code, el.frame_id, el.producing_cell_id "
                "FROM artifact_versions av "
                "LEFT JOIN execution_log el "
                "ON av.producing_cell_id=el.producing_cell_id "
                "WHERE av.version_id=?",
                (version_id,),
            ).fetchone()
        return dict(row) if row and row["code"] is not None else None

    def _execute(self, sql: str, params: tuple = ()) -> None:
        if self._execute_callback is not None:
            self._execute_callback(sql, params)
            return
        with self._lock:
            self._connection.execute(sql, params)
            self._connection.commit()


__all__ = [
    "ArtifactRepository",
    "env_snapshot_id",
    "file_identity",
    "same_file_path",
]
