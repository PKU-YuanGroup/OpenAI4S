"""H-26: the session's file area folded the final figure away.

"This session's files · 7" showed five tiles and "+2 more", and the final
figure was among the two folded. The session listing now marks the files an
answer cited or the user asked for (``cited``) so the file area can put them
first; only working files fold there (the workbench side is
``frontend/src/features/artifacts/session-strip.h26.test.ts``).
"""

from __future__ import annotations

from openai4s.server.artifact_index import session_file_rows


def test_the_listing_marks_the_files_an_answer_cited():
    rows = [
        {"artifact_id": "a1", "version_id": "v1", "filename": "main_figure.png"},
        {"artifact_id": "a2", "version_id": "v2", "filename": "draft.png"},
    ]
    versions = {"a1": [{"version_id": "v1"}], "a2": [{"version_id": "v2"}]}
    listed = {
        r["filename"]: r for r in session_file_rows(rows, versions, None, cited=["a1"])
    }
    assert listed["main_figure.png"]["cited"] is True
    assert "cited" not in listed["draft.png"]
