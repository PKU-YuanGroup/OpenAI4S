"""G-33: a session title is made even when the model is a reasoning model.

The title call had 64 output tokens and no retry. A reasoning model spent
them thinking, stopped on `length` with no text, and the session stayed named
by the first 80 characters of its prompt for good.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.titles import (
    TITLE_MAX_TOKENS,
    TITLE_MODEL_ENV,
    TITLE_MODEL_SETTING,
    SessionTitleService,
    heuristic_title,
)
from openai4s.store import get_store

pytestmark = pytest.mark.stubbed_backend

_LONG_ZH = (
    "请帮我分析这个高通量细胞活力筛选数据，找出异常孔并给出质量控制报告。"
    "附件是三块384孔板的读数，每块板的第一列和最后一列是对照。"
)


class _Store:
    def __init__(self, frame: dict | None, settings: dict | None = None) -> None:
        self.frame = frame
        self.settings = settings or {}

    def get_frame(self, frame_id):
        return dict(self.frame) if self.frame is not None else None

    def update_frame(self, frame_id, **fields):
        self.frame.update(fields)

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)


def _immediate(*, target, name, daemon):
    return SimpleNamespace(start=target)


def _service(store, replies):
    calls = []
    broadcasts = []

    def chat_call(messages, cfg, **kwargs):
        calls.append({"cfg": cfg, **kwargs})
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    service = SessionTitleService(
        store=store,
        broadcast=lambda fid, event: broadcasts.append(event),
        chat_call=chat_call,
        thread_factory=_immediate,
    )
    return service, calls, broadcasts


_THOUGHT_ONLY = {"content": "", "finish_reason": "length"}


def test_a_reasoning_reply_stopped_on_length_is_asked_again_with_more_room():
    placeholder = _LONG_ZH[:80]
    store = _Store({"name": None, "task_summary": placeholder})
    service, calls, broadcasts = _service(
        store, [dict(_THOUGHT_ONLY), {"content": "细胞活力筛选质控"}]
    )

    service.spawn("f1", _LONG_ZH, LLMConfig(provider="deepseek"), placeholder)

    assert store.frame["task_summary"] == "细胞活力筛选质控"
    assert broadcasts[-1]["status"] == "titled"
    assert len(calls) == 2
    assert calls[0]["max_tokens"] >= 512
    assert calls[1]["max_tokens"] > calls[0]["max_tokens"]


def test_two_unusable_replies_leave_a_short_title_not_the_prompt_slice():
    placeholder = _LONG_ZH[:80]
    store = _Store({"name": None, "task_summary": placeholder})
    service, calls, broadcasts = _service(
        store, [dict(_THOUGHT_ONLY), dict(_THOUGHT_ONLY)]
    )

    service.spawn("f1", _LONG_ZH, LLMConfig(provider="deepseek"), placeholder)

    title = store.frame["task_summary"]
    assert title != placeholder
    assert title.startswith("请帮我分析这个高通量细胞活力")
    assert len(title) <= 21
    assert broadcasts == [
        {
            "type": "frame_update",
            "frame_id": "f1",
            "status": "titled",
            "task_summary": title,
        }
    ]


def test_a_provider_error_also_falls_back():
    placeholder = "Compare the growth curves of the three strains under heat shock and"
    store = _Store({"name": None, "task_summary": placeholder})
    service, _calls, _broadcasts = _service(store, [RuntimeError("offline")])

    service.spawn(
        "f1",
        "Compare the growth curves of the three strains under heat shock and "
        "tell me which one recovers first. Data attached.",
        LLMConfig(provider="deepseek"),
        placeholder,
    )

    assert (
        store.frame["task_summary"] == "Compare the growth curves of the three strains…"
    )


def test_a_fallback_title_is_asked_again_once_after_a_completed_turn():
    placeholder = _LONG_ZH[:80]
    store = _Store({"name": None, "task_summary": placeholder})
    replies = [dict(_THOUGHT_ONLY), dict(_THOUGHT_ONLY), {"content": "细胞活力质控"}]
    service, calls, _broadcasts = _service(store, replies)
    cfg = LLMConfig(provider="deepseek")

    service.spawn("f1", _LONG_ZH, cfg, placeholder)
    assert store.frame["task_summary"] != "细胞活力质控"

    service.regenerate_after_turn("f1", lambda: cfg)
    assert store.frame["task_summary"] == "细胞活力质控"
    assert len(calls) == 3

    # Once only: a later turn does not ask again.
    service.regenerate_after_turn("f1", lambda: cfg)
    assert len(calls) == 3


def test_regeneration_never_overwrites_a_rename_or_a_model_title():
    placeholder = _LONG_ZH[:80]
    store = _Store({"name": None, "task_summary": placeholder})
    service, calls, _broadcasts = _service(
        store, [dict(_THOUGHT_ONLY), dict(_THOUGHT_ONLY), {"content": "Late"}]
    )
    cfg = LLMConfig(provider="deepseek")
    service.spawn("f1", _LONG_ZH, cfg, placeholder)
    store.frame["name"] = "My own name"

    service.regenerate_after_turn("f1", cfg)

    assert store.frame["task_summary"] != "Late"

    titled = _Store({"name": None, "task_summary": "Placeholder"})
    service, calls, _broadcasts = _service(titled, [{"content": "Model title"}])
    service.spawn("f2", "message", cfg, "Placeholder")
    service.regenerate_after_turn("f2", cfg)
    assert titled.frame["task_summary"] == "Model title"
    assert len(calls) == 1


def test_a_title_model_setting_names_the_model_on_the_same_destination(monkeypatch):
    monkeypatch.delenv(TITLE_MODEL_ENV, raising=False)
    cfg = LLMConfig(provider="deepseek", api_key="session-key", model="big-model")
    store = _Store(
        {"name": None, "task_summary": "Placeholder"},
        {TITLE_MODEL_SETTING: "small-model"},
    )
    service, calls, _broadcasts = _service(store, [{"content": "Title"}])

    service.spawn("f1", "message", cfg, "Placeholder")

    used = calls[0]["cfg"]
    assert used.model == "small-model"
    assert used.provider == cfg.provider
    assert used.base_url == cfg.base_url
    assert used.api_key == "session-key"
    assert cfg.model == "big-model"

    monkeypatch.setenv(TITLE_MODEL_ENV, "env-model")
    service, calls, _broadcasts = _service(
        _Store({"name": None, "task_summary": "P"}), [{"content": "T"}]
    )
    service.spawn("f2", "message", cfg, "P")
    assert calls[0]["cfg"].model == "env-model"
    assert calls[0]["max_tokens"] == TITLE_MAX_TOKENS


@pytest.mark.parametrize(
    "text, title",
    [
        (_LONG_ZH, "请帮我分析这个高通量细胞活力筛选数据"),
        ("分析这个数据", "分析这个数据"),
        ("Plot the data.", "Plot the data"),
        ("# Task\nFit a model to x.csv", "Task"),
        (
            "Please look at the attached file and summarise every column for me",
            "Please look at the attached file and summarise…",
        ),
        ("   ", ""),
    ],
)
def test_heuristic_title_is_the_first_sentence_cut_short(text, title):
    assert heuristic_title(text) == title


def _cfg(tmp_path):
    return Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=3,
    )


class _Hub:
    def __init__(self):
        self.events = []

    def emitter(self, root_frame_id):
        return lambda event: self.events.append(event)

    def broadcast(self, root_frame_id, event):
        self.events.append(event)


def test_the_gateway_asks_again_when_a_turn_completes(monkeypatch, tmp_path):
    """The wiring: a completed turn gives a fallback-titled session its one
    more try, through the gateway's own title service."""
    cfg = _cfg(tmp_path)
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    replies = [dict(_THOUGHT_ONLY), dict(_THOUGHT_ONLY), {"content": "细胞活力质控"}]
    title_calls = []

    def fake_chat(messages, llm_cfg, **kwargs):
        title_calls.append(kwargs.get("max_tokens"))
        return replies.pop(0)

    def fake_ensure(st):
        st.dispatcher = SimpleNamespace(last_output=None)
        st.messages = [{"role": "system", "content": "sys"}]
        st.booted = True

    def finish(st, emit, visible):
        st.dispatcher.last_output = {"output": {"summary": "完成。"}}
        st.last_model_prose = ""
        return "submitted"

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_ensure_runtime", fake_ensure)
    monkeypatch.setattr(runner, "_loop", finish)
    runner.titles._thread_factory = _immediate

    result = runner.run_message(fid, "default", _LONG_ZH)

    assert result["status"] == "completed"
    assert store.get_frame(fid)["task_summary"] == "细胞活力质控"
    assert len(title_calls) == 3


def test_a_chinese_request_that_names_methods_in_latin_letters_gets_a_short_title():
    """The fallback counted letters, called this sentence English and kept the
    first 60 characters of the prompt as its "8 words"."""
    from openai4s.server.titles import heuristic_title

    text = (
        "做一个小型模拟研究：比较 Bonferroni、Benjamini–Hochberg、Benjamini–Yekutieli "
        "三种多重检验校正，在三种检验统计量相关结构下的 FDR 控制与检出力。"
    )
    assert heuristic_title(text) == "做一个小型模拟研究"
    # An English sentence with one CJK name in it stays on the word rule.
    assert heuristic_title("Compare the 北京 and Shanghai cohorts by age.") == (
        "Compare the 北京 and Shanghai cohorts by age"
    )
