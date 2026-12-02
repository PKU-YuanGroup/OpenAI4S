"""R1-REV-5: the review packet's Artifact excerpt stays inside the session's files.

R1-REV-2 stopped the Reviewer's ``read_file`` tool from following a symlink
a Cell planted in an Artifact's path. The packet has a second reader: every
changed Artifact gets an 8 KB excerpt from ``ReviewService.artifact_excerpt``,
a plain ``open`` that follows every link. Most versions are read from their
snapshot in daemon storage, but a version saved without one -- the plan
document ``plans.py`` writes into the workspace is one -- resolves to its
live workspace path. A Cell that replaced that file (or a directory above
it) with a link got the linked file's text, read by the daemon outside the
kernel sandbox, into the review model's prompt. Both readers now share one
rule for "leaves the workspace".
"""

from __future__ import annotations

import hashlib
import os

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server import review_reader
from tests.test_review import _review_context

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def _save_without_snapshot(store, st, path, filename):
    """The call ``plans.py`` makes for the plan document: no snapshot."""

    data = path.read_bytes()
    return store.save_artifact(
        path=str(path),
        filename=filename,
        content_type="application/json",
        size_bytes=len(data),
        checksum=hashlib.sha256(data).hexdigest(),
        frame_id=st.root_frame_id,
        project_id=st.project_id,
    )


def _excerpts(monkeypatch, runner, hub, fid, st):
    seen: list[dict] = []

    def review(evidence, cfg, *_args):
        seen.append(evidence)
        return {"verdict": "pass", "summary": "No issues found", "issues": []}

    monkeypatch.setattr(gateway_mod, "review_evidence", review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Plan the assay",
        assistant_text="The plan is saved.",
        artifact_versions_before={},
        cell_count_before=0,
    )
    return [str(item.get("excerpt") or "") for item in seen[0]["changed_artifacts"]]


def _outside(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text('{"token": "SECRET-1234"}', encoding="utf-8")
    return outside


@pytest.mark.stubbed_backend
def test_a_planted_link_at_the_artifact_path_is_not_read(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    plan = st.workspace / "plan_assay_ab12.json"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('{"title": "Assay plan"}', encoding="utf-8")
    _save_without_snapshot(store, st, plan, plan.name)
    assert _excerpts(monkeypatch, runner, hub, fid, st) == ['{"title": "Assay plan"}']

    # A Cell swaps the saved file for a link to a file outside the workspace.
    outside = _outside(tmp_path)
    plan.unlink()
    os.symlink(outside / "secret.json", plan)

    assert not any(
        "SECRET" in text for text in _excerpts(monkeypatch, runner, hub, fid, st)
    )


@pytest.mark.stubbed_backend
def test_a_linked_directory_above_the_artifact_is_not_read(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    data = st.workspace / "data"
    data.mkdir(parents=True)
    (data / "secret.json").write_text('{"rows": 12}', encoding="utf-8")
    _save_without_snapshot(store, st, data / "secret.json", "data/secret.json")

    outside = _outside(tmp_path)
    (data / "secret.json").unlink()
    data.rmdir()
    os.symlink(outside, data)

    assert not any(
        "SECRET" in text for text in _excerpts(monkeypatch, runner, hub, fid, st)
    )


def test_both_readers_use_the_same_rule(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "d").mkdir(parents=True)
    inside = workspace / "d" / "f.txt"
    inside.write_text("x", encoding="utf-8")
    outside = _outside(tmp_path)
    assert review_reader.leaves_workspace(inside, workspace) is False
    # A snapshot outside the workspace is daemon storage: not this rule's case.
    assert review_reader.leaves_workspace(outside / "secret.json", workspace) is False
    inside.unlink()
    (workspace / "d").rmdir()
    os.symlink(outside, workspace / "d")
    assert review_reader.leaves_workspace(workspace / "d" / "secret.json", workspace)
    reader = review_reader.ReviewReader(cells=[], workspace=workspace)
    assert reader._leaves_workspace(workspace / "d" / "secret.json") is True
