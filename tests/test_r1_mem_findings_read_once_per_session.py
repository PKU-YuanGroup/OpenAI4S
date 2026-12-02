"""R1-MEM-26: a session's capture reads each of the task's findings once.

H-49 hands the capture a turn's limitations even when the person said
nothing (a harness-composed turn). Automatic review is on by default, and a
review follow-up's completion repeats the turn's limitations: measured
through the real gateway and meter, the follow-up spent a second capture
call (about 2,400 input characters) on two lines the extractor had read one
turn earlier in the same session. A plan's steps did the same. A line this
session's capture has read is no longer read again; a new line is, alone,
and the same line in another session still is (it is that session's
evidence). A call that failed leaves its lines for the next turn.
"""

from __future__ import annotations

import json
import time

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.server import gateway as gateway_mod

DAY = 86_400_000

MISSING = "DESeq2 is not installed in this R environment; used edgeR instead."
BLOCKED = "The GEO download was blocked by the network policy; used the local copy."
NEW = "The cluster's scratch space is wiped every 14 days."
TYPED = "Run the differential expression on the counts table for the fin samples."


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Now:
    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        self._target()


def _usage(inp, out):
    counters = {"input_tokens": inp, "output_tokens": out}
    return UsageMetrics(counters, usage_evidence(counters, counters))


class _Extractor:
    def __init__(self):
        self.calls: list[str] = []
        self.fail_next = False

    def __call__(self, messages, llm_cfg, **kwargs):
        if self.fail_next:
            self.fail_next = False
            raise TimeoutError("extractor timed out")
        self.calls.append(messages[1]["content"])
        return {
            "content": "[]",
            "usage": _usage(sum(len(m["content"]) for m in messages), 2),
        }


def _finalize(limitations):
    arguments = {
        "summary": "Done.",
        "completion_bullets": ["Answered the request"],
        "limitations": limitations,
    }
    call = {
        "id": "finalize-0",
        "wire_id": "finalize-0",
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
    }


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


@pytest.fixture
def lab(monkeypatch, tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    extractor = _Extractor()
    runner.memory_capture._chat_call = extractor
    runner.memory_capture._thread_factory = _Now
    replies: list = []
    monkeypatch.setattr(
        gateway_mod, "chat", lambda messages, cfg, **kwargs: replies.pop(0)
    )

    def session():
        frame_id = runner.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        runner.store.update_frame(frame_id, name="Existing session")
        return frame_id

    def turn(frame_id, limitations, text=TYPED, origin=None):
        replies[:] = [_finalize(limitations)]
        before = len(extractor.calls)
        status = runner.run_message(frame_id, "default", text, origin=origin)
        assert status["status"] == "completed"
        return extractor.calls[before:]

    yield runner, extractor, session, turn
    runner.store.close()


def _memory_calls(store):
    now = int(time.time() * 1000)
    data = store.governance.personal_usage(since_ms=now - DAY, until_ms=now + 1000)
    row = {r["purpose"]: r for r in data["purposes"]}.get("memory") or {}
    return row.get("calls", 0)


@pytest.mark.stubbed_backend
def test_a_review_follow_up_repeating_the_limitations_spends_nothing(lab):
    runner, _extractor, session, turn = lab
    frame_id = session()

    (first,) = turn(frame_id, [MISSING, BLOCKED])
    assert MISSING in first and BLOCKED in first
    assert _memory_calls(runner.store) == 1

    follow = turn(frame_id, [MISSING, BLOCKED], text="", origin="review_followup")
    assert follow == []
    assert _memory_calls(runner.store) == 1


@pytest.mark.stubbed_backend
def test_only_what_is_new_to_the_session_is_read(lab):
    runner, _extractor, session, turn = lab
    frame_id = session()
    turn(frame_id, [MISSING, BLOCKED])

    # Reworded only in spacing and case: the same line.
    (step,) = turn(
        frame_id,
        [MISSING.upper().replace(" ", "  "), NEW],
        text="",
        origin="plan_execution",
    )
    assert NEW in step
    assert MISSING not in step and MISSING.upper() not in step
    assert BLOCKED not in step


@pytest.mark.stubbed_backend
def test_another_session_still_reads_the_same_line(lab):
    runner, _extractor, session, turn = lab
    turn(session(), [MISSING])
    (other,) = turn(session(), [MISSING])
    assert MISSING in other
    assert _memory_calls(runner.store) == 2


@pytest.mark.stubbed_backend
def test_a_line_whose_call_failed_is_read_on_the_next_turn(lab):
    runner, extractor, session, turn = lab
    frame_id = session()
    extractor.fail_next = True
    assert turn(frame_id, [BLOCKED]) == []

    (again,) = turn(frame_id, [BLOCKED], text="", origin="review_followup")
    assert BLOCKED in again


def test_the_record_is_bounded(monkeypatch):
    from openai4s.server import memory_capture

    monkeypatch.setattr(memory_capture, "MAX_SESSIONS_READ", 3)
    service = memory_capture.MemoryAutoCapture(store=lambda: None)
    for index in range(5):
        service._mark_read(f"s{index}", [MISSING])
    assert list(service._read) == ["s2", "s3", "s4"]
    # The session read most recently stays, whenever it began.
    service._mark_read("s2", [NEW])
    service._mark_read("s5", [NEW])
    assert list(service._read) == ["s4", "s2", "s5"]
    assert service._unread("s0", f"- {MISSING}") == [f"- {MISSING}"]
