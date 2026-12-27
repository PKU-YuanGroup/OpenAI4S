"""Which capture takes the note of where a remote result was computed.

`host.fold` and `host.score_mutations` run on another machine. Where they ran
(host, engine, remote directory) goes with the Cell that called them; see
`test_remote_provenance_per_run.py`. Only a call that no Cell made still waits in
a buffer of the session, and `ArtifactManager.capture` drains that buffer into
the environment it records for the files of a Cell. An entry that stayed behind
would be attached to whatever cell wrote a file next: the fold in cell 3 becoming
the provenance of a figure from cell 7, which the comment inside `capture`
describes as a fixed bug.

This file also used to require that the refresh of a remote job drains the
buffer. It must not. A job puts nothing there, since its origin is in its Stage
11 receipt, so what a refresh took was the entry of a Cell, which might still be
running. `test_compute_refresh_ended_job.py` covers that with a real Cell.

The first three call `ArtifactManager.capture` itself with a recording drain,
because the claim is about what the capture call does with it — a test that only
checked the gateway line would pass against a `capture` that ignored the
argument.
"""

from __future__ import annotations

import hashlib
import types
from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.server.artifacts import ArtifactManager
from openai4s.store import get_store


class _Session:
    def __init__(self, workspace: Path, root_frame_id: str) -> None:
        self.workspace = workspace
        self.root_frame_id = root_frame_id
        self.project_id = "science"
        self.cell_index = 1


@pytest.fixture
def harness(tmp_path):
    cfg = Config(data_dir=tmp_path)
    cfg.ensure_dirs()
    store = get_store(cfg.db_path)
    store.create_project(name="Science", project_id="science")
    root = store.new_frame(kind="turn", project_id="science", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    manager = ArtifactManager(
        data_dir=tmp_path,
        store=store,
        workspace_for=lambda _frame_id: workspace,
        broadcast=lambda _frame_id, _event: None,
        guess_content_type=lambda name: "application/octet-stream",
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    yield types.SimpleNamespace(
        cfg=cfg,
        store=store,
        root=root,
        workspace=workspace,
        manager=manager,
        session=_Session(workspace, root),
    )
    store.close()


_REMOTE = [
    {
        "service": "ssh",
        "host": "lab",
        "engine": "cuda-12",
        "remote_dir": "~/.openai4s-jobs/j-1",
        "env": {"python": "3.12.3", "packages": ["torch==2.4.0"]},
    }
]


def test_an_artifact_records_the_host_that_produced_it(harness):
    """Without the drain the snapshot describes this laptop, not the GPU box."""
    (harness.workspace / "result.npy").write_bytes(b"\x93NUMPY payload")
    drained: list[bool] = []

    def drain():
        drained.append(True)
        return _REMOTE

    result = harness.manager.capture(
        harness.session,
        1,
        None,
        {},
        lambda event: None,
        language="native",
        drain_remote_provenance=drain,
    )

    assert drained, "the capture never drained the remote buffer"
    assert result.artifacts, "the file was not registered"
    version_id = result.artifacts[0]["version_id"]
    meta = harness.store.version_meta(version_id)
    snapshot_id = meta.get("env_snapshot_id")
    assert snapshot_id, "the version carries no environment at all"
    snapshot = harness.store.get_env_snapshot(snapshot_id) or {}
    remote = (snapshot.get("payload") or snapshot).get("remote")
    assert remote, f"the snapshot has no remote provenance: {snapshot}"
    assert remote[0]["host"] == "lab"
    assert remote[0]["engine"] == "cuda-12"


def test_the_buffer_is_drained_even_when_the_cell_wrote_nothing(harness):
    """Otherwise the entry lands on whatever cell writes a file next.

    A remote run that produced no local output still has to clear its buffer:
    `capture`'s own comment says the drain happens every cell and only the
    environment freeze is skipped.
    """
    drained: list[bool] = []

    def drain():
        drained.append(True)
        return _REMOTE

    result = harness.manager.capture(
        harness.session,
        1,
        None,
        {},
        lambda event: None,
        language="native",
        drain_remote_provenance=drain,
    )

    assert drained, "a cell with no output left the remote entry buffered"
    assert not result.artifacts


def test_a_capture_with_no_remote_drain_is_still_local(harness):
    """The gate must not invent remote provenance for ordinary local writes."""
    (harness.workspace / "local.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    result = harness.manager.capture(
        harness.session, 1, None, {}, lambda event: None, language="python"
    )

    assert result.artifacts
    meta = harness.store.version_meta(result.artifacts[0]["version_id"])
    snapshot_id = meta.get("env_snapshot_id")
    if snapshot_id:
        snapshot = harness.store.get_env_snapshot(snapshot_id) or {}
        assert not (snapshot.get("payload") or snapshot).get("remote")


def test_the_drain_resolves_to_the_dispatchers_buffer_when_there_is_one():
    """The other half: what the gateway hands to the capture of a Cell.

    It is the session dispatcher's own buffer rather than a stand-in.
    """
    from openai4s.server import gateway as gateway_mod

    class _Dispatcher:
        def pop_remote_provenance(self):
            return _REMOTE

    dispatcher = _Dispatcher()
    with_state = types.SimpleNamespace(dispatcher=dispatcher)
    without = types.SimpleNamespace(dispatcher=None)

    drain = gateway_mod.SessionRunner._remote_provenance_drain(with_state)
    assert drain is not None
    assert drain() == _REMOTE
    assert gateway_mod.SessionRunner._remote_provenance_drain(without) is None
