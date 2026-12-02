"""H-78: a delegated child records its own tokens and duration.

The card said only ``turns 2/64``; the ``frames`` row of a delegated child
kept NULL token columns (only a frame the Agent *opened* was metered), so the
child page's header -- which reads that row -- and the delegation record
could not agree. The child now meters its replies onto its own frame, and its
result envelope (and the step card projected from it) carries ``usage`` read
back from that row plus ``duration_s``.

Real DelegationRunner, real local kernel; only the LLM is scripted.
"""

from __future__ import annotations

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import get_config
from openai4s.host_dispatch import _delegate_step_projection
from openai4s.llm import normalize_usage
from openai4s.store import get_store

_COUNTERS = {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500}


class _MeteredLLM:
    """Every reply bills a fixed, attested usage (as ``chat()`` attests it)."""

    def __init__(self, replies):
        self._replies = list(replies)

    def __call__(self, messages, cfg, **kw):
        content = (
            self._replies.pop(0)
            if self._replies
            else "```python\nhost.submit_output({'ok': 1}, ['Finished'])\n```"
        )
        return {
            "content": content,
            "reasoning": None,
            "usage": normalize_usage(dict(_COUNTERS), "chatgpt"),
            "finish_reason": "stop",
            "raw": {},
        }


def test_child_frame_row_carries_its_tokens_and_the_card_shows_them(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        loop_mod, "chat", _MeteredLLM(["```python\nprint('working')\n```"])
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    cfg = get_config()
    store = get_store(cfg.db_path)
    parent = store.new_frame(kind="turn", status="ready")
    runner = DelegationRunner(
        cfg, parent_frame_id=parent, store=store, workspace=workspace
    )
    try:
        result = runner({"request": "print then submit"})
    finally:
        runner.close()

    assert result["stop_reason"] == "submitted"
    frame = store.get_frame(result["frame_id"])
    # Two replies (the working cell, then the completion cell).
    assert frame["input_tokens"] == 2400
    assert frame["output_tokens"] == 600
    # The envelope reads the same row the child page's header reads.
    assert result["usage"] == {"input_tokens": 2400, "output_tokens": 600}
    assert isinstance(result["duration_s"], float)
    assert result["duration_s"] >= 0

    # The step card's projection carries both, for one child and a fan-out.
    view, _summary, _status = _delegate_step_projection(result, True)
    assert view["usage"] == {"input_tokens": 2400, "output_tokens": 600}
    assert view["duration_s"] == result["duration_s"]
    fan, _summary, _status = _delegate_step_projection([result, result], True)
    assert [child["usage"]["input_tokens"] for child in fan["children"]] == [
        2400,
        2400,
    ]

    # The parent frame is not charged for the child's replies.
    parent_row = store.get_frame(parent)
    assert not parent_row.get("input_tokens")


def test_an_embedders_frame_is_still_not_metered_by_default(monkeypatch):
    """Paired negative: only the DelegationRunner opts a given frame in."""
    from openai4s.agent.loop import Agent

    store = get_store(get_config().db_path)
    frame_id = store.new_frame(kind="turn", model="m", depth=1)
    monkeypatch.setattr(loop_mod, "chat", _MeteredLLM(["Still thinking."] * 3))
    agent = Agent(
        use_skills=False, allow_delegate=False, max_turns=1, frame_id=frame_id
    )
    agent.run("child")
    frame = store.get_frame(frame_id)
    assert frame["input_tokens"] is None
