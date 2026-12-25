"""Executed-code view and hierarchical sources export (root + delegated frames).

A session's executed code is spread across per-frame ``execution_log`` rows:
the root Notebook cells under the root frame, every delegated child Cell
under its own ``kind='delegate'`` frame (see ``openai4s/agent/cell_record.py``),
nested children recursively below those.  This service is the one read-only
place that assembles the hierarchy:

* :meth:`ExecutionSourcesService.projection` — a bounded, typed JSON tree for
  the UI's "Executed code" surface.  Frames carry name/parent/depth/status/
  order and per-frame counts; cells carry order, language, status, source
  SHA-256, kernel generation, environment identity, and artifact-version
  links.  Code text is deliberately NOT inlined — the existing per-frame
  ``GET /frames/{fid}/execution-log`` route serves it.
* :meth:`ExecutionSourcesService.export` — ``sources.zip``: the executed
  source files themselves (``root/`` + ``children/<ordinal>_<name>_<fid8>/``
  recursively), per-frame ``session.py``/``session.R`` concatenations with
  ``# %%`` separators, a NEW ``manifest.json`` (this is not the notebook
  bundle's manifest, which stays untouched), and a bilingual README pair
  warning that cells ran in a persistent kernel.

The export carries ONLY ``execution_log`` fields plus public metadata: never
conversation prompts, host payloads, stdout/stderr, or credentials.  Failed
and interrupted cells are included and marked — dropping them would make the
archive describe a run that went smoothly, which is the one thing a reader
must not conclude.

Both surfaces are deliberately the RAW execution history: rows the
read-only Notebook projection hides (protocol-only ``host.submit_output``
completion cells, non-scientific unpinned cells) are counted, listed, and
exported here.  Per-frame ``counts`` can therefore exceed the entries the
frame's own ``/execution-log`` route renders — that route is the Notebook's
curated view; this one is the audit trail.

Determinism: fixed ZIP timestamps, sorted entries, canonical JSON, and a
``generated_at`` DERIVED from the newest stored ``created_at`` rather than
from the wall clock, so exporting the same durable history twice — including
across a daemon restart — yields byte-identical archives.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from functools import cache
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from openai4s.artifact_restore import snapshot_file_name
from openai4s.server.urls import artifact_version_url
from openai4s.storage.branch_projection import project_branch_records

#: Hard bounds so one projection cannot become an unbounded walk: delegation
#: fan-out is capped at 48 with MAX_DEPTH 4, so real trees are far smaller.
_MAX_FRAMES = 200
_MAX_CELLS_PER_FRAME = 2000
_MAX_DEPTH = 12
# Source is duplicated into an individual Cell file and a per-language
# session file before ZIP compression.  Bound the uncompressed input, not the
# compressed response: highly compressible source is still expensive while
# those copies are being assembled in the shared daemon.
_MAX_EXPORT_SOURCE_BYTES = 16 * 1024 * 1024
_MAX_EXPORT_CELL_BYTES = 4 * 1024 * 1024


class ExecutionSourcesExportTooLarge(ValueError):
    """The requested source archive exceeds its host-memory safety budget."""


_README_EN = """# Executed code sources

This archive is the execution history of one OpenAI4S session: the exact
source code every recorded Cell ran, for the root session (`root/`) and every
delegated child frame (`children/<ordinal>_<name>_<frameid8>/`, nested
recursively), in true execution order.  Failed and interrupted cells are
included and marked by status in the file name (e.g. `cell_0002_error.py`).

* Cells ran sequentially in a **persistent kernel**: earlier cells created
  the variables, imports, and files that later cells rely on.  A single cell
  file is therefore **not guaranteed to run standalone**.  Each frame's
  `session.py` / `session.R` concatenates its cells in order with `# %%`
  separators, which is the closest runnable rendering of the history.
* `manifest.json` describes every frame and cell: ids, order, language,
  status, source SHA-256, kernel generation, environment identity, and
  artifact-version links.
* The archive contains only executed source code and public execution
  metadata — no conversation prompts, no host payloads, no cell output,
  and no credentials.
"""

_README_ZH = """# 已执行代码源文件

