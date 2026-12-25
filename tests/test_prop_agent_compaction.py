"""Property tests for context compaction: when it may replace history, and how.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| an empty or truncated summary adopted as the handoff, or a truncation spelled by another wire not retried | ``test_a_summary_replaces_history_only_when_it_is_usable`` | 12df32b58, 59a14915d, fb19bf670, d2d58dfab |
| a summary request sized without the previous handoff, or the whole middle sent at once | ``test_no_summary_request_outgrows_its_chunk_budget`` | bc953323b, 89efe7e69 |
| an archived output the kernel cannot read back, or a file planted at its digest path endorsed as it | ``test_every_archive_reference_reads_back_the_original_output`` | 34ae22fda, 26a600889, 9d88515a0 |
| a compaction breaker that never trips on failures, or never re-arms once the context grows | ``test_the_compaction_breaker_follows_its_state_machine`` | 402fa68e2, bcb519190 |
"""

from __future__ import annotations

import copy
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import openai4s.agent.compaction as comp
import openai4s.agent.runtime as runtime_mod
from openai4s.agent.models import RunState
from openai4s.config import get_config
from openai4s.storage.governance import QuotaExceeded

pytestmark = pytest.mark.stubbed_backend

_FULL = "\n\n".join(f"## {field}\n- recorded." for field in comp.HANDOFF_FIELDS)
_PARTIAL = "## Objective\n- fit the dose-response curve"

# (finish_reason, provider_finish_reason, truncated?) as each wire reports it.
_FINISH = [
    ("stop", None, False),
    ("end_turn", None, False),
    ("STOP", None, False),
    (None, None, False),
    ("length", None, True),
    ("max_tokens", None, True),
    ("MAX_TOKENS", None, True),
    ("max_output_tokens", None, True),
    ("stop", "incomplete", True),
]
_TEXT = ["", "   \n", _PARTIAL, _FULL]


def _reply(text: str, finish: tuple[str | None, str | None, bool]) -> dict:
    reply: dict[str, Any] = {"content": text, "usage": {}}
    if finish[0] is not None:
        reply["finish_reason"] = finish[0]
    if finish[1] is not None:
        reply["provider_finish_reason"] = finish[1]
    return reply


def _history() -> list[dict]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "old work"},
        {"role": "user", "content": "old result"},
        {"role": "assistant", "content": "recent"},
    ]


def _usable(text: str, truncated: bool) -> bool:
    return bool(text.strip()) and (not truncated or text == _FULL)


@given(
    first=st.tuples(st.sampled_from(_TEXT), st.sampled_from(_FINISH)),
    retry=st.tuples(st.sampled_from(_TEXT), st.sampled_from(_FINISH)),
)
@example(first=("", _FINISH[4]), retry=("", _FINISH[0])).via("12df32b58")
@example(first=("", _FINISH[0]), retry=(_FULL, _FINISH[0])).via("12df32b58")
@example(first=(_PARTIAL, _FINISH[6]), retry=(_FULL, _FINISH[0])).via("59a14915d")
@example(first=(_PARTIAL, _FINISH[8]), retry=(_FULL, _FINISH[0])).via("fb19bf670")
@example(first=(_FULL, _FINISH[4]), retry=(_PARTIAL, _FINISH[0])).via("d2d58dfab")
def test_a_summary_replaces_history_only_when_it_is_usable(
    first: tuple[str, tuple], retry: tuple[str, tuple]
) -> None:
    """History is replaced only by a non-empty summary that was not cut short.

    A summary reply truncated on any wire's spelling (``length``,
    ``max_tokens``, ``MAX_TOKENS``, ``max_output_tokens``, or a Responses
    ``incomplete``) is retried once, headings or not. The reply then kept is
    adopted only when it is non-empty and, if still truncated, carries every
    handoff heading; otherwise ``compact()`` raises ``CompactionSummaryError``
    and leaves the history and the archive untouched.

    Generalises: 12df32b58, 59a14915d, fb19bf670, d2d58dfab.
    """
    replies = [_reply(first[0], first[1]), _reply(retry[0], retry[1])]
    calls: list[dict] = []

    def fake_chat(request: Any, llm: Any, **kwargs: Any) -> dict:
        calls.append(kwargs)
        return replies[len(calls) - 1]

    truncated = first[1][2]
    kept_text, kept_finish = retry if truncated else first
    messages = _history()
    snapshot = copy.deepcopy(messages)
    with (
        tempfile.TemporaryDirectory() as archive,
        mock.patch.object(comp, "chat", fake_chat),
    ):
        if _usable(kept_text, kept_finish[2]):
            result = comp.compact(
                messages, get_config(), keep_recent=1, archive_dir=archive
            )
            notes = [m for m in result if m.get("compaction_handoff")]
            assert len(notes) == 1
            assert kept_text.strip().splitlines()[-1] in notes[0]["content"]
        else:
            with pytest.raises(comp.CompactionSummaryError):
                comp.compact(messages, get_config(), keep_recent=1, archive_dir=archive)
            assert messages == snapshot
            assert list(Path(archive).glob("compaction-*.json")) == []
    assert len(calls) == (2 if truncated else 1)


