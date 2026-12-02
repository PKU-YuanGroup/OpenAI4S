"""R1-ART-5: a link loop where a session file was must not break the file list.

H-23 resolves each listed file's live path to tell whether the agent deleted
it, and caught only OSError. Before Python 3.13, `Path.resolve()` raises
RuntimeError("Symlink loop ...") instead, so a Cell that left a link loop at
a registered file's path (`os.symlink("results.csv", "results.csv")`) made
`session_file_rows` -- and with it `GET /frames/{id}/artifacts`, the
session's whole file list -- fail on Python 3.10-3.12. Reproduced at
29715e10 with the 3.10 and 3.12 interpreters; 3.13 returns the path instead.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

from openai4s.server import artifact_index


class _PathBefore313(type(Path())):  # type: ignore[misc]
    """``Path`` whose ``resolve`` raises on a loop, as 3.10-3.12 do."""

    def resolve(self, strict: bool = False):  # type: ignore[override]
        try:
            os.stat(self)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise RuntimeError(f"Symlink loop from {str(self)!r}") from error
        return super().resolve(strict)


def test_a_link_loop_at_a_listed_path_does_not_break_the_list(tmp_path, monkeypatch):
    if sys.version_info >= (3, 13):
        monkeypatch.setattr(artifact_index, "Path", _PathBefore313)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    looped = workspace / "results.csv"
    os.symlink("results.csv", looped)
    kept = workspace / "summary.md"
    kept.write_text("# done\n")
    rows = [
        {"artifact_id": "a-1", "filename": "results.csv", "version_id": "v-1"},
        {"artifact_id": "a-2", "filename": "summary.md", "version_id": "v-2"},
    ]
    versions = {
        "a-1": [{"version_id": "v-1", "path": str(looped)}],
        "a-2": [{"version_id": "v-2", "path": str(kept)}],
    }

    listed = artifact_index.session_file_rows(rows, versions, workspace)

    by_name = {row["filename"]: row for row in listed}
    assert by_name["summary.md"]["exists"] is True
    # Unknown is not "deleted": the same answer as any other unreadable path.
    assert by_name["results.csv"]["exists"] is True
    assert Path(looped).is_symlink()