本压缩包是一个 OpenAI4S 会话的执行历史：根会话（`root/`）以及每个被委派的
子 frame（`children/<序号>_<名称>_<frameid8>/`，递归嵌套）中每个已记录单元
实际执行的源代码，按真实执行顺序排列。失败与被中断的单元一并包含，并在
文件名中标注状态（例如 `cell_0002_error.py`）。

* 这些单元是在**持久内核**中顺序执行的：前面的单元创建了后面单元所
  依赖的变量、导入与文件，因此**单个单元文件不保证可以独立运行**。每个
  frame 的 `session.py` / `session.R` 用 `# %%` 分隔符按顺序拼接了该 frame
  的全部单元，是最接近可运行形态的历史呈现。
* `manifest.json` 描述了每个 frame 与单元：id、顺序、语言、状态、源代码
  SHA-256、内核 generation、环境标识以及产物版本关联。
* 压缩包只包含已执行的源代码与公开的执行元数据——不含对话提示词、host
  载荷、单元输出或任何凭据。
"""


def last_writers(cells: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """R2-8: filename -> the Cell, among ``cells`` in order, that wrote it last.

    From each Cell's stored ``files_written`` (the worker's own write audit),
    so it names the Cell whose bytes the file still holds.
    """
    writers: dict[str, str] = {}
    for cell in cells:
        cell_id = cell.get("producing_cell_id")
        written = cell.get("files_written")
        if not isinstance(cell_id, str) or not cell_id or not isinstance(written, list):
            continue
        for name in written:
            if isinstance(name, str) and name:
                writers[name] = cell_id
    return writers


class _SweptFiles:
    """R2-8: which Cell of a sub-agent wrote the file a version was made from.

    A sub-agent's write audit tells its Cells' files apart by name, and a
    rename in the workbench gives every version of a file the new name. Two
    records keep the one it was swept under. The Cell whose sweep registered
    the version lists every file it found. And the version's frozen copy is
    named after its file (:func:`snapshot_file_name`), in ASCII letters and
    digits only, so the copies of, say, 剂量.png and 生存.png have one name.

    The version can therefore be of the files that the sub-agent wrote, that
    sweep found and this copy name fits. If one Cell wrote all of them, it is
    that Cell. If not, the name of today decides, unless a rename may have
    given it: either nothing has changed the file's record since the version
    was saved, or every file which that sweep lists under this copy name still
    goes by one of those names. (Files that traded names, by way of a third,
    are not told apart.) Otherwise no Cell is named.
    """

    def __init__(
        self, store: Any, version_rows: Callable[[], Iterable[Mapping[str, Any]]]
    ) -> None:
        self._version_meta = getattr(store, "version_meta", None)
        self._get_artifact = getattr(store, "get_artifact", None)
        self._cell_detail = getattr(store, "cell_detail", None)
        self._version_rows = version_rows
        self._copies: dict[str, tuple[int, str] | None] = {}
        self._found: dict[str, list[str]] = {}
        self._indexes: dict[tuple[str, str, int], dict[str, list[str]]] = {}
        self._called: dict[str, dict[tuple[int, str], set[str]]] = {}
        self._fits: dict[
            tuple[str, str, tuple[int, str]], tuple[dict[str, str], bool]
        ] = {}

    def writer(
        self, row: Mapping[str, Any], artifact_id: str, names: Mapping[str, str]
    ) -> str | None:
        """The one of the sub-agent's Cells, given as :func:`last_writers`."""
        today = str(row["filename"])
        copy = self._copy_name(row["version_id"])
        if copy is None or row.get("observation_id"):
            # Nothing is named after the file; or a capture record, which
            # keeps the name it was swept under itself.
            return names.get(today)
        key = (row["frame_id"], row["producing_cell_id"], copy)
        if key not in self._fits:
            self._fits[key] = self._fitting(*key, names)
        fits, names_kept = self._fits[key]
        writers = set(fits.values())
        if len(writers) < 2:
            return next(iter(writers), None)
        if names_kept or self._unchanged(row, artifact_id):
            return fits.get(today)
        return None

    def _fitting(
        self,
        frame_id: str,
        cell_id: str,
        copy: tuple[int, str],
        names: Mapping[str, str],
    ) -> tuple[dict[str, str], bool]:
        """The files a version can be of, each with its writer; and whether no
        file of its sweep can have been given another one's name."""
        length, copy_name = copy
        found = self._files_found(cell_id)
        alike = set(self._index("cell", cell_id, found, length).get(copy_name, ()))
        fits = {
            name: names[name]
            for name in self._index("frame", frame_id, names, length).get(copy_name, ())
            if name in alike or not found  # the sweep's Cell may have no row
        }
        names_kept = (
            bool(alike)
            and len(set(fits.values())) > 1
            and alike <= self._names_of_today(cell_id).get(copy, set())
        )
        return fits, names_kept

    def _copy_name(self, version_id: str) -> tuple[int, str] | None:
        """How long the prefix of a version's frozen copy is (a long name is
        cut to the room it leaves), and what follows it."""
        if version_id not in self._copies:
            read = self._version_meta
            meta = (read(version_id) if callable(read) else None) or {}
            name = Path(str(meta.get("snapshot_path") or "")).name
            prefix, separator, _ = name.partition("__")
            length = len(prefix)
            self._copies[version_id] = (length, name[length:]) if separator else None
        return self._copies[version_id]

    def _index(
        self, kind: str, owner: str, names: Iterable[str], length: int
    ) -> dict[str, list[str]]:
        """``names`` by what follows such a prefix in the name of their copies."""
        key = (kind, owner, length)
        if key not in self._indexes:
            index = self._indexes[key] = {}
            for name in names:
                copy_name = snapshot_file_name("v" * length, name)[length:]
                index.setdefault(copy_name, []).append(name)
        return self._indexes[key]

    def _files_found(self, cell_id: str) -> list[str]:
        """Every file that the sweep after this Cell registered."""
        if cell_id not in self._found:
            read = self._cell_detail
            cell = (read(cell_id) if callable(read) else None) or {}
            self._found[cell_id] = [
                name
                for key in ("figures", "files_written")
                for name in cell.get(key) or []
                if isinstance(name, str) and name
            ]
        return self._found[cell_id]

    def _names_of_today(self, cell_id: str) -> dict[tuple[int, str], set[str]]:
        """What the files that a Cell's sweep registered are called by now, by
        the name of their copies."""
        if cell_id not in self._called:
            called = self._called[cell_id] = {}
            for row in self._version_rows():
                if row.get("producing_cell_id") == cell_id:
                    copy = self._copy_name(str(row.get("version_id")))
                    if copy is not None:
                        called.setdefault(copy, set()).add(str(row.get("filename")))
        return self._called[cell_id]

    def _unchanged(self, row: Mapping[str, Any], artifact_id: str) -> bool:
        """Whether nothing, so no rename either, has touched the file's record
        since this version was saved."""
        read = self._get_artifact
        artifact = (read(artifact_id) if callable(read) else None) or {}
        since = artifact.get("updated_at")
        return isinstance(since, int) and since <= _int_or_zero(row.get("created_at"))