# --- how a long middle is cut into summary requests ------------------------

_BUDGET = 20_000


@given(
    sizes=st.lists(st.integers(100, 2_400), min_size=2, max_size=40),
    handoff_tokens=st.sampled_from([0, 200, 2_000, 4_000]),
    summary_tokens=st.sampled_from([50, 1_000, 3_500]),
)
@example(sizes=[2_400] * 30, handoff_tokens=0, summary_tokens=50).via("bc953323b")
@example(sizes=[2_400] * 40, handoff_tokens=4_000, summary_tokens=3_500).via(
    "89efe7e69"
)
def test_no_summary_request_outgrows_its_chunk_budget(
    sizes: list[int], handoff_tokens: int, summary_tokens: int
) -> None:
    """Every summary request fits the chunk budget, the previous handoff included.

    However long the middle of the history and however long the handoff a
    chunk carries forward (the one already in the history, or the summary of
    the chunk before), each summary request's prompt stays within the chunk
    budget the context window allows, as long as no single atomic exchange
    is larger than that budget's floor.

    Generalises: bc953323b, 89efe7e69.
    """
    messages: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
    ]
    if handoff_tokens:
        messages.append(
            {
                "role": "system",
                "content": comp.COMPACTION_NOTE_PREFIX + "h" * (4 * handoff_tokens),
                "compaction_handoff": True,
            }
        )
    for n, chars in enumerate(sizes):
        messages.append({"role": "assistant", "content": f"step {n}"})
        messages.append({"role": "user", "content": "[Observation] " + "o" * chars})
    messages.append({"role": "assistant", "content": "recent"})
    prompts: list[str] = []

    def fake_chat(request: Any, llm: Any, **kwargs: Any) -> dict:
        prompts.append(request[-1]["content"])
        return {"content": _FULL + "\n" + "s" * (4 * summary_tokens), "usage": {}}

    chunk_budget = min(48_000, int(0.3 * _BUDGET))
    with mock.patch.object(comp, "chat", fake_chat):
        comp.compact(messages, get_config(), keep_recent=1, context_budget=_BUDGET)
    for prompt in prompts:
        # A few tokens of slack: pieces are priced one by one, the batch is
        # rendered as one JSON array.
        assert comp._chars_to_tokens(prompt) <= chunk_budget + 16


# --- archived outputs and what was already at their paths -------------------

_PLANT = ["none", "other", "torn", "same"]
_TXT = re.compile(r"\.openai4s/context/[0-9a-f]{64}\.txt")


def _blob(digest: str, content: Any) -> str:
    return json.dumps({"schema_version": 2, "sha256": digest, "content": content})


@given(
    content=st.sampled_from(
        [
            "line one\nline two\n" * 12,
            "数据 " * 40,
            {"rows": list(range(30)), "note": "x" * 40},
        ]
    ),
    workspace_plant=st.sampled_from(_PLANT),
    text_plant=st.sampled_from(["none", "other", "same"]),
    archive_plant=st.sampled_from(_PLANT),
)
@example(
    content="line one\nline two\n" * 12,
    workspace_plant="none",
    text_plant="none",
    archive_plant="none",
).via("34ae22fda")
@example(
    content="line one\nline two\n" * 12,
    workspace_plant="other",
    text_plant="none",
    archive_plant="none",
).via("26a600889")
@example(
    content="数据 " * 40,
    workspace_plant="torn",
    text_plant="none",
    archive_plant="none",
).via("9d88515a0")
def test_every_archive_reference_reads_back_the_original_output(
    content: Any, workspace_plant: str, text_plant: str, archive_plant: str
) -> None:
    """Every reference a compacted output carries opens to exactly that output.

    ``compact()`` with a kernel workspace replaces an oversized output with a
    marker; whatever a cell left beforehand at the digest paths (nothing, a
    blob of other content, torn bytes, or this very blob), the host archive
    reference, the workspace JSON reference, and any plain-text copy the
    marker names each hold exactly the original output. With nothing of
    another content at the workspace digest path, the marker names a
    workspace copy the kernel can open.

    Generalises: 34ae22fda, 26a600889, 9d88515a0.
    """
    digest = comp.content_digest(content)
    with tempfile.TemporaryDirectory() as root:
        workspace = Path(root, "ws")
        archive = Path(root, "archive")
        targets = {
            "workspace": workspace / ".openai4s" / "context" / f"{digest}.json",
            "archive": archive / "blobs" / digest[:2] / f"{digest}.json",
        }
        for where, plant in (
            ("workspace", workspace_plant),
            ("archive", archive_plant),
        ):
            target = targets[where]
            target.parent.mkdir(parents=True, exist_ok=True)
            if plant == "other":
                target.write_text(_blob(digest, "planted by a cell"), "utf-8")
            elif plant == "torn":
                target.write_text('{"schema_version": 2, "sha', "utf-8")
            elif plant == "same":
                target.write_text(_blob(digest, content), "utf-8")
        text_path = targets["workspace"].with_suffix(".txt")
        text = content if isinstance(content, str) else comp._json_text(content)
        if text_plant == "other":
            text_path.write_text("planted text", "utf-8")
        elif text_plant == "same":
            text_path.write_bytes(text.encode("utf-8"))
        messages = [
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "ran it"},
            {"role": "tool", "name": "web_fetch", "content": content},
        ]
        with mock.patch.object(comp, "chat", side_effect=AssertionError("no summary")):
            result = comp.compact(
                messages,
                get_config(),
                archive_dir=archive,
                workspace=workspace,
                large_output_chars=64,
            )
        archived = result[2].get("content_archive") or {}
        assert archived.get("sha256") == digest
        if "archive_ref" in archived:
            assert comp.load_archived_content(archive, digest) == content
        ref = archived.get("workspace_ref")
        if ref is not None:
            blob = json.loads((workspace / ref).read_text("utf-8"))
            assert blob["sha256"] == digest and blob["content"] == content
        else:
            assert workspace_plant == "other"
        for named in _TXT.findall(result[2]["content"]):
            assert (workspace / named).read_text("utf-8") == text


