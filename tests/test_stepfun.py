"""Offline StepFun (Step Plan) provider contracts.

Every wire shape here was observed on `https://api.stepfun.ai/step_plan/v1`
on 2026-11-29: the streamed tool-call fragments, the usage row on every chunk,
the model listing and the error bodies.
"""

from __future__ import annotations

import io
import json
from urllib.error import HTTPError

import pytest

from openai4s import llm
from openai4s.agent.runtime import ChatModel
from openai4s.config import LLMConfig, provider_env_api_key
from openai4s.llm.models import TransportError, llm_error_kind
from openai4s.llm.transport import _error_code
from openai4s.server.endpoint_models import EndpointModelFetcher
from openai4s.server.model_profiles import PROFILE_PROTOCOLS

pytestmark = pytest.mark.stubbed_backend

PLAN_URL = "https://api.stepfun.ai/step_plan/v1"
KEY = "synthetic-stepfun-credential-for-offline-tests"
TOOL = {
    "name": "lookup",
    "description": "Look up a gene.",
    "input_schema": {
        "type": "object",
        "properties": {"gene": {"type": "string"}},
        "required": ["gene"],
    },
}
IMAGE = [
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "what is this?"},
            {"type": "image", "mime": "image/png", "data": "AAAA"},
        ],
    }
]


@pytest.fixture(autouse=True)
def _no_ambient_model_settings(monkeypatch):
    for name in (
        "STEP_API_KEY",
        "STEPFUN_API_KEY",
        "OPENAI4S_STEPFUN_API_KEY",
        "OPENAI4S_STEPFUN_BASE_URL",
        "OPENAI4S_STEPFUN_MODEL",
        "OPENAI4S_LLM_API_KEY",
        "OPENAI4S_LLM_BASE_URL",
        "OPENAI4S_LLM_MODEL",
        "OPENAI4S_LLM_REASONING_EFFORT",
    ):
        monkeypatch.delenv(name, raising=False)


def test_stepfun_defaults_to_the_subscription_channel(monkeypatch):
    # The pay-as-you-go channel (`/v1` on the same host) answers a plan key
    # with 402, so the default endpoint is the one the subscription pays for.
    monkeypatch.setenv("STEP_API_KEY", KEY)
    config = LLMConfig(provider="stepfun")

    assert (config.base_url, config.model) == (PLAN_URL, "step-5-preview")
    assert config.api_key == KEY
    assert llm.provider_spec("stepfun")["wire"] == "openai"
    assert "stepfun" in PROFILE_PROTOCOLS
    assert [p.provider for p in llm.model_presets("stepfun")] == ["stepfun"]


@pytest.mark.parametrize(
    "variable", ["OPENAI4S_STEPFUN_API_KEY", "STEP_API_KEY", "STEPFUN_API_KEY"]
)
def test_each_documented_key_variable_belongs_to_stepfun_alone(monkeypatch, variable):
    monkeypatch.setenv(variable, KEY)

    assert provider_env_api_key("stepfun") == KEY
    assert provider_env_api_key("ark") == provider_env_api_key("chatgpt") == ""


@pytest.mark.parametrize(
    ("model", "context", "vision"),
    [
        ("step-5-preview", 1_000_000, True),
        ("step-5", 1_000_000, True),
        ("step-3.7-flash", 256_000, True),
        ("step-3.5-flash", 256_000, False),
        ("step-3.5-flash-2603", 256_000, False),
    ],
)
def test_each_plan_model_carries_its_own_window_and_vision(model, context, vision):
    capabilities = llm.get_model_capabilities("stepfun", model)

    assert capabilities.context_window_tokens == context
    assert capabilities.vision is vision
    assert capabilities.tool_calling and capabilities.streaming
    config = LLMConfig(provider="stepfun", model=model, api_key=KEY)
    assert llm.supports_vision_for(config) is vision


def test_a_local_server_gets_none_of_a_vendor_models_facts():
    local = llm.get_model_capabilities(
        "stepfun", "step-5-preview", base_url="http://127.0.0.1:8000/v1"
    )

    assert local.context_window_tokens is None
    assert not (local.vision or local.tool_calling or local.cell_tool)


def test_an_image_for_a_text_only_step_model_names_the_model(monkeypatch):
    sent = []
    monkeypatch.setattr(llm, "_post_json", lambda *a, **k: sent.append(a))
    config = LLMConfig(provider="stepfun", model="step-3.5-flash", api_key=KEY)

    with pytest.raises(llm.LLMError, match="model 'step-3.5-flash' of provider"):
        llm.chat(IMAGE, config)
    assert not sent


