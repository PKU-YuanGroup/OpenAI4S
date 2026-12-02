"""R1-ART-14: the Reviewer's file reads decide on what they opened.

Both Reviewer readers -- the ``read_file`` tool and the review packet's
Artifact excerpt -- first asked ``leaves_workspace(path)`` whether a path
resolved inside the session workspace and then opened the path again by
name. ``O_NOFOLLOW`` covers only the last component, so a Cell process
still running could swap a folder above the file for a link to anywhere
between the check and the open, and the daemon (outside the kernel
sandbox) read the linked file into the review model's prompt.

Now the reader opens the workspace and then each component below it
without following a link, holding each folder open, so what it reads is
the file that was inside the workspace at the moment it opened it. A link
inside the workspace is followed only by name to somewhere still inside,
and then opened the same way.

How the tests force the interleaving: ``os.open`` is wrapped so the swap
happens inside the call that opens the file, just before the real open
runs; every check the code made before that call saw an ordinary folder.
The excerpt test also swaps from inside a wrapped ``leaves_workspace``
(right after the real check returns), which is the window the old excerpt
path had, because it opened the file with the built-in ``open`` rather
than ``os.open``. Each test asserts the swap really happened.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server import review_reader, reviews
from tests.test_review import _review_context

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")

INSIDE = '{"rows": 12}'
SECRET = '{"token": "SECRET-1234"}'


def _layout(tmp_path: Path, workspace: Path, name: str) -> Path:
    """``workspace/data/<name>`` inside, ``outside/<name>`` holding a secret."""

    (workspace / "data").mkdir(parents=True, exist_ok=True)
    (workspace / "data" / name).write_text(INSIDE, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / name).write_text(SECRET, encoding="utf-8")
    return outside


def _swap_folder(workspace: Path, outside: Path) -> None:
    """What a Cell process can do at any moment: put a link where a folder was."""

    os.rename(workspace / "data", workspace / "data.moved")
    os.symlink(outside, workspace / "data")


def _swap_on_open(monkeypatch, name: str, swap) -> list[bool]:
    """Run ``swap`` inside the first ``os.open`` of ``name``, before it opens."""

    fired: list[bool] = []
    real_open = os.open

    def hooked(path, flags, *args, **kwargs):
        if not fired and os.path.basename(os.fspath(path)) == name:
            fired.append(True)
            swap()
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", hooked)
    return fired


@pytest.mark.parametrize("by", ["artifact_id", "path"])
def test_read_file_reads_the_file_it_opened_when_a_folder_is_swapped(
    monkeypatch, tmp_path, by
):
    workspace = tmp_path / "ws"
    outside = _layout(tmp_path, workspace, "result.txt")
    reader = review_reader.ReviewReader(
        cells=[],
        artifacts=[
            {
                "artifact_id": "a1",
                "filename": "data/result.txt",
                "path": str(workspace / "data" / "result.txt"),
            }
        ],
        workspace=workspace,
    )
    fired = _swap_on_open(
        monkeypatch, "result.txt", lambda: _swap_folder(workspace, outside)
    )

    args = {"artifact_id": "a1"} if by == "artifact_id" else {"path": "data/result.txt"}
    result = json.loads(reader.call("read_file", args))

    assert fired, "the swap did not run; the test proves nothing"
    assert (workspace / "data").is_symlink()
    assert "SECRET" not in json.dumps(result)
    # It read the file that was inside the workspace when it was opened.
    assert result.get("text") == INSIDE


def test_a_link_inside_the_workspace_is_read_and_cannot_be_retargeted_mid_read(
    monkeypatch, tmp_path
):
    workspace = tmp_path / "ws"
    outside = _layout(tmp_path, workspace, "result.txt")
    os.rename(workspace / "data", workspace / "real")
    os.symlink(workspace / "real", workspace / "data")  # a Cell's own link, inside
    reader = review_reader.ReviewReader(
        cells=[],
        artifacts=[
            {
                "artifact_id": "a1",
                "filename": "data/result.txt",
                "path": str(workspace / "data" / "result.txt"),
            }
        ],
        workspace=workspace,
    )
    assert json.loads(reader.call("read_file", {"path": "data/result.txt"}))[
        "text"
    ] == (INSIDE)

    def retarget() -> None:
        os.unlink(workspace / "data")
        os.symlink(outside, workspace / "data")

    fired = _swap_on_open(monkeypatch, "result.txt", retarget)
    result = json.loads(reader.call("read_file", {"artifact_id": "a1"}))

    assert fired, "the swap did not run; the test proves nothing"
    assert "SECRET" not in json.dumps(result)
    assert result.get("text") == INSIDE


def _save_without_snapshot(store, st, path: Path, filename: str) -> None:
    data = path.read_bytes()
    store.save_artifact(
        path=str(path),
        filename=filename,
        content_type="application/json",
        size_bytes=len(data),
        checksum=hashlib.sha256(data).hexdigest(),
        frame_id=st.root_frame_id,
        project_id=st.project_id,
    )


@pytest.mark.stubbed_backend
def test_the_packet_excerpt_reads_the_file_it_opened_when_a_folder_is_swapped(
    monkeypatch, tmp_path
):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    workspace = Path(st.workspace)
    outside = _layout(tmp_path, workspace, "result.json")
    _save_without_snapshot(
        store, st, workspace / "data" / "result.json", "data/result.json"
    )

    fired = _swap_on_open(
        monkeypatch, "result.json", lambda: _swap_folder(workspace, outside)
    )
    real_check = review_reader.leaves_workspace

    def check_then_swap(recorded, root):
        answer = real_check(recorded, root)
        if not fired:
            fired.append(True)
            _swap_folder(workspace, outside)
        return answer

    # The old excerpt path checked here and then opened with the built-in open.
    monkeypatch.setattr(reviews, "leaves_workspace", check_then_swap, raising=False)

    seen: list[dict] = []

    def review(evidence, cfg, *_args):
        seen.append(evidence)
        return {"verdict": "pass", "summary": "No issues found", "issues": []}

    monkeypatch.setattr(gateway_mod, "review_evidence", review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Summarize the result",
        assistant_text="The result is saved.",
        artifact_versions_before={},
        cell_count_before=0,
    )

    assert fired, "the swap did not run; the test proves nothing"
    excerpts = [str(item.get("excerpt") or "") for item in seen[0]["changed_artifacts"]]
    assert not any("SECRET" in text for text in excerpts)
    assert excerpts == [INSIDE]
