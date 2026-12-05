"""H-34: a new session has a short title at once, and the title call thinks less.

The session showed its whole first message (an 80-character slice of it) for
24-60 seconds, until the model title arrived. The placeholder is now the
rule-made title (the first sentence, cut cleanly, in the message's own
language), and the model title replaces it when it comes. The title call asks
the provider for as little thinking as it allows, and a message the harness
composed never names a session.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.titles import SessionTitleService, heuristic_title
from openai4s.store import get_store

pytestmark = pytest.mark.stubbed_backend

_LONG = (
    "Please analyse the attached high-throughput viability screen and flag the "
    "outlier wells. Each plate has controls in the first and last column, and "
    "I need a short QC report with a heat map per plate."
)


class _Hub:
    def __init__(self):
        self.events = []

    def emitter(self, root_frame_id):
        return lambda event: self.events.append(event)

    def broadcast(self, root_frame_id, event):
        self.events.append(event)


def _runner(tmp_path, monkeypatch, title_reply):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=3,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    held = []

    def hold(*, target, name, daemon):
        # The model title is held back: what the session shows meanwhile is
        # the point of this test.
        held.append(target)
        return SimpleNamespace(start=lambda: None)

    def fake_ensure(st):
        st.dispatcher = SimpleNamespace(last_output=None)
        st.messages = [{"role": "system", "content": "sys"}]
        st.booted = True

    def finish(st, emit, visible):
        st.dispatcher.last_output = {"output": {"summary": "Done."}}
        st.last_model_prose = ""
        return "submitted"

    monkeypatch.setattr(
        gateway_mod, "chat", lambda messages, llm_cfg, **kw: dict(title_reply)
    )
    monkeypatch.setattr(runner, "_ensure_runtime", fake_ensure)
    monkeypatch.setattr(runner, "_loop", finish)
    runner.titles._thread_factory = hold
    return runner, held


def test_the_first_message_names_the_session_by_rule_until_the_model_title(
    tmp_path, monkeypatch
):
    runner, held = _runner(tmp_path, monkeypatch, {"content": "Viability screen QC"})
    store = get_store(runner.cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")

    runner.run_message(fid, "default", _LONG)

    shown = store.get_frame(fid)["task_summary"]
    # At once: the first sentence, cut on a word, never the prompt slice.
    assert shown == heuristic_title(_LONG)
    assert shown == "Please analyse the attached high-throughput viability screen…"
    assert shown != _LONG[:80]
    # The model title replaces it when it arrives.
    assert len(held) == 1
    held[0]()
    assert store.get_frame(fid)["task_summary"] == "Viability screen QC"


def test_a_chinese_first_message_gets_a_chinese_rule_title(tmp_path, monkeypatch):
    runner, _held = _runner(tmp_path, monkeypatch, {"content": "x"})
    store = get_store(runner.cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")

    runner.run_message(
        fid,
        "default",
        "请帮我分析这个高通量细胞活力筛选数据，找出异常孔并给出质量控制报告。附件是三块板。",
    )

    assert (
        store.get_frame(fid)["task_summary"] == "请帮我分析这个高通量细胞活力筛选数据"
    )


def test_a_harness_composed_first_message_never_names_the_session(
    tmp_path, monkeypatch
):
    runner, held = _runner(tmp_path, monkeypatch, {"content": "Model title"})
    store = get_store(runner.cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")

    runner.run_message(
        fid,
        "default",
        "Approved. Please strictly follow the plan above: run code, use the "
        "relevant skills, and produce result files.",
    )

    assert not store.get_frame(fid).get("task_summary")
    assert held == []


def _service(replies):
    calls = []

    def chat_call(messages, cfg, **kwargs):
        calls.append({"cfg": cfg, **kwargs})
        return replies.pop(0)

    store = SimpleNamespace(
        get_frame=lambda fid: {"name": None, "task_summary": "P"},
        update_frame=lambda fid, **fields: None,
        get_setting=lambda key, default=None: default,
    )
    service = SessionTitleService(
        store=store,
        broadcast=lambda fid, event: None,
        chat_call=chat_call,
        thread_factory=lambda *, target, name, daemon: SimpleNamespace(start=target),
    )
    return service, calls


def test_the_title_call_turns_thinking_off_where_the_provider_allows(monkeypatch):
    monkeypatch.delenv("OPENAI4S_TITLE_MODEL", raising=False)
    service, calls = _service([{"content": "Title"}])
    cfg = LLMConfig(provider="ark", api_key="k", model="ark-code-latest")

    service.spawn("f1", "message", cfg, "P")

    used = calls[0]["cfg"]
    # Ark maps "low" to `thinking.type = disabled`.
    assert used.reasoning_effort == "low"
    assert used.model == "ark-code-latest" and used.api_key == "k"
    # Still streamed with the chunks dropped.
    assert callable(calls[0]["on_delta"])
    # The session's own config is untouched.
    assert cfg.reasoning_effort == ""


def test_the_title_call_never_switches_thinking_on(monkeypatch):
    """An older Claude takes a thinking *budget*: asking for "low" there would
    turn thinking on for a model that does not think by default."""
    monkeypatch.delenv("OPENAI4S_TITLE_MODEL", raising=False)
    service, calls = _service([{"content": "Title"}, {"content": "Title"}])

    service.spawn(
        "f1",
        "message",
        LLMConfig(provider="claude", api_key="k", model="claude-sonnet-4-5"),
        "P",
    )
    service.spawn("f2", "message", LLMConfig(provider="deepseek", api_key="k"), "P")

    assert calls[0]["cfg"].reasoning_effort == ""
    assert calls[1]["cfg"].reasoning_effort == ""
