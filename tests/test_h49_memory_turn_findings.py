"""H-49: the extractor also reads what the turn found about its environment.

It read only the person's question, so what a task learned -- a package
missing, a site blocked, which route worked -- was never kept and the next
session in the project hit it again. A completed turn now hands the same,
single capture call its limitations (the structured completion's, else the
Limitations section of the answer), and only project facts may come of them.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.memory_capture import MemoryAutoCapture

LIMITATIONS = [
    "DESeq2 is not installed in this R environment; used edgeR's exact test.",
    "The GEO download was blocked by the network policy; used the local copy.",
]


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Now:
    """A thread that runs its target on ``start()``, so the test can look."""

    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        self._target()


class _Extractor:
    def __init__(self, items):
        self.items = items
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": json.dumps(self.items), "usage": {}}


FACTS = [
    {
        "text": "DESeq2 is not installed here; edgeR works instead.",
        "lifetime": "durable",
        "category": "fact",
        "scope": "project",
    },
    {
        "text": "Works on differential expression in zebrafish.",
        "lifetime": "durable",
        "category": "preference",
        "scope": "person",
    },
]


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _runner(monkeypatch, tmp_path, extractor, limitations):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    runner.store.update_frame(frame_id, name="Existing session")
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    runner.memory_capture = MemoryAutoCapture(
        store=lambda: runner.store, chat_call=extractor, thread_factory=_Now
    )

    def finalize(messages, cfg, on_delta=None, **kwargs):
        arguments = {
            "summary": "The differential expression is in the edgeR table.",
            # A native-only test turn: no execution claim (no cell ran).
            "completion_bullets": ["Answered the request"],
            "limitations": limitations,
        }
        call = {
            "id": "finalize-1",
            "wire_id": "finalize-1",
            "name": "finalize_response",
            "ordinal": 0,
            "raw_arguments": json.dumps(arguments),
            "arguments": arguments,
            "parse_error": None,
            "provider_meta": {"provider": "test"},
        }
        assistant = {"role": "assistant", "content": "", "tool_calls": [call]}
        return {
            "content": "",
            "usage": {},
            "tool_calls": [call],
            "assistant_message": assistant,
        }

    monkeypatch.setattr(gateway_mod, "chat", finalize)
    return runner, frame_id


def _proposed(runner):
    return runner.store.memories.review("default")


def test_a_turns_limitations_reach_the_one_extractor_call(monkeypatch, tmp_path):
    extractor = _Extractor(FACTS[:1])
    runner, frame_id = _runner(monkeypatch, tmp_path, extractor, LIMITATIONS)
    typed = "Run the differential expression on the counts table for the fin samples."
    assert runner.run_message(frame_id, "default", typed)["status"] == "completed"

    assert len(extractor.calls) == 1
    shown = extractor.calls[0][1]["content"]
    assert typed in shown
    for line in LIMITATIONS:
        assert line in shown
    # Only the limitations: the answer's summary is not memory material.
    assert "is in the edgeR table" not in shown
    queue = _proposed(runner)
    assert [row["content"] for row in queue["pending"]] == [FACTS[0]["text"]]
    assert queue["pending"][0]["project_id"] == "default"


def test_a_harness_turn_is_still_asked_about_what_it_found(monkeypatch, tmp_path):
    extractor = _Extractor(FACTS)
    runner, frame_id = _runner(monkeypatch, tmp_path, extractor, LIMITATIONS)
    seed = (
        'Plan "Differential expression" is approved; start executing it '
        "automatically now."
    )
    assert runner.run_message(frame_id, "default", seed)["status"] == "completed"

    assert len(extractor.calls) == 1
    shown = extractor.calls[0][1]["content"]
    assert "User's message" not in shown and "approved" not in shown
    assert LIMITATIONS[1] in shown
    # No words of the person's: nothing about the person is kept.
    queue = _proposed(runner)
    assert [row["content"] for row in queue["pending"]] == [FACTS[0]["text"]]
    assert runner.store.memories.review("global") == {"pending": [], "held": []}


def test_a_turn_with_nothing_found_and_a_short_message_makes_no_call(
    monkeypatch, tmp_path
):
    extractor = _Extractor(FACTS)
    runner, frame_id = _runner(monkeypatch, tmp_path, extractor, [])
    assert runner.run_message(frame_id, "default", "thanks!")["status"] == "completed"
    assert extractor.calls == []


def test_turn_findings_reads_the_limitations_or_the_answers_section():
    from openai4s.server.memory_capture import turn_findings

    completion = {
        "output": {
            "summary": "3 of 8 genes changed.",
            "findings": ["log2FC of gene A is 3.2"],
            "limitations": ["  DESeq2 is missing  here. "],
        },
        "completion_bullets": ["Ran the test"],
    }
    assert turn_findings(completion) == "- DESeq2 is missing here."
    assert turn_findings({"output": {"caveats": "One caveat."}}) == "- One caveat."

    answer = (
        "Three genes changed.\n\n## Limitations\n\n- R's DESeq2 is missing.\n"
        "- The site needs a login.\n\n## Next steps\n- Rerun with DESeq2."
    )
    assert turn_findings(None, answer) == (
        "- R's DESeq2 is missing.\n- The site needs a login."
    )
    zh = "结果如下。\n\n限制与局限：\n- 缺少 DESeq2。\n\n下一步：\n- 安装后重跑。"
    assert turn_findings("plain text output", zh) == "- 缺少 DESeq2。"
    assert turn_findings({"output": {"summary": "Done."}}, "Done.") == ""
