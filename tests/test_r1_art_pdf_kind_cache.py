"""R1-ART-7: the session file list reads each PDF once, not on every listing.

H-28 files a PDF under Figures or Documents by reading its content, and keeps
the verdict by the version's checksum so a listing need not read the same
bytes again. Only the project browser passed the checksum. The session file
list (`GET /frames/{id}/artifacts`, read whenever the Files panel loads) did
not, so it re-read every PDF of the session on every listing: 30 three-
megabyte PDFs cost 30 reads and about half a second each time.
"""

from __future__ import annotations

import hashlib

from openai4s.server import artifact_index
from openai4s.storage import artifacts as storage

_FIGURE = (
    b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n"
    b"2 0 obj\n<< /Length 17 >>\nstream\n0 0 m 100 100 l S\nendstream\nendobj\n"
    b"%%EOF\n"
)
_DOCUMENT = (
    b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n"
    b"2 0 obj\n<< /Length 52 >>\nstream\n"
    b"BT /F1 12 Tf 72 712 Td (Results of the screen) Tj ET\nendstream\nendobj\n"
    b"%%EOF\n"
)


def _session(tmp_path):
    rows, versions = [], {}
    for index, data in enumerate((_FIGURE, _DOCUMENT)):
        target = tmp_path / f"out_{index}.pdf"
        target.write_bytes(data)
        checksum = hashlib.sha256(data).hexdigest()
        rows.append(
            {
                "artifact_id": f"a-{index}",
                "filename": target.name,
                "version_id": f"v-{index}",
                "size_bytes": len(data),
                "checksum": checksum,
            }
        )
        versions[f"a-{index}"] = [
            {
                "version_id": f"v-{index}",
                "snapshot_path": str(target),
                "path": str(target),
                "checksum": checksum,
            }
        ]
    return rows, versions


def test_a_second_listing_does_not_read_the_pdfs_again(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "_PDF_FIGURE_BY_CHECKSUM", {})
    reads: list[str] = []
    original = storage.pdf_is_figure

    def counted(path):
        reads.append(str(path))
        return original(path)

    monkeypatch.setattr(storage, "pdf_is_figure", counted)
    rows, versions = _session(tmp_path)

    first = artifact_index.session_file_rows(rows, versions, tmp_path)
    assert [row["kind"] for row in first] == ["image", "report"]
    assert len(reads) == 2

    reads.clear()
    second = artifact_index.session_file_rows(rows, versions, tmp_path)
    assert [row["kind"] for row in second] == ["image", "report"]
    assert reads == []