def _stream(*chunks):
    def post_sse(url, payload, headers, timeout, on_event):
        post_sse.request = (url, payload, headers)
        for chunk in chunks:
            if on_event(chunk):
                return

    return post_sse


def _chunk(delta, finish=None, usage=None):
    choice = {"index": 0, "delta": {"role": "assistant", "content": "", **delta}}
    if finish:
        choice["finish_reason"] = finish
    # StepFun sends a running usage row on every chunk, not only the last.
    return {
        "choices": [choice],
        "usage": usage
        or {"prompt_tokens": 227, "completion_tokens": 1, "total_tokens": 228},
    }


def _fragment(index, call_id, name, arguments):
    return {
        "tool_calls": [
            {
                "index": index,
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        ]
    }


def test_streamed_parallel_calls_and_reasoning_are_reassembled(monkeypatch):
    final = {
        "prompt_tokens": 227,
        "completion_tokens": 43,
        "total_tokens": 270,
        "prompt_tokens_details": {"cached_tokens": 225},
        "completion_tokens_details": {"reasoning_tokens": 0},
    }
    post_sse = _stream(
        _chunk({}),
        # The same text under both names: it is one thought, not two.
        _chunk({"reasoning": "Look", "reasoning_content": "Look"}),
        _chunk({"reasoning": " both up", "reasoning_content": " both up"}),
        _chunk({"content": "Looking."}),
        _chunk(_fragment(0, "call-a", "lookup", "")),
        _chunk(_fragment(0, "call-a", "", '{"gene": "TP53"')),
        _chunk(_fragment(0, "call-a", "", "}")),
        _chunk(_fragment(1, "call-b", "lookup", '{"gene": "BRCA1"}')),
        _chunk({}, "tool_calls", final),
        {"choices": [], "usage": final},
    )
    monkeypatch.setattr(llm, "_post_sse", post_sse)
    deltas = []

    reply = llm.chat(
        [{"role": "user", "content": "look both up"}],
        LLMConfig(provider="stepfun", api_key=KEY),
        tools=[TOOL],
        on_delta=deltas.append,
    )

    url, payload, headers = post_sse.request
    assert url == PLAN_URL + "/chat/completions"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert payload["model"] == "step-5-preview"
    assert payload["max_tokens"] and "max_completion_tokens" not in payload
    assert [(c["wire_id"], c["name"], c["arguments"]) for c in reply["tool_calls"]] == [
        ("call-a", "lookup", {"gene": "TP53"}),
        ("call-b", "lookup", {"gene": "BRCA1"}),
    ]
    assert reply["reasoning"] == "Look both up" and deltas == ["Looking."]
    assert reply["finish_reason"] == "tool_calls"
    assert reply["usage"]["input_tokens"] == 227
    assert reply["usage"]["output_tokens"] == 43
    assert reply["usage"]["cache_read"] == 225


def test_blocking_parallel_calls_that_all_say_index_zero_stay_separate(monkeypatch):
    calls = [
        {
            "index": 0,
            "id": f"call-{gene}",
            "type": "function",
            "function": {"name": "lookup", "arguments": json.dumps({"gene": gene})},
        }
        for gene in ("TP53", "BRCA1")
    ]
    body = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "", "tool_calls": calls},
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    monkeypatch.setattr(llm, "_post_json", lambda *a, **k: body)

    reply = llm.chat(
        [{"role": "user", "content": "look both up"}],
        LLMConfig(provider="stepfun", api_key=KEY),
        tools=[TOOL],
    )

    assert [c["arguments"]["gene"] for c in reply["tool_calls"]] == ["TP53", "BRCA1"]


@pytest.mark.parametrize(
    ("status", "error_type", "kind"),
    [
        (401, "invalid_api_key", "llm_authentication_failed"),
        (402, "quota_exceeded", "llm_quota_exhausted"),
        (404, "model_invalid", "llm_model_unavailable"),
    ],
)
def test_stepfun_errors_tell_the_user_what_to_fix(status, error_type, kind):
    # The body carries `type` and no `code`.
    body = json.dumps({"error": {"message": "refused", "type": error_type}})
    error = TransportError("refused", status=status, error_code=_error_code(body))

    assert llm_error_kind(error) == kind


# ---- a session that switches to a text-only model -------------------------


