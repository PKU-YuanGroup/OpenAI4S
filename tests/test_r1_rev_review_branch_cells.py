"""R1-REV-3: the Reviewer sees the Cells of the branch the answer is on.

H-5 made the automatic review read every Cell of the session instead of the
latest turn's, and tells the Reviewer that earlier-turn Cells are evidence
too. It read them with ``list_cells(root)``, which is every Cell ever logged
under the session: a fork's sibling branch, and the Cells a revert
abandoned, came along as "earlier turns" of this conversation, and the
Reviewer (and its ``read_cell`` tool) could take a number that only an
abandoned branch printed as support for the answer. The Notebook, the
evidence snapshot and the H-9 follow-up guard all read the active branch.
"""

from __future__ import annotations

import pytest

from openai4s import review as review_mod
from openai4s.server import gateway as gateway_mod
from tests.test_review import _review_context


def _cell(store, root, branch, index, code, stdout):
    cell_id = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code=code,
        result={"stdout": stdout},
        cell_index=index,
    )
    group = store.append_action_group(
        root_frame_id=root, branch_id=branch, turn_id=f"turn-{index}", kind="code"
    )
    store.allocate_execution_attempt(
        group_id=group["group_id"], producing_cell_id=cell_id
    )
    return cell_id


def _fork(store, root, branch_id, cell_cursor):
    checkpoint = store.create_session_checkpoint(
        root_frame_id=root,
        branch_id=root,
        reason="fork base",
        workspace_tree_id="a" * 64,
        action_cursor=0,
        message_cursor=0,
        cell_cursor=cell_cursor,
    )
    store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        branch_id=branch_id,
    )


@pytest.mark.stubbed_backend
def test_the_review_packet_holds_the_active_branch_only(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    _cell(store, fid, fid, 1, "load()", "loaded 12 rows")
    _fork(store, fid, "branch-alt", cell_cursor=1)
    # The parent branch went on after the fork point; the fork never saw it.
    _cell(store, fid, fid, 2, "fit_parent()", "PARENT-ONLY IC50 = 3.2 uM")
    cell_count_before = store.cell_count(fid)
    # This turn runs on the fork.
    _cell(store, fid, "branch-alt", 3, "fit_fork()", "IC50 = 32 uM")
    st.branch_id = "branch-alt"

    seen: list[dict] = []

    def review(evidence, cfg, *_args):
        seen.append(evidence)
        return {"verdict": "pass", "summary": "No issues found", "issues": []}

    monkeypatch.setattr(gateway_mod, "review_evidence", review)
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Fit the IC50 curve",
        assistant_text="IC50 is 32 uM.",
        artifact_versions_before={},
        cell_count_before=cell_count_before,
    )
    assert result is not None
    execution = seen[0]["execution"]
    stdout = [cell["stdout"] for cell in execution]
    assert not any("PARENT-ONLY" in text for text in stdout), stdout
    # The inherited Cell before the fork is this branch's earlier turn; the
    # fork's own Cell is this turn's.
    assert [(cell["stdout"], cell["turn"]) for cell in execution] == [
        ("loaded 12 rows", "earlier"),
        ("IC50 = 32 uM", "this"),
    ]
    # The Reviewer's read tool reads the same record.
    reader = seen[0].get("reader")
    if reader is not None:
        assert "PARENT-ONLY" not in reader.call("read_cell", {"cell_index": 2})
    packet = review_mod._bounded_packet(
        {k: v for k, v in seen[0].items() if k != "reader"}
    )
    assert "PARENT-ONLY" not in packet