def output_artifact_bindings(
    store: Any,
    frame_id: str,
    *,
    cell_ids: set[str] | None = None,
    producer_frame_id: str | None = None,
    producer_frames: Mapping[str, str] | None = None,
    newest_only: bool = False,
    delegated_writers: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Read capture relationships once, bounded by the owning session and Cells.

    A delegated frame keeps its own execution log but its captures belong to
    the ancestor session. Exact Cell identities, never names or Artifact heads,
    join the relationships to the already branch-projected Notebook rows.
    Compatibility stores without artifact readers have no confirmed bindings;
    failures of readers that do exist propagate rather than claiming absence.

    ``newest_only`` keeps one row per ``(cell, filename)``: the version the
    store recorded last (``created_at``, then version ordinal). A cell that
    calls ``host.save_artifact`` and then keeps writing the same file owns two
    versions of it, and the file it left behind is the newer one.

    R2-8: a file a delegated child's kernel wrote is registered by its
    ancestor's sweep (H-76): the ancestor Cell is the row's producer and the
    child is its ``frame_id``. Such a row binds to its producing Cell when its
    frame was delegated from that Cell's own frame -- a frame the store does
    not know, or one outside that line, still binds nothing. And
    ``delegated_writers`` (sub-frame -> :func:`last_writers` of its Cells)
    binds it to the child Cell that wrote the file as well: the one join by
    name, held to a single delegated frame the row itself names, and never
    made for a row one of that frame's own Cells produced. The name is the one
    the file was captured under, not the one a rename gave it since
    (:class:`_SweptFiles`).
    """
    artifact_reader = getattr(store, "list_artifacts", None)
    version_reader = getattr(store, "list_versions", None)
    if (
        not callable(artifact_reader)
        or not callable(version_reader)
        or cell_ids == set()
        or producer_frames == {}
    ):
        return {}
    frame_reader = getattr(store, "get_frame", None)
    frame = frame_reader(frame_id) if callable(frame_reader) else None
    owning_root = str((frame or {}).get("root_frame_id") or frame_id)
    observation_reader = getattr(store, "list_artifact_capture_observations", None)
    bindings: dict[str, dict[tuple[str, str, str], dict[str, str]]] = {}
    ranks: dict[str, dict[tuple[str, str, str], tuple[int, int]]] = {}
    lines: dict[str, tuple[str, ...]] = {}
    if isinstance(frame, Mapping) and not frame.get("parent_id"):
        lines[frame_id] = ()  # already read: the viewed frame is no sub-frame

    def delegated_from(sub_frame: str) -> tuple[str, ...]:
        """The frames ``sub_frame`` was delegated from, nearest first."""
        line = lines.get(sub_frame)
        if line is None:
            found: list[str] = []
            current = sub_frame
            while callable(frame_reader) and len(found) <= _MAX_DEPTH:
                parent = (frame_reader(current) or {}).get("parent_id")
                if (
                    not isinstance(parent, str)
                    or not parent
                    or parent == sub_frame
                    or parent in found
                ):
                    break
                found.append(parent)
                current = parent
            line = lines[sub_frame] = tuple(found)
        return line

    def under(row_frame: Any, owner: str) -> bool:
        """A row with no frame, the owner's own, or one delegated from it."""
        if row_frame is None or row_frame == owner:
            return True
        return isinstance(row_frame, str) and owner in delegated_from(row_frame)

    def child_writer(row: Mapping[str, Any], artifact_id: str) -> str | None:
        """The delegated frame's Cell that wrote this version's file, for a row
        an ancestor's sweep registered under that frame."""
        row_frame, cell_id = row.get("frame_id"), row["producing_cell_id"]
        if not delegated_writers or not isinstance(row_frame, str):
            return None
        names = delegated_writers.get(row_frame)
        if not names or not delegated_from(row_frame):
            return None
        if producer_frames is not None:
            own = producer_frames.get(cell_id) == row_frame
        else:
            own = cell_ids is not None and cell_id in cell_ids
        return None if own else swept.writer(row, artifact_id, names)

    artifact_ids = [
        artifact["artifact_id"]
        for artifact in artifact_reader({"root_frame_id": owning_root})
        if artifact.get("artifact_id")
        and artifact.get("root_frame_id", owning_root) == owning_root
    ]
    versions_of = cache(lambda artifact_id: list(version_reader(artifact_id)))
    swept = _SweptFiles(
        store, lambda: (row for one in artifact_ids for row in versions_of(one))
    )
    for artifact_id in artifact_ids:
        versions = versions_of(artifact_id)
        valid_versions = {row.get("version_id") for row in versions}
        # Observations point at one of these versions, so a single recency
        # map (from the version rows, which carry both fields) orders both.
        recency = {
            row.get("version_id"): (
                _int_or_zero(row.get("created_at")),
                _int_or_zero(row.get("ordinal")),
            )
            for row in versions
        }
        observations = (
            observation_reader(artifact_id=artifact_id)
            if callable(observation_reader)
            else []
        )
        for row in [*versions, *observations]:
            cell_id = row.get("producing_cell_id")
            version_id = row.get("version_id")
            filename = row.get("filename")
            if (
                not all(
                    isinstance(value, str) and value
                    for value in (cell_id, version_id, filename)
                )
                or version_id not in valid_versions
            ):
                continue
            row_frame = row.get("frame_id")
            bound_to: list[str] = []
            if (
                (cell_ids is None or cell_id in cell_ids)
                and (
                    producer_frames is None
                    or (
                        cell_id in producer_frames
                        and under(row_frame, producer_frames[cell_id])
                    )
                )
                and (producer_frame_id is None or under(row_frame, producer_frame_id))
            ):
                bound_to.append(cell_id)
            writer = child_writer(row, artifact_id)
            if writer and writer not in bound_to:
                bound_to.append(writer)
            if not bound_to:
                continue
            try:
                url = artifact_version_url(version_id)
            except ValueError:
                continue  # An unrepresentable imported ID is not a latest link.
            key = (filename, str(artifact_id), version_id)
            for bound in bound_to:
                bindings.setdefault(bound, {})[key] = {
                    "filename": filename,
                    "artifact_id": str(artifact_id),
                    "version_id": version_id,
                    "url": url,
                }
                ranks.setdefault(bound, {})[key] = recency.get(version_id, (0, 0))
    if newest_only:
        for cell_id, rows in bindings.items():
            newest: dict[str, tuple[str, str, str]] = {}
            for key in sorted(rows):
                current = newest.get(key[0])
                # Deterministic: recency first, then the sorted key itself.
                if current is None or ranks[cell_id][key] >= ranks[cell_id][current]:
                    newest[key[0]] = key
            keep = set(newest.values())
            bindings[cell_id] = {key: row for key, row in rows.items() if key in keep}
    return {
        cell_id: [rows[key] for key in sorted(rows)]
        for cell_id, rows in bindings.items()
    }


def _int_or_zero(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class ExecutionSourcesService:
    """Read-only projection/export of the per-frame executed-code hierarchy."""

    def __init__(self, store: Any) -> None:
        self.store = store

    # -- JSON projection -------------------------------------------------
    def projection(
        self, root_frame_id: str, *, branch_id: str | None = None
    ) -> dict[str, Any]:
        frames, truncated = self._collect(root_frame_id, branch_id)
        return {
            "root_frame_id": root_frame_id,
            "truncated": truncated,
            "frames": [
                {
                    "frame_id": frame["frame_id"],
                    "parent_id": frame["parent_id"],
                    "root_frame_id": frame["root_frame_id"],
                    "name": frame["name"],
                    "kind": frame["kind"],
                    "depth": frame["depth"],
                    "status": frame["status"],
                    "order": frame["order"],
                    "counts": frame["counts"],
                    "cells": [
                        {
                            "id": cell["id"],
                            "seq": cell["order"],
                            "language": cell["language"],
                            "status": cell["status"],
                            "source_sha256": cell["source_sha256"],
                            "generation_id": cell["generation_id"],
                            "environment": cell["environment"],
                            "artifacts": cell["artifacts"],
                            "interrupted": cell["interrupted"],
                        }
                        for cell in frame["cells"]
                    ],
                }
                for frame in frames
            ],
        }

    # -- sources.zip -----------------------------------------------------
    def export(
        self, root_frame_id: str, *, branch_id: str | None = None
    ) -> dict[str, Any]:
        """Return immutable ZIP bytes plus the HTTP descriptor Gateway needs."""

        frames, truncated = self._collect(
            root_frame_id,
            branch_id,
            max_source_bytes=_MAX_EXPORT_SOURCE_BYTES,
        )
        documents: dict[str, bytes] = {
            "README.md": _README_EN.encode("utf-8"),
            "README_zh.md": _README_ZH.encode("utf-8"),
        }
        manifest_frames: list[dict[str, Any]] = []
        manifest_cells: list[dict[str, Any]] = []
        newest = 0
        for frame in frames:
            directory = frame["path"]
            manifest_frames.append(
                {
                    "frame_id": frame["frame_id"],
                    "parent_id": frame["parent_id"],
                    "root_frame_id": frame["root_frame_id"],
                    "name": frame["name"],
                    "kind": frame["kind"],
                    "depth": frame["depth"],
                    "status": frame["status"],
                    "order": frame["order"],
                    "path": directory,
                }
            )
            newest = max(newest, frame["created_at"] or 0)
            sessions: dict[str, list[str]] = {}
            for cell in frame["cells"]:
                newest = max(newest, cell["created_at"] or 0)
                extension = "R" if cell["language"] == "r" else "py"
                file_name = f"cell_{cell['order']:04d}_{cell['status']}.{extension}"
                path = f"{directory}/{file_name}"
                documents[path] = cell["source_bytes"]
                manifest_cells.append(
                    {
                        "id": cell["id"],
                        "frame_id": frame["frame_id"],
                        "order": cell["order"],
                        "language": cell["language"],
                        "status": cell["status"],
                        "source_sha256": cell["source_sha256"],
                        "generation_id": cell["generation_id"],
                        "environment": cell["environment"],
                        "artifacts": cell["artifacts"],
                        "interrupted": cell["interrupted"],
                        "path": path,
                    }
                )
                separator = (
                    f"# %% cell {cell['order']} — {cell['language']} — "
                    f"{cell['status']}\n"
                )
                sessions.setdefault(extension, []).append(
                    separator + cell["source_bytes"].decode("utf-8")
                )
            for extension, blocks in sessions.items():
                label = frame["name"] or frame["frame_id"]
                header = (
                    f"# Executed code — frame {frame['frame_id']} ({label})\n"
                    "# Cells ran in order in a persistent kernel; single cells\n"
                    "# are not guaranteed to run standalone.\n\n"
                )
                documents[f"{directory}/session.{extension}"] = (
                    header + "\n".join(blocks)
                ).encode("utf-8")
        manifest = {
            "version": 1,
            "root_frame_id": root_frame_id,
            # Derived from the newest stored created_at (never the wall
            # clock) so identical durable history exports byte-identically.
            "generated_at": self._stored_timestamp(newest),
            "truncated": truncated,
            "frames": manifest_frames,
            "cells": manifest_cells,
        }
        documents["manifest.json"] = (
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
        ).encode("utf-8")

        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(documents.items()):
                info = zipfile.ZipInfo(name)
                # A fixed timestamp makes equal execution histories byte-stable.
                info.date_time = (1980, 1, 1, 0, 0, 0)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                archive.writestr(info, data)
        data = output.getvalue()
        return {
            "filename": f"{self._safe_stem(root_frame_id)}.sources.zip",
            "content_type": "application/zip",
            "data": data,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "immutable": True,
        }

    # -- collection ------------------------------------------------------
    def _collect(
        self,
        root_frame_id: str,
        branch_id: str | None,
        *,
        max_source_bytes: int | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        root = self.store.get_frame(root_frame_id)
        if root is None:
            raise KeyError(f"unknown frame {root_frame_id!r}")
        generation_cache: dict[tuple[str, str], tuple[bool, dict[str, Any] | None]] = {}
        source_budget = {
            "used": 0,
            "maximum": max_source_bytes,
        }
        frames: list[dict[str, Any]] = []
        truncated = False

        def visit(
            frame: Mapping[str, Any],
            *,
            parent_id: str | None,
            depth: int,
            order: int,
            directory: str,
        ) -> None:
            nonlocal truncated
            if len(frames) >= _MAX_FRAMES or depth > _MAX_DEPTH:
                truncated = True
                return
            frame_id = str(frame.get("frame_id"))
            cells, cells_truncated = self._frame_cells(
                frame_id,
                root_frame_id=root_frame_id,
                branch_id=branch_id,
                is_root=parent_id is None,
                generation_cache=generation_cache,
                source_budget=source_budget,
            )
            truncated = truncated or cells_truncated
            counts = {
                "cells": len(cells),
                "ok": sum(1 for cell in cells if cell["status"] == "ok"),
                "error": sum(1 for cell in cells if cell["status"] == "error"),
                "interrupted": sum(
                    1 for cell in cells if cell["status"] == "interrupted"
                ),
            }
            frames.append(
                {
                    "frame_id": frame_id,
                    "parent_id": parent_id,
                    "root_frame_id": str(frame.get("root_frame_id") or frame_id),
                    "name": frame.get("name"),
                    "kind": str(frame.get("kind") or "turn"),
                    "depth": depth,
                    "status": frame.get("status"),
                    "order": order,
                    "created_at": self._int(frame.get("created_at")),
                    "path": directory,
                    "counts": counts,
                    "cells": cells,
                }
            )
            for child_order, child in enumerate(
                self._delegate_children(frame_id), start=1
            ):
                child_id = str(child.get("frame_id"))
                child_dir = (
                    f"{directory}/children/"
                    f"{child_order}_{self._safe_component(child.get('name'))}_"
                    f"{self._safe_stem(child_id)[:8]}"
                )
                # Child rows come back name/kind/status/depth only; re-read
                # the full row so created_at and root scope are real.
                full = self.store.get_frame(child_id) or dict(child)
                visit(
                    full,
                    parent_id=frame_id,
                    depth=depth + 1,
                    order=child_order,
                    directory=child_dir,
                )

        visit(root, parent_id=None, depth=0, order=0, directory="root")
        # Join only the already-visible tree, including each delegate's own
        # execution identity. A display-only legacy fallback ID is not evidence.
        producer_frames = {
            cell["_producer_id"]: frame["frame_id"]
            for frame in frames
            for cell in frame["cells"]
            if cell["_producer_id"]
        }
        # R2-8: a delegated frame's Cells also link the files they wrote that
        # an ancestor's sweep registered under their frame.
        delegated_writers = {
            frame["frame_id"]: last_writers(
                {
                    "producing_cell_id": cell["_producer_id"],
                    "files_written": cell["_files_written"],
                }
                for cell in frame["cells"]
            )
            for frame in frames
            if frame["parent_id"]
        }
        artifact_links = self._artifact_links(
            root_frame_id, producer_frames, delegated_writers
        )
        for frame in frames:
            for cell in frame["cells"]:
                cell["artifacts"] = artifact_links.get(cell["_producer_id"], [])
        # The archive nests children under root/'s sibling namespace, not
        # inside it: strip the leading "root/" from child paths.
        for frame in frames:
            if frame["path"].startswith("root/children/"):
                frame["path"] = frame["path"][len("root/") :]
        return frames, truncated

    def _delegate_children(self, frame_id: str) -> list[dict[str, Any]]:
        # `_collect` has already resolved this frame.  A backend failure while
        # enumerating its children is not evidence that it has no children;
        # propagating the error keeps the projection from looking complete
        # when part of the execution tree could not be read.
        detail = self.store.frame_detail(frame_id, page=0, page_size=1)
        children = (detail or {}).get("children") or []
        return [
            child
            for child in children
            if isinstance(child, Mapping) and child.get("kind") == "delegate"
        ]

    def _frame_cells(
        self,
        frame_id: str,
        *,
        root_frame_id: str,
        branch_id: str | None,
        is_root: bool,
        generation_cache: dict[tuple[str, str], tuple[bool, dict[str, Any] | None]],
        source_budget: dict[str, int | None],
    ) -> tuple[list[dict[str, Any]], bool]:
        if is_root:
            rows = self._branch_cells(frame_id, branch_id or frame_id)
        else:
            rows = self.store.list_cells(frame_id)
        truncated = len(rows) > _MAX_CELLS_PER_FRAME
        cells: list[dict[str, Any]] = []
        for order, row in enumerate(rows[:_MAX_CELLS_PER_FRAME], start=1):
            code = str(row.get("code") or row.get("source") or "")
            source_bytes = (
                code.encode("utf-8")
                if code.endswith("\n")
                else (code + "\n").encode("utf-8")
            )
            maximum = source_budget["maximum"]
            if maximum is not None:
                size = len(source_bytes)
                used = int(source_budget["used"] or 0)
                if size > _MAX_EXPORT_CELL_BYTES or used + size > maximum:
                    raise ExecutionSourcesExportTooLarge(
                        "executed source archive exceeds the export byte limit"
                    )
                source_budget["used"] = used + size
            language = str(row.get("language") or "python").lower()
            cell_id = str(row.get("producing_cell_id") or f"cell-{order}")
            generation_id = row.get("generation_id")
            generation_owned, environment = self._environment(
                generation_id,
                frame_id=frame_id,
                cache=generation_cache,
            )
            cells.append(
                {
                    "id": cell_id,
                    "_producer_id": row.get("producing_cell_id"),
                    "_files_written": row.get("files_written"),
                    "order": order,
                    "language": "r" if language == "r" else "python",
                    "status": self._status(row),
                    "source_bytes": source_bytes,
                    "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
                    "generation_id": (
                        str(generation_id)
                        if generation_id and generation_owned
                        else None
                    ),
                    "environment": environment,
                    "artifacts": [],
                    "interrupted": bool(row.get("interrupted")),
                    "created_at": self._int(row.get("created_at")),
                }
            )
        return cells, truncated

    def _branch_cells(self, root_frame_id: str, branch_id: str) -> list[dict]:
        """The root frame follows its active branch, like every other export."""

        def local(selected: str) -> list[dict]:
            try:
                return self.store.list_cells(root_frame_id, branch_id=selected)
            except TypeError as error:
                if selected != root_frame_id or "branch_id" not in str(error):
                    raise
                return self.store.list_cells(root_frame_id)

        return project_branch_records(
            self.store,
            root_frame_id,
            branch_id,
            list_local=local,
            record_position=lambda cell: int(
                cell.get("state_revision") or cell.get("cell_index") or 0
            ),
            cursor_key="cell_cursor",
        )

    def _artifact_links(
        self,
        root_frame_id: str,
        producer_frames: Mapping[str, str],
        delegated_writers: Mapping[str, Mapping[str, str]] | None = None,
    ) -> dict[str, list[str]]:
        """producing_cell_id -> artifact version ids, versions + observations.

        ``artifact_versions.producing_cell_id`` is stamped by the capture
        paths; ``artifact_capture_observations`` records a Cell that
        re-observed an existing version's bytes without minting a new one.
        Both are producer attributions the store made itself — never claims.
        """
        return {
            cell_id: sorted({row["version_id"] for row in rows})
            for cell_id, rows in output_artifact_bindings(
                self.store,
                root_frame_id,
                producer_frames=producer_frames,
                delegated_writers=delegated_writers,
            ).items()
        }

    def _environment(
        self,
        generation_id: Any,
        *,
        frame_id: str,
        cache: dict[tuple[str, str], tuple[bool, dict[str, Any] | None]],
    ) -> tuple[bool, dict[str, Any] | None]:
        """Return ownership plus environment identity for this exact frame."""
        if not generation_id:
            return False, None
        key = (str(generation_id), frame_id)
        if key not in cache:
            resolved: dict[str, Any] | None = None
            try:
                row = self.store.get_kernel_generation(key[0])
            except Exception:  # noqa: BLE001 - provenance stays optional
                row = None
            owned = bool(
                isinstance(row, Mapping)
                and str(row.get("root_frame_id") or "") == frame_id
            )
            if owned and isinstance(row, Mapping):
                environment = row.get("environment")
                if isinstance(environment, Mapping):
                    resolved = {
                        "name": environment.get("environment_name"),
                        "interpreter": environment.get("interpreter"),
                    }
            cache[key] = (owned, resolved)
        return cache[key]

    @staticmethod
    def _status(row: Mapping[str, Any]) -> str:
        status = str(row.get("status") or "").lower()
        if status in {"ok", "error", "interrupted"}:
            return status
        if row.get("interrupted"):
            return "interrupted"
        return "error" if row.get("error") else "ok"

    @staticmethod
    def _int(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _stored_timestamp(newest_ms: int) -> str | None:
        if newest_ms <= 0:
            return None
        base = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(newest_ms / 1000))
        return f"{base}.{newest_ms % 1000:03d}Z"

    @staticmethod
    def _safe_component(value: Any) -> str:
        text = str(value or "").strip()
        safe = "".join(
            character if (character.isalnum() or character in "-_") else "-"
            for character in text
        ).strip("-")
        while "--" in safe:
            safe = safe.replace("--", "-")
        return (safe or "child")[:40]

    @staticmethod
    def _safe_stem(value: str) -> str:
        stem = "".join(
            character
            for character in str(value or "")
            if character.isalnum() or character in "-_"
        )
        if not stem:
            raise ValueError("frame id must contain a safe filename character")
        return stem[:120]


__all__ = ["ExecutionSourcesExportTooLarge", "ExecutionSourcesService"]
