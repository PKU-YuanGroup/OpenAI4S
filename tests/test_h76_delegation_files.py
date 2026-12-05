"""H-76: the files a delegated child writes are that child's Artifacts.

Three children each wrote a CSV into the shared working directory; every card
read ``"artifacts": []`` and the parent Cell's capture registered all three
under the parent frame. The child's own kernel now reports the files it opened
for writing, the envelope lists them, and the parent's capture registers each
one under the child frame that wrote it.

Real DelegationRunner, local kernels and ArtifactManager; only the LLM is
scripted.
"""

from __future__ import annotations

import hashlib
import threading
from types import SimpleNamespace

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.agent.delegation_files import ChildWriteRegistry
from openai4s.config import get_config
from openai4s.host_dispatch import _delegate_step_projection
from openai4s.server.artifacts import ArtifactManager
from openai4s.store import get_store


def _first_user_text(messages) -> str:
    for message in messages:
        if message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else str(content)
    return ""


class _Scripted:
    """Each child writes the CSV its brief names, then submits."""

    def __init__(self):
        self._lock = threading.Lock()
        self._turns: dict[str, int] = {}

    def __call__(self, messages, cfg, **kw):
        brief = _first_user_text(messages)
        with self._lock:
            turn = self._turns.get(brief, 0)
            self._turns[brief] = turn + 1
        seed = brief.split("seed ")[1].split(".")[0]
        if turn == 0:
            content = (
                "```python\n"
                f"with open('seed{seed}.csv', 'w') as handle:\n"
                f"    handle.write('x,y\\n{seed},{seed}\\n')\n"
                "print('written')\n"
                "```"
            )
        else:
            content = (
                "```python\n"
                f"host.submit_output({{'seed': {seed}}}, ['Wrote seed{seed}.csv'])\n"
                "```"
            )
        return {
            "content": content,
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }


def _setup(tmp_path):
    cfg = get_config()
    store = get_store(cfg.db_path)
    parent = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = cfg.data_dir / "agent-workspaces" / parent
    workspace.mkdir(parents=True)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda _frame: workspace,
        broadcast=lambda _frame, _event: None,
        guess_content_type=lambda name: (
            "text/csv" if name.endswith(".csv") else "application/octet-stream"
        ),
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )

    session = SimpleNamespace(
        root_frame_id=parent, project_id="default", workspace=workspace
    )
    runner = DelegationRunner(
        cfg, parent_frame_id=parent, store=store, workspace=workspace
    )
    return store, parent, workspace, manager, session, runner


def test_files_three_children_wrote_become_each_childs_artifacts(monkeypatch, tmp_path):
    monkeypatch.setattr(loop_mod, "chat", _Scripted())
    store, parent, workspace, manager, session, runner = _setup(tmp_path)
    # The parent Cell's capture window opens before host.delegate runs ...
    before = manager.snapshot(workspace)
    try:
        results = runner(
            {
                "request": [
                    {"title": f"seed {n}", "request": f"Write seed {n}."}
                    for n in (1, 2, 3)
                ]
            }
        )
        # ... and the parent itself writes one file of its own in that Cell.
        (workspace / "summary.txt").write_text("parent\n")
        captured = manager.capture(
            session,
            1,
            "cell-parent",
            before,
            lambda _event: None,
            producer_for_path=runner.producer_for,
        )
    finally:
        runner.close()

    for result in results:
        # PR #317's CI saw one child with no submitted output, and the log
        # could not say whether its run raised or stopped: say it here, as a
        # string, which pytest prints whole (a dict it cuts at 240 characters).
        ended = (
            "child_id",
            "stop_reason",
            "task_status",
            "error",
            "turns",
            "max_turns",
            "final_message",
        )
        assert isinstance(result.get("output"), dict), str(
            {key: result.get(key) for key in ended}
        )
    by_seed = {result["output"]["seed"]: result for result in results}
    assert sorted(by_seed) == [1, 2, 3]
    for seed, result in by_seed.items():
        child_frame = result["frame_id"]
        # The envelope names the file the child's own kernel wrote ...
        assert result["files_written"] == [f"seed{seed}.csv"]
        # ... and the parent's capture registered it under that child.
        assert store.artifact_names_for_frame(child_frame) == [f"seed{seed}.csv"]
    # The parent's own file is still the parent's; all four were captured.
    assert store.artifact_names_for_frame(parent) == ["summary.txt"]
    assert len(captured.artifacts) == 4
    # The step card's fan-out projection carries each child's files.
    view, _summary, _status = _delegate_step_projection(results, True)
    assert sorted(child["files_written"][0] for child in view["children"]) == [
        "seed1.csv",
        "seed2.csv",
        "seed3.csv",
    ]


def test_a_file_changed_after_the_child_or_written_by_two_stays_with_the_parent(
    tmp_path,
):
    registry = ChildWriteRegistry()
    edited = tmp_path / "edited.csv"
    shared = tmp_path / "shared.csv"
    edited.write_text("child\n")
    shared.write_text("a\n")
    assert registry.record("child-a", str(edited))
    assert registry.record("child-a", str(shared))
    assert registry.record("child-b", str(shared))
    edited.write_text("parent rewrote it after the child\n")

    assert registry.producer_for(edited) is None
    assert registry.producer_for(shared) is None
    # A file that is not there is not recorded at all.
    assert registry.record("child-a", str(tmp_path / "missing.csv")) is False
    kept = tmp_path / "kept.csv"
    kept.write_text("child\n")
    registry.record("child-a", str(kept))
    assert registry.producer_for(kept) == "child-a"
    # Answered once: a later capture of the same path is the parent's.
    assert registry.producer_for(kept) is None