def _sent(model, messages):
    sent = []

    def chat(history, cfg, **kwargs):
        del cfg, kwargs
        sent.append(history)
        return {"content": "ok", "assistant_message": {"role": "assistant"}}

    config = LLMConfig(provider="stepfun", model=model, api_key=KEY)
    ChatModel(config, chat).complete(messages, lambda text: None)
    return sent[0]


def test_earlier_images_do_not_fail_the_turn_after_a_switch_to_a_text_model():
    # Seen live: a figure annotated under Step 5 Preview, then Step 3.5 Flash.
    # Every later turn of that session failed in the vision guard.
    history = [*IMAGE, {"role": "assistant", "content": "a chart"}]

    first, answer = _sent("step-3.5-flash", history)

    assert first["role"] == "user"
    assert first["content"].startswith("what is this?")
    assert "does not accept images" in first["content"]
    assert answer == history[1]
    # Only this request's copy: the history keeps the image for a model that
    # can see it.
    assert history[0]["content"][1]["data"] == "AAAA"
    assert _sent("step-5-preview", history)[0]["content"] == IMAGE[0]["content"]


# ---- model listing --------------------------------------------------------


class _Opener:
    def __init__(self, answer):
        self.answer = answer
        self.request = None

    def open(self, request, timeout):
        self.request = request
        if isinstance(self.answer, BaseException):
            raise self.answer
        return io.BytesIO(json.dumps(self.answer).encode())


def _listed(entries, preferred="step-5-preview"):
    opener = _Opener({"object": "list", "data": entries})
    result = EndpointModelFetcher(opener=opener).fetch(
        provider="stepfun", base_url=PLAN_URL, api_key=KEY, preferred_model=preferred
    )
    return result, opener.request


def test_the_listing_offers_only_models_that_can_chat():
    # A speech model answers /chat/completions with 404 `model_invalid`.
    result, request = _listed(
        [
            {"id": "step-3.7-flash", "supported_protocols": ["chat", "responses"]},
            {"id": "stepaudio-2.5-tts", "model_type": "语音合成"},
            {"id": "dr-search-api"},
            {"id": "step-messages-only", "supported_protocols": ["messages"]},
            {"id": "step-5-preview", "supported_protocols": ["chat"]},
        ]
    )

    assert result["models"] == ["step-3.7-flash", "step-5-preview"]
    assert result["default_model"] == "step-5-preview"
    assert request.full_url == PLAN_URL + "/models"
    assert request.get_header("Authorization") == f"Bearer {KEY}"


def test_a_listing_that_declares_no_protocols_is_left_whole():
    result, _ = _listed([{"id": "step-a"}, {"id": "step-b"}])

    assert result["models"] == ["step-a", "step-b"]
    assert result["default_model"] == "step-a"


def test_only_stepfuns_listing_is_read_that_way():
    opener = _Opener(
        {"data": [{"id": "a", "supported_protocols": ["chat"]}, {"id": "b"}]}
    )
    result = EndpointModelFetcher(opener=opener).fetch(
        provider="chatgpt", base_url="https://api.example/v1", api_key=KEY
    )

    assert result["models"] == ["a", "b"]


def test_a_refused_key_is_reported_without_echoing_it():
    opener = _Opener(HTTPError(PLAN_URL + "/models", 401, "no", {}, io.BytesIO()))

    with pytest.raises(ValueError, match="rejected the API key") as caught:
        EndpointModelFetcher(opener=opener).fetch(
            provider="stepfun", base_url=PLAN_URL, api_key=KEY
        )
    assert KEY not in str(caught.value)


# ---- run_cell from the first call -----------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "step-5",
        "step-5-preview",
        "step-3.7-flash",
        "step-3.5-flash",
        "step-3.5-flash-2603",
    ],
)
def test_every_plan_model_is_offered_run_cell_from_the_first_call(model):
    config = LLMConfig(provider="stepfun", model=model, api_key=KEY)

    assert ChatModel(config, lambda *a, **k: {}).offers_run_cell is True


@pytest.mark.parametrize(
    "config",
    [
        LLMConfig(provider="deepseek", api_key="k"),
        LLMConfig(provider="claude", api_key="k"),
        LLMConfig(
            provider="stepfun",
            base_url="http://127.0.0.1:8000/v1",
            model="step-3.5-flash",
            api_key="k",
        ),
        None,
    ],
)
def test_no_other_model_is_offered_it_unasked(config):
    assert ChatModel(config, lambda *a, **k: {}).offers_run_cell is False
