"""Read-only execution and lineage projections for the Web UI."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Callable, Protocol

from openai4s.agent.actions import is_completion_only_cell
from openai4s.execution.dependencies import (
    REPLAY_POLICIES,
    VISIBILITIES,
    analyze_code,
    compute_stale_cells,
    default_replay_policy,
    default_visibility,
    normalize_string_list,
)
from openai4s.server.cell_run import activity_title
from openai4s.server.download_provenance import download_view
from openai4s.server.execution_sources import (
    last_writers,
    output_artifact_bindings,
)
from openai4s.storage.branch_projection import project_branch_records


class ExecutionViewStore(Protocol):
    def list_cells(
        self, root_frame_id: str, *, branch_id: str | None = None
    ) -> list[dict]: ...

    def get_session_branch(self, branch_id: str) -> dict | None: ...

    def get_session_checkpoint(self, checkpoint_id: str) -> dict | None: ...

    def session_checkpoint_source_map(
        self, root_frame_id: str, *, source_kind: str
    ) -> dict[str, str]: ...

    def get_artifact(self, artifact_id: str) -> dict | None: ...

    def get_frame(self, frame_id: str) -> dict | None: ...

    def version_meta(self, version_id: str) -> dict | None: ...

    def lineage_inputs(
        self, version_id: str, *, producing_cell_id: str | None = None
    ) -> list[dict]: ...

    def list_artifact_capture_observations(
        self,
        *,
        artifact_id: str | None = None,
        version_id: str | None = None,
    ) -> list[dict]: ...

    def cell_detail(self, producing_cell_id: str) -> dict | None: ...


class ExecutionViewService:
    """Project persisted execution records into Notebook/Provenance DTOs."""

    def __init__(
        self,
        *,
        store: ExecutionViewStore,
        format_timestamp: Callable[[int | float | None], str | None],
    ) -> None:
        self.store = store
        self.format_timestamp = format_timestamp

    def execution_log(
        self, root_frame_id: str, *, branch_id: str | None = None
    ) -> dict:
        branch_id = branch_id or root_frame_id
        kernels: list[str] = []
        entries: list[dict] = []
        source_map = getattr(self.store, "session_checkpoint_source_map", None)
        fork_checkpoints = (
            source_map(root_frame_id, source_kind="cell")
            if callable(source_map)
            else {}
        )
        cells = [
            _with_dependency_defaults(cell)
            for cell in self._branch_cells(root_frame_id, branch_id)
        ]
        # The Notebook shows the file a cell left behind. `host.save_artifact`
        # followed by a later write of the same name mints two versions under
        # one producer; only the newest is that file, so collapse per filename
        # here while the sources export keeps every version for its manifest.
        output_bindings = output_artifact_bindings(
            self.store,
            root_frame_id,
            producer_frame_id=root_frame_id,
            cell_ids={
                str(cell["producing_cell_id"])
                for cell in cells
                if cell.get("producing_cell_id")
            },
            newest_only=True,
            # R2-8: read only when this frame is a delegated child's -- the
            # files its own Cells wrote, registered by an ancestor's sweep.
            delegated_writers={root_frame_id: last_writers(cells)},
        )
        stale_projection = compute_stale_cells(cells)
        for ordinal, (cell, stale) in enumerate(zip(cells, stale_projection), 1):
            language = cell.get("language") or "python"
            if is_completion_only_cell(cell.get("code") or "", language):
                continue
            if cell["visibility"] != "scientific" and not cell["pin"]:
                continue
            kernel_id = cell.get("kernel_id") or "python"
            if kernel_id not in kernels:
                kernels.append(kernel_id)
            cell_index = cell.get("cell_index")
            producing_cell_id = cell.get("producing_cell_id")
            identity = producing_cell_id or f"legacy-cell-{cell_index or ordinal}"
            revision_of = None
            attempt_group_id = identity
            attempt = 1
            if entries and _continues_failed_attempt(
                entries[-1], cell, kernel_id, language
            ):
                previous = entries[-1]
                revision_of = previous["producing_cell_id"]
                attempt_group_id = previous["attempt_group_id"]
                attempt = previous["attempt"] + 1
            entries.append(
                {
                    "producing_cell_id": identity,
                    "fork_checkpoint_id": fork_checkpoints.get(str(identity)),
                    "cell_index": cell_index,
                    "state_revision": (
                        cell.get("state_revision")
                        if cell.get("state_revision") is not None
                        else cell_index
                    ),
                    # Store derives this from the immutable execution-attempt
                    # association; the view never guesses from kernel labels.
                    "generation_id": cell.get("generation_id"),
                    "kernel_id": kernel_id,
                    "language": language,
                    "origin": cell.get("origin"),
                    "source": cell.get("code") or "",
                    "code_hash": cell["code_hash"],
                    "visibility": cell["visibility"],
                    "pin": cell["pin"],
                    "replay_policy": cell["replay_policy"],
                    "variable_reads": cell["variable_reads"],
                    "variable_writes": cell["variable_writes"],
                    "variable_deletes": cell["variable_deletes"],
                    "mutation_uncertain": cell["mutation_uncertain"],
                    "stale": stale["stale"],
                    "stale_reasons": stale["stale_reasons"],
                    "stdout": cell.get("stdout") or "",
                    "stderr": cell.get("stderr") or "",
                    "error": cell.get("error") or "",
                    "status": cell.get("status") or "ok",
                    "output_artifacts": output_bindings.get(str(producing_cell_id), []),
                    "figures": cell.get("figures") or [],
                    "files_written": cell.get("files_written") or [],
                    "files_read": cell.get("files_read") or [],
                    # NB-1: the workspace script a run-this-file Cell ran, as
                    # it was then (null for every other Cell).
                    "inlined_script": cell.get("inlined_script"),
                    "cpu_seconds": cell.get("cpu_s"),
                    "peak_rss_kb": cell.get("peak_rss_kb"),
                    # H-64: how many of the Cell's requests the egress proxy
                    # refused, under the name `notebook_cell_finished` uses, so
                    # a reopened card draws the live card's line (null: none).
                    "egress_blocked": cell.get("egress_blocked"),
                    # The conversation's card for this Cell (M-69): its title as
                    # the live card had it, and when it ran, so a reopened turn
                    # puts the card where the live turn showed it. A record with
                    # no attempt rows has only the time it was recorded.
                    "title": activity_title(
                        cell.get("code") or "",
                        cell_index if cell_index is not None else ordinal,
                    ),
                    "started_at": cell.get("started_at") or cell.get("created_at"),
                    "finished_at": cell.get("finished_at") or cell.get("created_at"),
                    # Retry metadata is a read-only projection. Every physical
                    # attempt remains a separate immutable execution-log row;
                    # the Notebook may collapse a group and let users expand it.
                    "attempt_group_id": attempt_group_id,
                    "attempt": attempt,
                    "revision_of": revision_of,
                    "is_latest_attempt": True,
                    "attempt_count": 1,
                }
            )
        groups: dict[str, list[dict]] = {}
        for entry in entries:
            groups.setdefault(entry["attempt_group_id"], []).append(entry)
        for attempts in groups.values():
            count = len(attempts)
            for position, entry in enumerate(attempts, 1):
                entry["attempt_count"] = count
                entry["is_latest_attempt"] = position == count
        return {"kernels": kernels, "entries": entries}

    def _branch_cells(self, root_frame_id: str, branch_id: str) -> list[dict]:
        def local(selected: str) -> list[dict]:
            try:
                return self.store.list_cells(root_frame_id, branch_id=selected)
            except TypeError as error:
                # Lightweight compatibility stores predate branch filtering.
                # They can still truthfully represent the canonical root.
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

    def artifact_lineage(
        self, artifact_id: str, *, version_id: str | None = None
    ) -> dict:
        artifact = self.store.get_artifact(artifact_id)
        if not artifact:
            if version_id is not None:
                raise KeyError("artifact version not found")
            return {
                "artifact_id": artifact_id,
                "filename": None,
                "interactions": [],
                "dependency_mappings": {"inputs": []},
            }

        interactions = []
        exact_version = version_id is not None
        if exact_version:
            selected = self.store.version_meta(version_id)
            if not selected or selected.get("artifact_id") != artifact_id:
                raise KeyError("artifact version not found")
            artifact = {
                **artifact,
                "filename": selected.get("filename") or artifact.get("filename"),
            }
        else:
            selected = None
            version_id = artifact.get("latest_version_id")
        cell = None
        version = None
        edge_inputs: list[str] = []
        producer_edge_inputs: list[str] = []
        # P0-3: the exact input versions an edge binds to this Cell's output.
        read_versions: list[dict[str, Any]] = []
        capture_observations: list[dict] = []
        producer: dict | None = None
        if version_id:
            # The exact-version branch already read (and checked) this row.
            version = selected or self.store.version_meta(version_id)
            for item in self.store.lineage_inputs(version_id):
                label = (
                    item.get("filename") or item.get("path") or item.get("version_id")
                )
                if label:
                    edge_inputs.append(str(label))
            producing_cell_id = (version or {}).get("producing_cell_id")
            if producing_cell_id:
                cell = self.store.cell_detail(producing_cell_id)
                try:
                    producer_rows = self.store.lineage_inputs(
                        version_id,
                        producing_cell_id=str(producing_cell_id),
                    )
                except TypeError:
                    # Lightweight compatibility stores predate producer-scoped
                    # reads.  They have no capture observations either, so the
                    # old version-level answer remains the only truthful one.
                    producer_rows = self.store.lineage_inputs(version_id)
                for item in producer_rows:
                    label = (
                        item.get("filename")
                        or item.get("path")
                        or item.get("version_id")
                    )
                    if label:
                        producer_edge_inputs.append(str(label))
                    bound = str(item.get("version_id") or "")
                    if bound and all(
                        row["version_id"] != bound for row in read_versions
                    ):
                        read_versions.append(
                            {
                                "version_id": bound,
                                "filename": (
                                    str(item["filename"])
                                    if item.get("filename")
                                    else None
                                ),
                            }
                        )

            producer_frame_id = (version or {}).get("frame_id")
            if producer_frame_id:
                frame_reader = getattr(self.store, "get_frame", None)
                producer_frame = (
                    frame_reader(str(producer_frame_id))
                    if callable(frame_reader)
                    else None
                ) or {}
                producer = {
                    # An Artifact's upload flag describes its origin, not the
                    # exact latest version. Without an action identity on this
                    # version, "non_cell" is the strongest truthful claim.
                    "kind": "cell" if producing_cell_id else "non_cell",
                    "frame_id": producer_frame_id,
                    "frame_kind": producer_frame.get("kind") or "unknown",
                    "producing_cell_id": producing_cell_id,
                    "cell_recorded": cell is not None,
                }

            observation_reader = getattr(
                self.store,
                "list_artifact_capture_observations",
                None,
            )
            if callable(observation_reader):
                for observation in observation_reader(
                    artifact_id=artifact_id,
                    version_id=version_id,
                ):
                    observation_cell_id = observation.get("producing_cell_id")
                    observation_cell = (
                        self.store.cell_detail(str(observation_cell_id))
                        if observation_cell_id
                        else None
                    )
                    observation_frame_id = observation.get("frame_id")
                    frame_reader = getattr(self.store, "get_frame", None)
                    observation_frame = (
                        frame_reader(str(observation_frame_id))
                        if observation_frame_id and callable(frame_reader)
                        else None
                    ) or {}
                    observation_inputs: list[str] = []
                    for input_version_id in observation.get("input_version_ids") or []:
                        input_meta = (
                            self.store.version_meta(str(input_version_id)) or {}
                        )
                        label = input_meta.get("filename") or input_version_id
                        if label and str(label) not in observation_inputs:
                            observation_inputs.append(str(label))
                    capture_observations.append(
                        {
                            "observation_id": observation.get("observation_id"),
                            "version_id": observation.get("version_id"),
                            "capture_kind": observation.get("capture_kind"),
                            "producing_cell_id": observation_cell_id,
                            "frame_id": observation_frame_id,
                            "frame_kind": observation_frame.get("kind") or "unknown",
                            "cell_recorded": observation_cell is not None,
                            "cell_index": (
                                observation_cell.get("cell_index")
                                if observation_cell
                                else None
                            ),
                            "kernel_id": (
                                observation_cell.get("kernel_id")
                                if observation_cell
                                else None
                            ),
                            "language": (
                                observation_cell.get("language")
                                if observation_cell
                                else None
                            ),
                            "inputs": observation_inputs,
                            "at": self.format_timestamp(observation.get("created_at")),
                        }
                    )

        files_written: list[str] = []
        legacy_reads: list[str] = []
        if cell:
            files_written = cell.get("files_written") or []
            legacy_reads = cell.get("files_read") or []

        known_reads: list[str] = []
        seen_reads: set[str] = set()
        for filename in [*legacy_reads, *producer_edge_inputs]:
            if filename and filename not in seen_reads:
                seen_reads.add(filename)
                known_reads.append(filename)

        outputs = set(files_written)
        outputs.add(artifact["filename"])
        all_known_reads: list[str] = []
        for filename in [*legacy_reads, *edge_inputs]:
            if filename and filename not in all_known_reads:
                all_known_reads.append(filename)
        inputs = [filename for filename in all_known_reads if filename not in outputs]
        # A recorded delegated Cell keys its execution_log row under its own
        # delegate frame.  The interactions "cell" entry is the root
        # Notebook's projection — the UI links it to a root cell index — so
        # only a cell recorded under the artifact's own session may produce
        # one; a delegated producer keeps its truthful Cell/frame identity in
        # the producer and capture-observation DTOs instead of flattening
        # into the parent Notebook.  Rows or artifacts without session keys
        # (legacy/lightweight stores) keep the historical projection.
        cell_session = (cell or {}).get("root_frame_id") or (cell or {}).get("frame_id")
        artifact_session = artifact.get("root_frame_id")
        cell_in_session = cell is not None and (
            not cell_session
            or not artifact_session
            or str(cell_session) == str(artifact_session)
        )
        if cell_in_session:
            bound_names = {row["filename"] for row in read_versions if row["filename"]}
            unlinked_reads: list[str] = []
            for filename in legacy_reads:
                name = str(filename or "")
                if name and name not in bound_names and name not in unlinked_reads:
                    unlinked_reads.append(name)
            interactions.append(
                {
                    "kind": "cell",
                    "cell_index": cell.get("cell_index"),
                    "kernel_id": cell.get("kernel_id") or "python",
                    "language": cell.get("language") or "python",
                    "exit_status": cell.get("status") or "ok",
                    "source": cell.get("code") or "",
                    "files_written": files_written,
                    "files_read": known_reads,
                    # P0-3, additive: ``files_read`` keeps every observed read
                    # (merged with edge labels, as old clients expect). These
                    # split it: the exact versions this Cell's edges bind to
                    # this output, and the reads no evidence binds -- absence
                    # of evidence, not absence of a dependency.
                    "read_versions": read_versions,
                    "unlinked_reads": unlinked_reads,
                }
            )
        interactions.append(
            {
                "kind": "save",
                "at": self.format_timestamp(
                    (version or {}).get("created_at") or artifact.get("created_at")
                ),
            }
        )
        result = {
            "artifact_id": artifact_id,
            "filename": artifact.get("filename"),
            "interactions": interactions,
            "dependency_mappings": {"inputs": inputs},
        }
        if exact_version:
            result["version_id"] = version_id
        if capture_observations:
            result["capture_observations"] = capture_observations
        if producer:
            result["producer"] = producer
        # SCI-10: a file the download tool saved says where it came from.
        download = download_view((version or {}).get("source"))
        if download:
            result["download"] = download
        return result


__all__ = ["ExecutionViewService"]


def _with_dependency_defaults(cell: dict) -> dict:
    """Keep the view compatible with legacy/fake stores during migrations."""

    projected = dict(cell)
    source = projected.get("code") or ""
    language = projected.get("language") or "python"
    static = analyze_code(source, language)
    projected["code_hash"] = projected.get("code_hash") or static.code_hash
    for key, fallback in (
        ("variable_reads", static.reads),
        ("variable_writes", static.writes),
        ("variable_deletes", static.deletes),
    ):
        value = projected.get(key)
        projected[key] = list(
            normalize_string_list(fallback if value is None else value)
        )
    projected["mutation_uncertain"] = bool(
        projected.get("mutation_uncertain", static.uncertain)
    )
    visibility = projected.get("visibility") or default_visibility(
        projected.get("origin")
    )
    projected["visibility"] = visibility if visibility in VISIBILITIES else "scientific"
    projected["pin"] = bool(projected.get("pin"))
    replay_policy = projected.get("replay_policy") or default_replay_policy(
        projected["visibility"]
    )
    projected["replay_policy"] = (
        replay_policy
        if replay_policy in REPLAY_POLICIES
        else default_replay_policy(projected["visibility"])
    )
    return projected


def _continues_failed_attempt(
    previous: dict,
    current: dict,
    kernel_id: str,
    language: str,
) -> bool:
    """Recognize the smallest reliable retry shape without mutating history.

    A retry chain starts only after a failed agent-style Cell and stays inside
    the same language/runtime segment. The first success after that failure is
    the final revision; a later independent Cell starts a new group. The next
    Cell must also read as another attempt at the same code: the step after a
    failed import is often an unrelated one, and folding the failure into it
    hid the failed Cell behind "2 attempts" of something else.
    """

    if previous.get("status") not in {"error", "failed"}:
        return False
    if previous.get("kernel_id") != kernel_id:
        return False
    if previous.get("language") != language:
        return False
    if previous.get("origin") != "agent" or current.get("origin") != "agent":
        return False
    return _similar_code(
        str(previous.get("source") or ""), str(current.get("code") or "")
    )


_CODE_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+")


def _similar_code(left: str, right: str) -> bool:
    """Whether two sources share most of their identifiers and numbers.

    Token bags, Dice coefficient >= 0.6, written in integers so the live twin
    in ``frontend/src/features/notebook/cells.ts`` (``similarCode``) groups a
    Cell the same way before and after a reload.
    """

    first = Counter(_CODE_TOKEN.findall(left))
    second = Counter(_CODE_TOKEN.findall(right))
    total = sum(first.values()) + sum(second.values())
    if not total:
        return left.strip() == right.strip()
    return 10 * sum((first & second).values()) >= 3 * total
