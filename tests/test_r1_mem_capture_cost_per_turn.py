"""R1-MEM-25: what the automatic capture spends per finished turn.

One recorded session, turn by turn, through the real gateway and the real
meter (purpose "memory"): the capture's model calls and input characters.
A turn that states something costs one call of the system prompt plus the
message. A failed turn and a "thanks!" cost nothing already. But a one-line
question, in English or Chinese, cost a call too, and so did a tool-only turn
asked as one (2,300 input characters with no memories, 9,700 with the newest
40 listed): the capture read a question as it reads a statement, and a
question states nothing to keep. A one-line question is no longer sent. An
instruction or a request put as a question still is (it can carry a
preference: "in Chinese as usual"), so is a question that also says
something -- a standing rule, a reason given as fact, who the person is --
and so is what the task found.
"""

from __future__ import annotations

import json
import time

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.server import gateway as gateway_mod
from openai4s.server.memory_capture import _SYSTEM, extractor_input, only_asks

DAY = 86_400_000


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


def _usage(inp, out):
    counters = {"input_tokens": inp, "output_tokens": out}
    return UsageMetrics(counters, usage_evidence(counters, counters))


class _Extractor:
    """The capture's model. Its usage reports the input characters it read."""

    def __init__(self):
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {
            "content": "[]",
            "usage": _usage(sum(len(m["content"]) for m in messages), 2),
        }


def _call(name, arguments):
    return {
        "id": f"{name}-0",
        "wire_id": f"{name}-0",
        "name": name,
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }


def _reply(call):
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
    }


def _finalize(limitations=()):
    return _reply(
        _call(
            "finalize_response",
            {
                "summary": "Done.",
                "completion_bullets": ["Answered the request"],
                "limitations": list(limitations),
            },
        )
    )


LIMITATION = "DESeq2 is not installed in this R environment; used edgeR instead."

#: (what the turn is, the person's message, the model's replies, whether the
#: capture reads the message, the findings it is handed)
TRANSCRIPT = [
    (
        "a standing preference",
        "From now on, label every figure axis in English, not Chinese.",
        [_finalize()],
        True,
        "",
    ),
    (
        "a one-line question",
        "Which normalisation does the counts table in this project use?",
        [_finalize()],
        False,
        "",
    ),
    (
        "a one-line question in Chinese",
        "这个项目的原始计数矩阵用的是哪一种标准化方法，是 TPM 还是 CPM？",
        [_finalize()],
        False,
        "",
    ),
    (
        "a tool-only turn asked as a question",
        "Which artifacts have been saved in this session so far?",
        [_reply(_call("list_artifacts", {})), _finalize()],
        False,
        "",
    ),
    (
        # An instruction can carry a preference ("in Chinese as usual"); what
        # decides is what the person said, not which tools the turn ran.
        "a tool-only turn given as an instruction",
        "List the artifacts saved in this session so far.",
        [_reply(_call("list_artifacts", {})), _finalize()],
        True,
        "",
    ),
    (
        "a failed turn",
        "Run the differential expression on the counts table for the fin samples.",
        [RuntimeError("provider down")],
        None,
        "",
    ),
    ("a thank-you", "thanks!", [_finalize()], False, ""),
    (
        "a question that gives a reason as fact",
        "Since we only have three replicates per group, is DESeq2 still right?",
        [_finalize()],
        True,
        "",
    ),
    (
        "a question that sets a rule",
        "Could you always put the sample size in the figure title?",
        [_finalize()],
        True,
        "",
    ),
    (
        "a Chinese question that says who the person is",
        "我们实验室做斑马鱼，参考基因组该用哪个版本？",
        [_finalize()],
        True,
        "",
    ),
    (
        "a question whose task found something",
        "Which test did the differential expression end up using?",
        [_finalize([LIMITATION])],
        False,
        f"- {LIMITATION}",
    ),
]


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


