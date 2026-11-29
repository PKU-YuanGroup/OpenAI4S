"""Frozen Evidence Snapshot completeness and reference resolution."""

from __future__ import annotations

from openai4s.server.evidence_snapshot import (
    freeze_evidence_snapshot,
    resolve_evidence_ref,
    snapshot_digest,
)


def _parts(**overrides):
    parts = {
        "identity": {
            "root_frame_id": "root-1",
            "branch_id": "root-1",
            "turn_id": "turn-1",
            "execution_id": "exec-1",
        },
        "user_request": "summarize resid.csv",
        "plan": {"title": "analyze residuals"},
        "candidate_answer": "n=2 and mean=2.0",
        "structured_completion": {"output": "done"},
        "artifacts": [
            {
                "artifact_id": "art-1",
                "filename": "resid.csv",
                "content_type": "text/csv",
                "version_id": "ver-1",
                "checksum": "a" * 64,
                "exists": True,
            }
        ],
        "adapters": [
            {
                "adapter": "table",
                "version_id": "ver-1",
                "artifact_id": "art-1",
                "complete": True,
                "summary": {"row_count": 2, "columns": {"value": {"mean": 2.0}}},
            }
        ],
        "cells": [{"cell_id": "cell-1", "status": "ok"}],
        "tool_ledger": [{"kind": "tool", "title": "read"}],
        "lineage": [{"input_version_id": "ver-0", "output_version_id": "ver-1"}],
        "environment": {"language": "python"},
        "truncation": {},
    }
    parts.update(overrides)
    return parts


def test_complete_snapshot_has_resolvable_refs():
    snapshot = freeze_evidence_snapshot(_parts())
    assert snapshot["complete"] is True
    assert snapshot["hidden_reasoning_excluded"] is True
    assert snapshot["frozen"] is True
    assert resolve_evidence_ref(snapshot, "art:ver-1")["kind"] == "artifact_version"
    assert resolve_evidence_ref(snapshot, "adapter:ver-1:table") is not None
    assert resolve_evidence_ref(snapshot, "cell:cell-1") is not None
    assert resolve_evidence_ref(snapshot, "plan:current") is not None
    assert resolve_evidence_ref(snapshot, "forged") is None
    again = freeze_evidence_snapshot(_parts())
    assert again["snapshot_sha256"] == snapshot["snapshot_sha256"]
    assert (
        snapshot_digest({k: v for k, v in snapshot.items() if k != "snapshot_sha256"})
        == snapshot["snapshot_sha256"]
    )


def test_omitted_artifact_makes_snapshot_incomplete():
    snapshot = freeze_evidence_snapshot(
        _parts(omitted_artifact_count=1, changed_artifact_count=2)
    )
    assert snapshot["complete"] is False
    assert any(item["kind"] == "artifact_omitted" for item in snapshot["omissions"])


def test_table_without_adapter_is_incomplete():
    snapshot = freeze_evidence_snapshot(_parts(adapters=[]))
    assert snapshot["complete"] is False
    assert any(item["kind"] == "adapter_incomplete" for item in snapshot["omissions"])


def test_a_clipped_answer_is_an_omission_not_a_silent_cut():
    """`complete` is `not omissions`, so a silent clip publishes Verified.

    `candidate_answer` is cut to 24,000 chars, and both reviewer paths -- the
    deterministic `inspect_snapshot` and the LLM packet -- read only the
    clipped string. A false claim past the cut was invisible to each of them
    while the snapshot still reported complete.
    """

    from openai4s.server.evidence_snapshot import freeze_evidence_snapshot

    short = freeze_evidence_snapshot({"candidate_answer": "x" * 100})
    assert short["complete"] is True

    clipped = freeze_evidence_snapshot({"candidate_answer": "x" * 30_000})
    assert clipped["complete"] is False
    assert {"kind": "truncated", "fields": ["candidate_answer"]} in clipped["omissions"]

    long_request = freeze_evidence_snapshot(
        {"candidate_answer": "x", "user_request": "q" * 20_000}
    )
    assert long_request["complete"] is False


def test_an_unlinked_read_is_not_cited_as_the_files_current_head(tmp_path):
    """P0-3 D8: reviewer evidence cites only edge-backed read versions.

    ``upload.csv``'s head was already V2 when the turn began, but a revert
    had put V1's bytes back: cell-3's verified read is bound to V1, cell-2's
    read could not be bound (observed, unlinked). Mapping cell-2's read by
    name to the file's current head cited V2, which no Cell read.
    """

    import hashlib

    from openai4s.config import Config
    from openai4s.server.evidence_snapshot import collect_turn_evidence
    from openai4s.store import get_store

    store = get_store(Config(data_dir=tmp_path / "data").db_path)
    try:
        root = store.new_frame(kind="turn", project_id="default", status="ready")

        def version(name, payload, cell, inputs=None):
            live = tmp_path / name
            live.write_bytes(payload)
            return store.record_cell_artifact(
                path=str(live),
                filename=name,
                content_type="text/csv",
                size_bytes=len(payload),
                checksum=hashlib.sha256(payload).hexdigest(),
                producing_cell_id=cell,
                frame_id=root,
                input_version_ids=inputs,
            )["version_id"]

        upload_v1 = version("upload.csv", b"v\n1\n", "cell-0")
        upload_v2 = version("upload.csv", b"v\n1\n2\n", "cell-1")
        upload = store.version_meta(upload_v2)["artifact_id"]
        unlinked = version("x.csv", b"x\n", "cell-2")
        linked = version("y.csv", b"y\n", "cell-3", inputs=[upload_v1])
        for index, (cell, written) in enumerate(
            (("cell-2", "x.csv"), ("cell-3", "y.csv")), 1
        ):
            store.log_cell(
                frame_id=root,
                root_frame_id=root,
                code=f"read_and_write_{index}()",
                result={"id": cell, "stdout": "", "stderr": "", "error": None},
                cell_index=index,
                files_read=["upload.csv"],
                files_written=[written],
            )

        evidence = collect_turn_evidence(
            store,
            root_frame_id=root,
            branch_id=root,
            turn_id="turn-1",
            execution_id="exec-1",
            user_request="derive x and y",
            candidate_answer="x.csv and y.csv",
            # upload.csv's head did not move during this turn.
            artifact_versions_before={upload: upload_v2},
            produced_artifacts=[{"version_id": unlinked}, {"version_id": linked}],
        )
    finally:
        store.close()

    cells = {cell["cell_id"]: cell for cell in evidence["cells"]}
    assert cells["cell-2"]["files_read"] == ["upload.csv"]
    assert cells["cell-2"]["read_versions"] == []
    assert cells["cell-3"]["read_versions"] == [upload_v1]
    cited = {ref.get("version_id") for ref in evidence["evidence_refs"]}
    assert upload_v2 not in cited
