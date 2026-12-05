"""H-28 (the project-scope part): the Files filter decided by name only.

In a session, the Files panel filed a one-page PDF figure under Figures and an
empty ``notes.txt`` under Other, by the content ``kind`` the session listing
gives. In project scope the same files came from ``GET .../artifact-index``,
whose ``kind=`` filter was SQL over the name alone: the figure was a report,
the ``image`` filter never found it, and the empty file was a report too. The
index now files each row the way its card does, says so on the row, and keeps
paging sound when content rejects a candidate.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from openai4s.config import Config
from openai4s.server.artifact_index import browse_index
from openai4s.store import get_store
from tests.test_h28_classification_by_content import DRAWING, TEXT, _pdf

FIGURE = _pdf([DRAWING])
DOCUMENT = _pdf([TEXT, TEXT])


def _store(tmp_path: Path):
    store = get_store(Config(data_dir=tmp_path / "data").db_path)
    frame = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return store, frame, workspace


def _save(store, frame, workspace: Path, name: str, payload: bytes, at: int) -> str:
    path = workspace / name
    path.write_bytes(payload)
    saved = store.save_artifact(
        path=str(path),
        filename=name,
        content_type="application/octet-stream",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        root_frame_id=frame,
        project_id="default",
    )
    with store._lock:
        store._conn.execute(
            "UPDATE artifacts SET created_at=? WHERE artifact_id=?",
            (at, saved["artifact_id"]),
        )
        store._conn.commit()
    return saved["artifact_id"]


def _page(store, **query) -> dict:
    q = {key: [str(value)] for key, value in query.items()}
    return browse_index(store, project_id="default", q=q, visible_to_user_id=None)


def _names(page: dict) -> list[str]:
    return [row["filename"] for row in page["artifacts"]]


def test_the_project_filter_files_a_pdf_and_an_empty_file_as_their_cards_do(
    tmp_path,
):
    store, frame, workspace = _store(tmp_path)
    try:
        _save(store, frame, workspace, "figure.pdf", FIGURE, 4_000)
        _save(store, frame, workspace, "report.pdf", DOCUMENT, 3_000)
        _save(store, frame, workspace, "notes.txt", b"", 2_000)
        _save(store, frame, workspace, "table.csv", b"a,b\n1,2\n", 1_000)

        assert _names(_page(store, kind="image")) == ["figure.pdf"]
        assert _names(_page(store, kind="report")) == ["report.pdf"]
        assert _names(_page(store, kind="other")) == ["notes.txt"]
        assert _names(_page(store, kind="table")) == ["table.csv"]

        listed = {row["filename"]: row for row in _page(store)["artifacts"]}
        assert listed["figure.pdf"]["kind"] == "image"
        assert listed["report.pdf"]["kind"] == "report"
        assert listed["notes.txt"]["kind"] == "other"
        # The name decides the rest, as in the session listing.
        assert "kind" not in listed["table.csv"]
    finally:
        store.close()


def test_a_kind_page_reads_past_rejected_pdfs_and_keeps_has_more(tmp_path):
    store, frame, workspace = _store(tmp_path)
    try:
        _save(store, frame, workspace, "fig-new.pdf", FIGURE, 9_000)
        for index in range(4):
            _save(
                store,
                frame,
                workspace,
                f"doc-{index}.pdf",
                DOCUMENT + b"%" + str(index).encode(),
                8_000 - index,
            )
        _save(store, frame, workspace, "fig-old.pdf", FIGURE + b"%old", 1_000)

        first = _page(store, kind="image", limit=1)
        assert _names(first) == ["fig-new.pdf"]
        # Four document PDFs lie between the two figures; the next one is
        # still observed, not inferred from a full page.
        assert first["has_more"] is True
        second = _page(store, kind="image", limit=1, cursor=first["next_cursor"])
        assert _names(second) == ["fig-old.pdf"]
        assert second["has_more"] is False
        assert second["next_cursor"] is None

        reports, cursor = [], None
        for _ in range(10):
            query = {"kind": "report", "limit": 3}
            if cursor:
                query["cursor"] = cursor
            page = _page(store, **query)
            reports += _names(page)
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break
        assert reports == [f"doc-{index}.pdf" for index in range(4)]
    finally:
        store.close()