# --- the compaction breaker ------------------------------------------------

_OUTCOMES = ["fail", "low", "good", "cancel", "quota"]


class _Compact:
    """``compact()`` answering with the current turn's outcome."""

    def __init__(self) -> None:
        self.outcome = ""
        self.calls = 0

    def __call__(self, messages: list[dict], cfg: Any, **kwargs: Any) -> list[dict]:
        self.calls += 1
        outcome = self.outcome
        if outcome == "fail":
            raise RuntimeError("summary call rejected")
        if outcome == "cancel":
            raise comp.CompactionCancelled("stopped")
        if outcome == "quota":
            raise QuotaExceeded("quota", scope="user", kind="llm", window="day")
        if outcome == "low":
            return messages
        return [messages[0], {"role": "system", "content": "summary"}]


@given(
    turns=st.lists(
        st.tuples(
            st.sampled_from([600, 800, 1_000, 1_400, 2_200]), st.sampled_from(_OUTCOMES)
        ),
        min_size=1,
        max_size=8,
    )
)
@example(turns=[(600, "fail"), (600, "fail"), (600, "fail")]).via("402fa68e2")
@example(turns=[(600, "low"), (600, "low"), (1_000, "good")]).via("bcb519190")
# A turn the open breaker skips, then the one that re-arms it.
@example(
    turns=[
        (600, "fail"),
        (600, "fail"),
        (600, "good"),
        (1_000, "fail"),
        (600, "fail"),
    ]
)
@example(turns=[(600, "low"), (600, "low"), (1_000, "low")])
def test_the_compaction_breaker_follows_its_state_machine(
    turns: list[tuple[int, str]],
) -> None:
    """The breaker opens on repeated futility and re-arms once the context grows.

    Over any sequence of turns that each need compaction, ``compact()`` is
    attempted unless the breaker is open; it opens after two consecutive
    failures (a cancelled run or a refused quota is not a failure) or two
    low-yield attempts, and closes again, both streaks cleared, on the first
    turn whose context has grown to 1.5x its size when it opened.

    Generalises: 402fa68e2, bcb519190.
    """
    cfg = SimpleNamespace(
        compaction_dir=None, context_window_tokens=1_000, compaction_trigger_ratio=0.5
    )
    fake = _Compact()
    policy = runtime_mod.CompactionPolicy(cfg)
    is_open, opened_at, failures, lows = False, 0, 0, 0
    with mock.patch.object(runtime_mod, "compact", fake):
        for n, (tokens, outcome) in enumerate(turns):
            state = RunState(
                [
                    {"role": "user", "content": "task"},
                    {"role": "assistant", "content": "x" * (4 * tokens)},
                ],
                8,
            )
            size = comp.estimate_context(state.messages).total
            calls = fake.calls
            # The turn's own outcome: a turn the open breaker skips never
            # asks for one, and must not hand its outcome to a later turn.
            fake.outcome = outcome
            policy.prepare(state)
            attempted = True
            if is_open:
                if size < opened_at * 1.5:
                    attempted = False
                else:
                    is_open, opened_at, failures, lows = False, 0, 0, 0
            assert (fake.calls - calls == 1) == attempted, (n, turns)
            if not attempted:
                continue
            if outcome == "fail":
                failures += 1
            elif outcome == "low":
                lows += 1
                failures = 0
            elif outcome == "good":
                lows = failures = 0
            if failures >= 2 or lows >= 2:
                if not is_open:
                    is_open, opened_at = True, size
            assert policy.circuit_open == is_open, (n, turns)
