"""G-61: the agent can ask the user structured questions before it acts.

There was no tool for asking at all, so plan mode chose rho = -0.2 and
blocks of 5 itself, although with m = 1000 an equicorrelation cannot go
below -1/(m-1) and the construction had to be chosen. ``ask_user`` puts up
to four questions with two to four options each; the turn pauses like an
approval and resumes with the answers; anyone who cannot answer -- the CLI,
an unattended run, a sub-agent -- gets "the agent decides" at once; answers
stay editable while the plan is a draft and the approved plan's seed quotes
them as left.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from openai4s.agent.actions import NativeToolBatch, NativeToolCall
from openai4s.config import Config, LLMConfig
from openai4s.host.questions import QuestionService, validated_answers
from openai4s.host_dispatch import HostDispatcher, _step_begin
from openai4s.permissions import broker
from openai4s.questions import AGENT_DECIDES, ANSWERED, QuestionBroker
from openai4s.server import question_routes
from openai4s.server.agent_run import _only_questions
from openai4s.server.errors import GatewayError
from openai4s.server.plans import PlanService, plan_draft_supplement
from openai4s.store import Store
from openai4s.tools.ask_user import AskUserTool, normalize_questions

pytestmark = pytest.mark.stubbed_backend

_SPEC = {
    "questions": [
        {
            "header": "Negative corr",
            "question": "How should negative correlation be built for m = 1000?",
            "options": [
                {
                    "label": "Block design",
                    "description": "rho = -0.2 inside blocks of 5",
                    "pros": "Valid for any m",
                    "cons": "Weaker dependence overall",
                    "recommended": True,
                },
                {"label": "Global equicorrelation", "cons": "rho >= -1/(m-1)"},
            ],
        },
        {
            "question": "How many replicates?",
            "options": [{"label": "500"}, {"label": "2000"}],
        },
    ]
}


def test_the_tool_schema_and_its_limits():
    tool = AskUserTool()
    assert tool.validation_error(_SPEC) is None
    too_many = {"questions": [_SPEC["questions"][1]] * 5}
    assert tool.validation_error(too_many) is not None
    one_option = {"questions": [{"question": "x", "options": [{"label": "a"}]}]}
    assert tool.validation_error(one_option) is not None
    two_recommended = {
        "questions": [
            {
                "question": "x",
                "options": [
                    {"label": "a", "recommended": True},
                    {"label": "b", "recommended": True},
                ],
            }
        ]
    }
    assert "at most one" in (tool.validation_error(two_recommended) or "")
    questions = normalize_questions(_SPEC)
    assert [q["id"] for q in questions] == ["q1", "q2"]
    assert questions[0]["options"][0]["recommended"] is True
    assert questions[0]["options"][1]["recommended"] is False


def _service(channel, *, delegated=False, in_cell=False, timeout=5.0, broker=None):
    return QuestionService(
        channel=lambda: channel,
        delegated=lambda: delegated,
        in_cell=lambda: in_cell,
        broker=broker or QuestionBroker(),
        timeout=timeout,
    )


def test_nobody_to_ask_means_the_agent_decides_at_once():
    started = time.monotonic()
    result = _service(None).ask(_SPEC)
    assert time.monotonic() - started < 1.0
    assert result["status"] == AGENT_DECIDES
    assert all(answer["decided_by"] == "agent" for answer in result["answers"])
    assert "left this to you" in result["content"]
    assert "'Block design'" in result["content"]  # the recommended option

    child = _service(("root", lambda _e: None, None), delegated=True).ask(_SPEC)
    assert child["status"] == AGENT_DECIDES and "sub-agent" in child["reason"]

    refused = _service(("root", lambda _e: None, None), in_cell=True).ask(_SPEC)
    assert "cannot be called from inside a cell" in refused["error"]


def test_an_attended_question_pauses_until_answered():
    questions_broker = QuestionBroker()
    events: list[dict] = []
    result: dict = {}

    def ask():
        result.update(
            _service(
                ("root-1", events.append, threading.Event()), broker=questions_broker
            ).ask(_SPEC)
        )

    worker = threading.Thread(target=ask)
    worker.start()
    deadline = time.monotonic() + 10
    while not questions_broker.pending_events("root-1") and time.monotonic() < deadline:
        time.sleep(0.01)
    pending = questions_broker.pending_events("root-1")
    assert pending and pending[0]["type"] == "question_request"
    question_id = pending[0]["question_id"]
    assert worker.is_alive()  # paused, like an approval

    assert questions_broker.answer(
        "root-1",
        question_id,
        validated_answers(
            pending[0]["questions"],
            [{"id": "q1", "choice": "Block design", "text": "keep blocks of 5"}],
        ),
    )
    worker.join(10)
    assert result["status"] == ANSWERED
    first, second = result["answers"]
    assert (first["choice"], first["text"], first["decided_by"]) == (
        "Block design",
        "keep blocks of 5",
        "user",
    )
    assert second["decided_by"] == "agent"
    assert "the user chose: Block design (keep blocks of 5)" in result["content"]
    assert events[-1]["type"] == "question_resolved"
    assert not questions_broker.is_pending("root-1")


def test_a_stopped_or_unanswered_question_does_not_hang():
    stop = threading.Event()
    stop.set()
    stopped = _service(("root", lambda _e: None, stop)).ask(_SPEC)
    # R1-RUN-7: Stop leaves it unanswered; nobody decided.
    assert stopped["status"] == "cancelled" and "stopped" in stopped["reason"]

    started = time.monotonic()
    late = _service(("root", lambda _e: None, threading.Event()), timeout=0.2).ask(
        _SPEC
    )
    assert time.monotonic() - started < 5
    assert late["status"] == AGENT_DECIDES and "no answer" in late["reason"]


def test_answers_must_fit_their_questions():
    questions = normalize_questions(_SPEC)
    assert validated_answers(questions, [{"id": "q9", "choice": "x"}]) is None
    assert validated_answers(questions, [{"id": "q1", "choice": "Not offered"}]) is None
    assert validated_answers(questions, "nope") is None
    ok = validated_answers(questions, [{"id": "q2", "text": "1000, to halve the SE"}])
    assert ok is not None and ok[0]["decided_by"] == "user"


def test_the_cli_dispatcher_answers_at_once_and_a_cell_is_refused(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    dispatcher = HostDispatcher(cfg=cfg, frame_id=None)
    steps: list[dict] = []
    dispatcher.on_step = steps.append
    result = dispatcher("ask_user", [_SPEC])
    assert result["status"] == AGENT_DECIDES
    begin = next(step for step in steps if step["phase"] == "begin")
    assert begin["kind"] == "question"
    assert begin["input"]["questions"][0]["header"] == "Negative corr"
    end = next(step for step in steps if step["phase"] == "end")
    assert end["output"]["answers"][0]["decided_by"] == "agent"

    with dispatcher.bind_bash_generation("gen-1"):
        refused = dispatcher._m_ask_user(_SPEC)
    assert "cannot be called from inside a cell" in refused["error"]

    kind, title, _view = _step_begin("ask_user", [_SPEC])
    assert (kind, title) == ("question", "Asking you 2 questions")


def test_a_plan_turn_runs_ask_user_and_captures_anything_else():
    def call(call_id, name, arguments):
        return NativeToolCall(
            id=call_id,
            wire_id=call_id,
            name=name,
            ordinal=0,
            raw_arguments="{}",
            arguments=arguments,
        )

    ask = call("c1", "ask_user", _SPEC)
    other = call("c2", "web_search", {"query": "x"})
    assert _only_questions(NativeToolBatch((ask,)))
    assert not _only_questions(NativeToolBatch((ask, other)))
    assert not _only_questions(None)
    assert "ask_user" in plan_draft_supplement("[Plan Mode] x\n\nTask: y")


def _route_self(body):
    return SimpleNamespace(_body=lambda: body, _json=lambda payload, *a: payload)


def test_answers_are_editable_while_the_plan_is_a_draft(tmp_path):
    store = Store(tmp_path / "q.db")
    root = store.new_frame(project_id="default", status="ready")
    store.add_message(
        root_frame_id=root, frame_id=root, role="user", content="Plan an FDR study."
    )
    questions = normalize_questions(_SPEC)
    store.add_step(
        step_id="s-q1",
        frame_id=root,
        kind="question",
        title="Asking you 2 questions",
        input={"questions": questions},
    )
    store.update_step(
        "s-q1",
        status="done",
        output={"status": AGENT_DECIDES, "answers": validated_answers(questions, [])},
    )
    plan = store.create_plan(
        frame_id=root,
        title="FDR",
        rationale="",
        confidence="high",
        steps=[{"id": "s1", "title": "Simulate"}],
        status="draft",
    )

    edited = question_routes.edit(
        store, root, "s-q1", [{"id": "q1", "choice": "Global equicorrelation"}]
    )
    assert edited["answers"][0]["decided_by"] == "user"
    service = PlanService(
        store=store, emitter_for=lambda _f: (lambda _e: None), run_message=None  # type: ignore[arg-type]
    )
    seed = service.execution_seed(store.get_plan(plan["plan_id"]))
    assert "My final answers to your planning questions" in seed
    assert "the user chose: Global equicorrelation" in seed

    store.update_plan(plan["plan_id"], status="executing")
    with pytest.raises(GatewayError) as refused:
        question_routes.edit(store, root, "s-q1", [{"id": "q1", "choice": "500"}])
    assert (refused.value.code, refused.value.error_code) == (409, "plan_not_draft")
    with pytest.raises(GatewayError) as missing:
        question_routes.answer(store, root, "q-none", [])
    assert (missing.value.code, missing.value.error_code) == (
        404,
        "question_not_waiting",
    )
    store.close()


def test_the_permission_broker_names_an_attended_channel(tmp_path):
    store = Store(tmp_path / "chan.db")
    root = store.new_frame(project_id="default", status="ready")
    assert broker().attended_channel(store=store, frame_id=root) is None
    events: list[dict] = []
    broker().register_channel(root, events.append, store=store)
    try:
        channel = broker().attended_channel(store=store, frame_id=root)
        assert channel is not None and channel[0] == root
    finally:
        broker().unregister_channel(root)
    store.close()


def test_a_web_plan_turn_asks_first_then_drafts(monkeypatch, tmp_path):
    """The plan turn runs `ask_user`, reads the answers, and drafts the plan."""
    import openai4s.server.gateway as gateway_mod
    from tests.test_gateway_engine import (
        _native_call,
        _native_reply,
        _prepare_message_runner,
    )

    dispatched: list[str] = []

    class AskingDispatcher:
        last_output = None

        def __call__(self, method, args):
            dispatched.append(method)
            assert method == "ask_user", method
            return QuestionService(
                channel=lambda: None,
                delegated=lambda: False,
                in_cell=lambda: False,
            ).ask(args[0])

    runner, hub, frame_id = _prepare_message_runner(
        monkeypatch, tmp_path, AskingDispatcher()
    )
    ask, ask_message = _native_reply(
        "Two choices decide the result.", [_native_call("q-call", "ask_user", _SPEC)]
    )
    plan_reply = {
        "content": (
            "Plan.\n```json\n"
            '{"title":"FDR","rationale":"r","confidence":"high","steps":'
            '[{"id":"s1","title":"Simulate","deliverables":["sim.csv"]}]}\n```'
        ),
        "usage": {},
    }
    replies = [ask, plan_reply]
    seen: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta
        assert [tool.name for tool in kwargs["tools"]] == ["ask_user"]
        seen.append([dict(message) for message in messages])
        return replies.pop(0)

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    result = runner.run_message(frame_id, "default", "Plan an FDR study", plan=True)

    assert result["status"] == "completed"
    assert dispatched == ["ask_user"]
    # The second model call read the answers before drafting.
    answered = [m for m in seen[1] if m.get("role") == "tool"]
    assert answered and "left this to you" in answered[-1]["content"]
    plan = runner.store.get_plan_by_frame(frame_id)
    assert plan is not None and plan["status"] == "draft"
    assert plan["steps"][0]["title"] == "Simulate"
    assert ask_message["tool_calls"][0]["name"] == "ask_user"