@pytest.fixture
def session(monkeypatch, tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=3,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    runner.store.update_frame(frame_id, name="Existing session")
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    extractor = _Extractor()
    # The gateway's own capture and meter; only its model and thread are stubs.
    runner.memory_capture._chat_call = extractor
    runner.memory_capture._thread_factory = _Now
    replies: list = []

    def model(messages, cfg, on_delta=None, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(gateway_mod, "chat", model)
    yield runner, frame_id, extractor, replies
    runner.store.close()


def _metered(store):
    now = int(time.time() * 1000)
    data = store.governance.personal_usage(since_ms=now - DAY, until_ms=now + 1000)
    row = {r["purpose"]: r for r in data["purposes"]}.get("memory") or {}
    return row.get("calls", 0), row.get("fresh_input", 0)


@pytest.mark.stubbed_backend
def test_each_finished_turn_spends_what_it_can_keep(session):
    runner, frame_id, extractor, replies = session
    spent = []
    for name, text, script, reads, findings in TRANSCRIPT:
        replies[:] = script
        calls_before, chars_before = _metered(runner.store)
        shown_before = len(extractor.calls)
        status = runner.run_message(frame_id, "default", text)["status"]
        calls, chars = _metered(runner.store)
        spent.append((name, calls - calls_before, chars - chars_before))

        if reads is None:
            assert status == "failed", name
        else:
            assert status == "completed", name
        if not reads and not findings:
            assert spent[-1][1:] == (0, 0), name
            continue
        assert len(extractor.calls) == shown_before + 1, name
        shown = extractor_input(text if reads else "", [], findings)
        assert extractor.calls[-1][1]["content"] == shown, name
        assert spent[-1][1:] == (1, len(_SYSTEM) + len(shown)), name
        if not reads:
            assert text not in shown, name

    # Six calls for eleven turns: the five that say something, and the one
    # whose task found something.
    assert sum(calls for _, calls, _ in spent) == 6


ASKS = [
    "Which normalisation does the counts table in this project use?",
    "What is the FDR threshold here?",
    "How do I rerun the clustering with a different resolution?",
    "Which artifacts have been saved in this session so far?",
    "Is the batch effect still visible after Harmony?",
    "这个项目的原始计数矩阵用的是哪一种标准化方法，是 TPM 还是 CPM？",
    "差异基因有多少个？",
    "批次效应校正后还明显吗？",
    "阈值是多少呢",
]

STATES = [
    # An instruction, which can carry a preference.
    "From now on, label every figure axis in English, not Chinese.",
    "Use Scanpy for the clustering.",
    "单细胞分析统一用 Scanpy，不用 Seurat。",
    "List the artifacts saved in this session so far.",
    "Summarise these results for me, in Chinese as usual, with ggplot2 plots.",
    "列出这个会话里保存的文件。",
    # A request put as a question.
    "Can you show me the volcano plot again?",
    "Could you reply in Chinese?",
    "Which samples failed QC, please?",
    "请问能把图表改成英文吗？",
    "把图例放到图的下面好吗？",
    # A question that also says something.
    "Which plot style should I use, ggplot2 as usual?",
    "Since we only have three replicates per group, is DESeq2 still right?",
    "Could you always put the sample size in the figure title?",
    "I work on zebrafish, which reference genome should I use?",
    "I'm on a Mac, how do I install R?",
    "Our lab sequences on NovaSeq, which aligner fits best?",
    "Why not use limma instead?",
    "我们实验室做斑马鱼，参考基因组该用哪个版本？",
    "以后图表都用英文标签可以吗？",
    "因为样本只有三个重复，DESeq2 还合适吗？",
    # Two sentences, two lines, or more than one short line.
    "The batch is B2. Which samples are in it?",
    "Which samples are in batch B2?\nThey were sequenced in March.",
    "Which of these " + "very " * 60 + "long options is right?",
]


@pytest.mark.parametrize("text", ASKS)
def test_a_message_that_only_asks(text):
    assert only_asks(text)


@pytest.mark.parametrize("text", STATES)
def test_a_message_that_says_something(text):
    assert not only_asks(text)
