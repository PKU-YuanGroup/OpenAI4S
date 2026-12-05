"""R1-REV-2: the Reviewer's ``read_file`` stays inside the session's files.

H-7 gave the automatic Reviewer a ``read_file`` tool. A workspace path is
resolved and must stay inside the workspace, but an Artifact was opened at
its recorded path with only ``O_NOFOLLOW``, which guards the last path
component and nothing above it. A Cell can replace a directory that holds a
saved Artifact with a symlink to anywhere the daemon can read (the kernel
sandbox does not stop it: it only writes a link inside the workspace), and
the Reviewer -- running in the daemon, outside that sandbox -- then read the
outside file and handed its text to the review model, whose findings go back
to the agent in a follow-up turn.
"""

from __future__ import annotations

import json
import os

import pytest

from openai4s.server.review_reader import ReviewReader

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def _world(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "data").mkdir(parents=True)
    saved = workspace / "data" / "notes.txt"
    saved.write_text("cell output\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_text("SECRET-TOKEN-1234\n", encoding="utf-8")
    artifact = {
        "artifact_id": "a1",
        "filename": "data/notes.txt",
        "content_type": "text/plain",
        "path": str(saved),
    }
    return workspace, outside, artifact


def test_an_artifact_under_a_symlinked_directory_is_not_read(tmp_path):
    workspace, outside, artifact = _world(tmp_path)
    reader = ReviewReader(cells=[], artifacts=[artifact], workspace=workspace)
    # Before the swap the Artifact reads as recorded.
    ok = json.loads(reader.call("read_file", {"artifact_id": "a1"}))
    assert ok["text"] == "cell output\n"

    # A Cell swaps the Artifact's directory for a link to the outside.
    (workspace / "data" / "notes.txt").unlink()
    (workspace / "data").rmdir()
    os.symlink(outside, workspace / "data")

    by_id = json.loads(reader.call("read_file", {"artifact_id": "a1"}))
    assert "SECRET" not in json.dumps(by_id)
    assert "error" in by_id
    # The same file by its workspace path was already refused.
    by_path = json.loads(reader.call("read_file", {"path": "data/notes.txt"}))
    assert "SECRET" not in json.dumps(by_path)


def test_an_artifact_snapshot_outside_the_workspace_still_reads(tmp_path):
    """A deleted working file is read from its snapshot in daemon storage."""

    workspace, _outside, artifact = _world(tmp_path)
    snapshots = tmp_path / "artifact-versions"
    snapshots.mkdir()
    (snapshots / "v1.txt").write_text("frozen version\n", encoding="utf-8")
    reader = ReviewReader(
        cells=[],
        artifacts=[{**artifact, "path": None}],
        resolve_artifact_path=lambda _id: str(snapshots / "v1.txt"),
        workspace=workspace,
    )
    read = json.loads(reader.call("read_file", {"artifact_id": "a1"}))
    assert read["text"] == "frozen version\n"


def test_a_workspace_given_through_a_symlink_still_reads_its_artifacts(tmp_path):
    """The workspace's own spelling (macOS /tmp -> /private/tmp) is not a swap."""

    workspace, _outside, artifact = _world(tmp_path)
    alias = tmp_path / "alias"
    os.symlink(workspace, alias)
    reader = ReviewReader(
        cells=[],
        artifacts=[{**artifact, "path": str(alias / "data" / "notes.txt")}],
        workspace=alias,
    )
    read = json.loads(reader.call("read_file", {"artifact_id": "a1"}))
    assert read["text"] == "cell output\n"
