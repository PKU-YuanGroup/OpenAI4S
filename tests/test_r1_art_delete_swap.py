"""R1-ART-17: deleting an Artifact never removes a file through a swapped folder.

`ArtifactManager.delete` reclaims the files no surviving version references,
the workspace copy among them. It checked that each path was not a link and
resolved inside a trusted root, then removed it by name (`Path.unlink`). The
workspace belongs to the kernel, so a Cell process still running could swap
a folder above the file for a link between that check and the unlink, and
the daemon (outside the kernel sandbox) removed the file of that name
wherever the link pointed. The file is now removed inside its folder opened
without following a link and held.

How the test forces the interleaving: ``os.unlink`` is wrapped so the swap
runs inside the call that removes ``result.csv``, just before the real call;
the link and containment checks ran earlier and saw an ordinary folder. The
test asserts the swap ran.
"""

from __future__ import annotations

import os

import pytest

from tests.test_g101_figure_vector_twin import _Harness

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def _register(harness: _Harness) -> dict:
    target = harness.workspace / "data" / "result.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("mine", encoding="utf-8")
    return harness.manager.register_file(
        harness.session, target, "cell-1", lambda event: None
    )


def test_a_deleted_artifact_is_not_removed_through_a_swapped_folder(
    tmp_path, monkeypatch
):
    harness = _Harness(tmp_path)
    record = _register(harness)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "result.csv").write_text("keep me", encoding="utf-8")

    fired: list[bool] = []
    real_unlink = os.unlink

    def hooked(target, *args, **kwargs):
        if not fired and os.path.basename(os.fspath(target)) == "result.csv":
            fired.append(True)
            os.rename(harness.workspace / "data", harness.workspace / "data.moved")
            os.symlink(outside, harness.workspace / "data")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", hooked)
    harness.manager.delete(record["artifact_id"])

    assert fired, "the swap did not run; the test proves nothing"
    assert (outside / "result.csv").read_text(encoding="utf-8") == "keep me"


def test_a_deleted_artifact_still_removes_its_workspace_file(tmp_path):
    harness = _Harness(tmp_path)
    record = _register(harness)

    assert harness.manager.delete(record["artifact_id"]) == {"ok": True}

    assert not (harness.workspace / "data" / "result.csv").exists()
    assert harness.store.get_artifact(record["artifact_id"]) is None
