"""G-98: an image viewed with ``host.view_image`` reaches a model that can see.

``host.view_image(path, crop=...)`` used to render a card for the user only:
the model never received a pixel, and ``crop`` was dropped in the SDK, so the
figure Skills' "crop each panel and look" step looked at nothing. Now an
image an Agent Cell views is attached to that Cell's result as a *reference*
(path + digest + crop), and each provider request turns the reference into
image content in the place its wire allows next to a tool result. A
text-only model keeps today's behaviour and is told so.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest

from openai4s import llm
from openai4s.agent.actions import RUN_CELL_NAME, CodeCell, NativeToolCall
from openai4s.agent.compaction import estimate_context
from openai4s.agent.engine import AgentEngine
from openai4s.agent.events import (
    ActionRouted,
    OutcomeProduced,
    ReplyReceived,
    RunFinished,
)
from openai4s.agent.ledger import RuntimeActionLedger, restore_action_history
from openai4s.agent.models import EngineResult, ExecutionOutcome, ModelReply
from openai4s.agent.runtime import ChatModel, CompactionPolicy, _sendable_messages
from openai4s.config import Config, LLMConfig
from openai4s.llm import images
from openai4s.llm.messages import (
    _anthropic_messages,
    _gemini_contents,
    _openai_messages,
    _responses_input,
)
from openai4s.sdk.host import _Host, decode_args
from openai4s.server.agent_run import WebActionExecutor, WebEventSink
from openai4s.store import Store

Image = pytest.importorskip("PIL.Image")

VISION = LLMConfig(provider="claude", api_key="test-key")
TEXT_ONLY = LLMConfig(provider="stepfun", model="step-3.5-flash", api_key="test-key")


def _png(path: Path, size=(400, 200), colour=(200, 30, 30)) -> Path:
    image = Image.new("RGB", size, colour)
    # A left/right split, so a crop is visible in the decoded pixels.
    for x in range(size[0] // 2, size[0]):
        for y in range(size[1]):
            image.putpixel((x, y), (20, 20, 220))
    image.save(path)
    return path


def _decoded(part: dict):
    return Image.open(io.BytesIO(base64.b64decode(part["data"])))


def _dispatcher(tmp_path: Path, llm_cfg: LLMConfig = VISION):
    from openai4s.host_dispatch import HostDispatcher

    cfg = Config(data_dir=tmp_path / "data", llm=llm_cfg)
    dispatcher = HostDispatcher(cfg=cfg, frame_id="frame-1")
    workspace = dispatcher._workspace()
    _png(workspace / "fig.png")
    return dispatcher


@pytest.fixture(autouse=True)
def _fresh_cache():
    images._CACHE.clear()
    yield
    images._CACHE.clear()


# --- the SDK and the Host service ---------------------------------------------


def test_the_sdk_forwards_crop_to_the_host():
    calls: list = []
    host = _Host(lambda method, args: calls.append(decode_args(args)) or {})

    host.view_image("figure.png", crop=(0, 0, 640, 480))

    assert calls == [[{"path": "figure.png", "crop": [0, 0, 640, 480]}]]


def test_an_agent_cell_view_is_queued_as_a_reference_for_a_vision_model(tmp_path):
    dispatcher = _dispatcher(tmp_path)

    with dispatcher.bind_artifact_receipt_scope():
        result = dispatcher("view_image", [{"path": "fig.png", "crop": [0, 0, 0.5, 1]}])

    assert result["rendered"] is True
    assert result["model_sees"] is True
    [ref] = dispatcher.take_viewed_images()
    assert dispatcher.take_viewed_images() == []
    assert ref["type"] == "image_ref"
    assert ref["name"] == "fig.png"
    assert ref["crop"] == [0, 0, 0.5, 1] and ref["crop_unit"] == "fraction"
    assert len(ref["sha256"]) == 64
    # A reference, never the bytes.
    assert "data" not in ref and len(json.dumps(ref)) < 600


def test_a_text_only_model_is_told_it_cannot_see_the_image(tmp_path):
    dispatcher = _dispatcher(tmp_path, TEXT_ONLY)

    with dispatcher.bind_artifact_receipt_scope():
        result = dispatcher("view_image", [{"path": "fig.png"}])

    assert result["rendered"] is True
    assert result["model_sees"] is False
    assert "does not accept images" in result["note"]
    assert dispatcher.take_viewed_images() == []


def test_only_a_foreground_agent_cell_hands_an_image_to_the_model(tmp_path):
    dispatcher = _dispatcher(tmp_path)

    # No foreground Cell scope: a background kernel or a bare call.
    assert dispatcher("view_image", [{"path": "fig.png"}])["model_sees"] is False
    # A Notebook Cell the user ran is not the model's.
    with dispatcher.bind_artifact_receipt_scope(), dispatcher.bind_cell_origin("user"):
        assert dispatcher("view_image", [{"path": "fig.png"}])["model_sees"] is False
    # Nor is what a Cell asks after its reader left, or a thread between two Cells:
    # the image would come with the result of the Cell that runs now.
    for origin in ("agent", None):
        with dispatcher.bind_artifact_receipt_scope():
            with dispatcher.serving_abandoned_cell(origin):
                viewed = dispatcher("view_image", [{"path": "fig.png"}])
        assert viewed["rendered"] is True and viewed["model_sees"] is False
    assert dispatcher.take_viewed_images() == []


def test_images_per_cell_are_capped(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_MODEL_IMAGES_PER_TURN", "2")
    dispatcher = _dispatcher(tmp_path)

    with dispatcher.bind_artifact_receipt_scope():
        seen = [
            dispatcher("view_image", [{"path": "fig.png"}])["model_sees"]
            for _ in range(3)
        ]

    assert seen == [True, True, False]
    assert len(dispatcher.take_viewed_images()) == 2


@pytest.mark.parametrize(
    "crop", [[0, 0, 1], [0.5, 0, 0.2, 1], ["a", 0, 1, 1], [-1, 0, 1, 1], "0,0,1,1"]
)
def test_a_malformed_crop_is_refused(tmp_path, crop):
    dispatcher = _dispatcher(tmp_path)

    with pytest.raises(ValueError, match="crop"):
        dispatcher("view_image", [{"path": "fig.png", "crop": crop}])


# --- reference to pixels ------------------------------------------------------


def _ref(path: Path, crop=None) -> dict:
    ref, problem = images.make_ref(path, crop=images.normalize_crop(crop))
    assert problem is None
    return ref


def test_the_crop_is_applied_in_fractions_and_in_pixels(tmp_path):
    figure = _png(tmp_path / "fig.png")
    for crop in ([0, 0, 0.5, 1], [200, 0, 400, 200]):
        part, label = images.resolve_ref(_ref(figure, crop))
        decoded = _decoded(part).convert("RGB")
        assert decoded.size == (200, 200)
        assert "crop" in label
    left = _decoded(images.resolve_ref(_ref(figure, [0, 0, 0.5, 1]))[0]).convert("RGB")
    right = _decoded(images.resolve_ref(_ref(figure, [200, 0, 400, 200]))[0])
    assert left.getpixel((10, 10)) == (200, 30, 30)
    assert right.convert("RGB").getpixel((10, 10)) == (20, 20, 220)


def test_a_large_image_is_downscaled(tmp_path):
    big = _png(tmp_path / "big.png", size=(4000, 3000))
    part, _ = images.resolve_ref(_ref(big))
    width, height = _decoded(part).size
    assert max(width, height) <= images.MAX_EDGE_PX
    assert width * height <= images.MAX_PIXELS


def test_a_file_changed_after_viewing_is_not_swapped_in(tmp_path):
    figure = _png(tmp_path / "fig.png")
    ref = _ref(figure)
    _png(figure, colour=(0, 200, 0))

    part, why = images.resolve_ref(ref)

    assert part is None
    assert "changed after it was viewed" in why


def test_without_an_image_library_a_png_is_sent_whole(tmp_path, monkeypatch):
    figure = _png(tmp_path / "fig.png")
    raw = figure.read_bytes()
    monkeypatch.setattr(images, "_image_library", lambda: None)

    part, label = images.resolve_ref(_ref(figure, [0, 0, 0.5, 1]))

    assert base64.b64decode(part["data"]) == raw
    assert "crop needs an image library" in label
    bmp = tmp_path / "fig.bmp"
    bmp.write_bytes(b"BM" + b"\0" * 64)
    ref, problem = images.make_ref(bmp)
    assert ref is None and "no image library" in problem


def test_only_the_newest_images_ride_in_one_request(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_MODEL_IMAGES_IN_CONTEXT", "1")
    figure = _png(tmp_path / "fig.png")
    older = {"role": "user", "content": "first look", "images": [_ref(figure)]}
    newer = {"role": "user", "content": "second look", "images": [_ref(figure)]}

    sent = images.materialize([older, newer], vision=True)

    assert [part["type"] for part in sent[0]["content"]] == ["text", "text"]
    assert "no longer in context" in sent[0]["content"][1]["text"]
    assert [part["type"] for part in sent[1]["content"]] == ["text", "text", "image"]


# --- the four wires -----------------------------------------------------------


def _history(ref: dict) -> list[dict]:
    call = {
        "id": "c1",
        "wire_id": "w1",
        "name": RUN_CELL_NAME,
        "arguments": {"code": "host.view_image('fig.png')"},
        "raw_arguments": '{"code": "host.view_image(\'fig.png\')"}',
    }
    return [
        {"role": "system", "content": "policy"},
        {"role": "user", "content": "plot it"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "wire_id": "w1",
            "name": RUN_CELL_NAME,
            "content": "[Observation] saved",
            "images": [ref],
        },
    ]


def _image_count(value) -> int:
    return json.dumps(value).count("base64")


def test_each_wire_puts_a_tool_result_image_where_it_is_legal(tmp_path):
    sent = images.materialize(_history(_ref(_png(tmp_path / "fig.png"))), vision=True)

    openai = _openai_messages(sent)
    assert (
        openai[-2]["role"] == "tool" and openai[-2]["content"] == "[Observation] saved"
    )
    assert openai[-1]["role"] == "user"
    assert openai[-1]["content"][1]["type"] == "image_url"
    assert openai[-1]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )

    _system, anthropic = _anthropic_messages(sent)
    result = anthropic[-1]["content"][0]
    assert result["type"] == "tool_result"
    assert [block["type"] for block in result["content"]] == ["text", "text", "image"]
    assert result["content"][2]["source"]["type"] == "base64"

    _system, gemini = _gemini_contents(sent)
    assert "functionResponse" in gemini[-2]["parts"][0]
    assert gemini[-1]["role"] == "user"
    assert gemini[-1]["parts"][1]["inline_data"]["mime_type"] == "image/png"

    _instructions, responses = _responses_input(sent)
    assert responses[-2]["type"] == "function_call_output"
    assert responses[-1]["role"] == "user"
    assert responses[-1]["content"][1]["type"] == "input_image"
    assert responses[-1]["content"][1]["image_url"].startswith("data:image/png;base64,")


def test_a_fenced_cell_observation_carries_its_image_on_every_wire(tmp_path):
    ref = _ref(_png(tmp_path / "fig.png"))
    history = [
        {"role": "user", "content": "plot it"},
        {"role": "assistant", "content": "```python\nhost.view_image('fig.png')\n```"},
        {"role": "user", "content": "[Observation] saved", "images": [ref]},
    ]
    sent = images.materialize(history, vision=True)

    assert _image_count(_openai_messages(sent)[-1]) == 1
    assert _image_count(_anthropic_messages(sent)[1][-1]) == 1
    assert _image_count(_gemini_contents(sent)[1][-1]) == 0  # inline_data
    assert "inline_data" in json.dumps(_gemini_contents(sent)[1][-1])
    # Responses used to flatten a user message to its text.
    assert _responses_input(sent)[1][-1]["content"][-1]["type"] == "input_image"


def _install_stream(monkeypatch, events, captured):
    def post_sse(url, payload, headers, timeout, on_event):
        captured.update(payload=payload)
        for event in events:
            on_event(event)

    monkeypatch.setattr(llm.transport, "post_sse", post_sse)


_ANTHROPIC_DONE = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "ok"},
    },
    {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn"},
        "usage": {"output_tokens": 1},
    },
    {"type": "message_stop"},
]


def test_the_model_call_sends_the_image_and_text_only_degrades(tmp_path, monkeypatch):
    history = _history(_ref(_png(tmp_path / "fig.png")))
    captured: dict = {}
    _install_stream(monkeypatch, _ANTHROPIC_DONE, captured)

    sent = []
    ChatModel(VISION, llm.chat, stream=True).complete(history, sent.append)

    blocks = captured["payload"]["messages"][-1]["content"][0]["content"]
    assert blocks[-1]["type"] == "image"

    # Switched to a text-only model: today's behaviour, with a note; no error.
    seen: list = []

    def text_only_chat(messages, cfg, **kwargs):
        seen.append(messages)
        return {"content": "ok", "assistant_message": {"role": "assistant"}}

    ChatModel(TEXT_ONLY, text_only_chat).complete(history, lambda _text: None)
    tool = seen[0][-1]
    assert images.NOT_SHOWN_NOTE in tool["content"]
    assert "images" not in tool and "image_parts" not in tool
    # The history itself still holds the reference for a model that can see.
    assert history[-1]["images"][0]["type"] == "image_ref"


def test_chat_strips_tool_result_images_for_a_text_only_model(monkeypatch):
    captured: dict = {}

    def post_sse(url, payload, headers, timeout, on_event):
        captured.update(payload=payload)
        for event in (
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
        ):
            on_event(event)

    monkeypatch.setattr(llm.transport, "post_sse", post_sse)
    message = {
        "role": "tool",
        "tool_call_id": "c1",
        "content": "result",
        "image_parts": [{"type": "image", "data": "AAAA", "mime": "image/png"}],
    }
    call = {"id": "c1", "name": "run_cell", "arguments": {}, "raw_arguments": "{}"}

    llm.chat(
        [{"role": "assistant", "content": "", "tool_calls": [call]}, message],
        TEXT_ONLY,
        on_delta=lambda _text: None,
    )

    wire = captured["payload"]["messages"]
    assert wire[-1]["role"] == "tool"
    assert images.NOT_SHOWN_NOTE in wire[-1]["content"]
    assert "AAAA" not in json.dumps(wire)


# --- engine, executor, ledger, compaction -------------------------------------


def test_run_cell_answers_with_the_cells_images():
    call = NativeToolCall(
        id="c1", wire_id="w1", name=RUN_CELL_NAME, ordinal=0, raw_arguments="{}"
    )
    ref = {"type": "image_ref", "path": "/x/fig.png", "sha256": "0" * 64}
    outcome = ExecutionOutcome(
        ({"role": "user", "content": "[Observation] ok", "images": [ref]},),
        observation="[Observation] ok",
    )

    answered = AgentEngine._answer_run_cell(outcome, call)

    [result] = answered.history_messages
    assert result["role"] == "tool" and result["images"] == [ref]


def test_a_web_turn_shows_the_viewed_image_to_the_next_model_call(tmp_path):
    dispatcher = _dispatcher(tmp_path)

    def execute_cell(action):
        with dispatcher.bind_artifact_receipt_scope():
            dispatcher("view_image", [{"path": "fig.png", "crop": [0, 0, 0.5, 1]}])
        return {"result": {"stdout": "viewed\n"}, "executed": True}

    seen: list = []

    def chat(messages, cfg, **kwargs):
        seen.append(messages)
        if len(seen) == 1:
            return {
                "content": "```python\nhost.view_image('fig.png', crop=[0, 0, 0.5, 1])\n```"
            }
        return {"content": "The left half is red."}

    sink = WebEventSink(lambda _event: None, "frame-1", [], lambda _usage: None)
    executor = WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=lambda: None,
        execute_cell=execute_cell,
        events=sink,
        prose_nudge="finish",
        explore_nudge="finish",
    )
    engine = AgentEngine(ChatModel(VISION, chat), executor, max_turns=2)

    result = engine.run([{"role": "user", "content": "check the figure"}])

    observation = result.messages[2]
    assert observation["role"] == "user"
    assert observation["images"][0]["type"] == "image_ref"
    last = seen[1][-1]
    assert isinstance(last["content"], list)
    image = next(part for part in last["content"] if part["type"] == "image")
    assert _decoded(image).size == (200, 200)


def test_the_ledger_keeps_the_reference_and_resume_rebuilds_the_image(tmp_path):
    figure = _png(tmp_path / "fig.png")
    ref = _ref(figure)
    store = Store(tmp_path / "ledger.db")
    ledger = RuntimeActionLedger(store, "root-1", "turn-1", provider="claude")
    ledger.append_user({"role": "user", "content": "look at it"})
    call = NativeToolCall(
        id="c1", wire_id="w1", name=RUN_CELL_NAME, ordinal=0, raw_arguments="{}"
    )
    reply = ModelReply(content="", tool_calls=(call,))
    ledger.emit(ReplyReceived(reply, 0))
    ledger.emit(ActionRouted(CodeCell("python", "x", tool_call=call), 0))
    ledger.emit(
        OutcomeProduced(
            ExecutionOutcome(
                (
                    {
                        "role": "tool",
                        "tool_call_id": "c1",
                        "wire_id": "w1",
                        "name": RUN_CELL_NAME,
                        "content": "[Observation] ok",
                        "images": [ref],
                    },
                )
            ),
            0,
        )
    )
    ledger.emit(RunFinished(EngineResult((), None, "max_turns", 1, reply)))

    stored = json.dumps(store.list_action_groups("root-1"), default=str)
    assert ref["sha256"] in stored
    assert "base64" not in stored and '"data"' not in stored

    history = restore_action_history(store, "root-1")
    store.close()
    assert history[-1]["images"] == [ref]
    sent = _sendable_messages(history, VISION)
    assert sent[-1]["image_parts"][-1]["type"] == "image"


def test_context_accounting_counts_viewed_images(tmp_path):
    ref = _ref(_png(tmp_path / "fig.png"))
    plain = {"role": "user", "content": "[Observation] ok"}
    viewed = {**plain, "images": [ref]}

    assert estimate_context([plain]).images == 0
    assert estimate_context([viewed]).images == ref["tokens"]


def test_compaction_drops_old_images_before_summarizing(tmp_path, monkeypatch):
    ref = _ref(_png(tmp_path / "fig.png"))
    messages = [
        {"role": "user", "content": "go"},
        *(
            {"role": "user", "content": f"[Observation] {index}", "images": [ref]}
            for index in range(6)
        ),
    ]

    def no_summary(*_args, **_kwargs):
        raise AssertionError("images must be dropped before any summary call")

    monkeypatch.setattr("openai4s.agent.runtime.compact", no_summary)
    full = estimate_context(messages).total
    cfg = Config(data_dir=tmp_path / "data", llm=VISION)
    cfg.context_window_tokens = int((full - 4 * ref["tokens"]) / 0.75)
    policy = CompactionPolicy(cfg)

    from openai4s.agent.models import RunState

    state = RunState(messages, max_turns=4)
    prepared = policy.prepare(state)

    assert state.metadata["context_images_dropped"] == 5
    kept = [message for message in prepared if message.get("images")]
    assert [image.get("dropped", False) for m in kept for image in m["images"]] == [
        True
    ] * 5 + [False]
    # The ledger-facing history is not rewritten: only this request's copy.
    assert all(not image.get("dropped") for image in messages[1]["images"])


def test_a_real_kernel_cell_shows_its_view_to_the_next_cli_call(monkeypatch, tmp_path):
    """The whole CLI path: a real Python kernel, the Host RPC, the next request."""
    import dataclasses

    import openai4s.agent.loop as loop_mod
    from openai4s.agent import Agent
    from openai4s.config import get_config

    replies = [
        "```python\n"
        "from PIL import Image\n"
        "Image.new('RGB', (64, 32), (255, 0, 0)).save('fig.png')\n"
        "seen = host.view_image('fig.png', crop=[0, 0, 0.5, 1])\n"
        "print('model_sees', seen['model_sees'])\n"
        "```",
        "```python\n"
        "host.submit_output({'looked': True}, ['Looked at the figure'])\n"
        "```",
    ]
    calls: list = []

    def chat(messages, cfg, **kwargs):
        calls.append(messages)
        return {
            "content": replies.pop(0),
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }

    monkeypatch.setattr(loop_mod, "chat", chat)
    monkeypatch.chdir(tmp_path)
    cfg = dataclasses.replace(get_config(), llm=VISION)
    agent = Agent(cfg=cfg, use_skills=False, allow_delegate=False, max_turns=3)

    result = agent.run("look at the figure")

    assert result["stop_reason"] == "submitted"
    observation = calls[1][-1]
    assert observation["role"] == "user"
    texts = [part["text"] for part in observation["content"] if part["type"] == "text"]
    assert "model_sees True" in texts[0]
    image = next(part for part in observation["content"] if part["type"] == "image")
    assert _decoded(image).size == (32, 32)
