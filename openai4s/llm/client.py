"""Provider registry and provider-neutral chat orchestration."""

from __future__ import annotations

from typing import Any

from openai4s.config import LLMConfig

from .capabilities import (
    get_model_capabilities,
    normalize_usage,
    validate_model_request,
)
from .catalog import ARK_PLAN_MODELS
from .images import IMAGE_PARTS_KEY, carries_images, strip_image_parts
from .messages import _is_parts
from .models import LLMError, MissingCredentialError
from .providers import _WIRE_DISPATCH
from .registry import PROVIDERS, provider_spec
from .tooling import _canonical_tool_specs
from .transport import CallState, bind_call_context
from .usage import with_unanswered_sends


def supports_vision(provider: str) -> bool:
    # Resolve through the capability layer so a deployment override is honored;
    # keep provider_spec's historical LLMError for unknown names.
    provider_spec(provider)
    return get_model_capabilities(provider).vision


def supports_vision_for(cfg: LLMConfig) -> bool:
    """Vision for the exact provider+endpoint+model triple a call would use.

    ``supports_vision(provider)`` answers for the provider's *default* model at
    its *default* endpoint, which is not what a configured session sends. A
    session pinned to a text-only model on a vision-capable provider therefore
    passed a caller's pre-flight check and was then refused by ``_guard_vision``
    below -- which does resolve the triple -- turning a graceful text fallback
    into a failed turn. Resolved exactly as ``chat`` resolves it, so the
    pre-flight answer and the guard cannot disagree.
    """
    spec = provider_spec(cfg.provider)
    return get_model_capabilities(
        cfg.provider,
        cfg.model or spec["model"],
        base_url=cfg.base_url or spec["base_url"],
    ).vision


def request_capabilities(cfg: LLMConfig) -> Any:
    """The capability record this exact configuration's next request decides on.

    One named seam for the request decision.  ``model_profiles`` publishes the
    read-only ``effective_capabilities`` projection through
    :func:`openai4s.llm.capabilities.explain_model_capabilities`, which resolves
    through the same function below -- so a badge saying "tools will be sent"
    and a request that omits them cannot both be true.
    """
    spec = provider_spec(cfg.provider)
    return get_model_capabilities(
        cfg.provider,
        cfg.model or spec["model"],
        base_url=cfg.base_url or spec["base_url"],
    )


def credential_missing(cfg: LLMConfig, capabilities: Any = None) -> bool:
    """Whether `chat` would refuse ``cfg`` for want of an API key.

    The one definition of "no model is configured": `chat` raises on it, and
    the composer and `openai4s status` say it before the first message is sent
    instead of after it fails.
    """
    if cfg.api_key:
        return False
    return not (capabilities or request_capabilities(cfg)).local_endpoint


def _guard_vision(provider: str, messages: list[dict], *, capabilities=None) -> None:
    """Raise a clear error if image parts are sent to a text-only provider."""
    capabilities = capabilities or get_model_capabilities(provider)
    if capabilities.vision:
        return
    # A provider whose default model takes images can serve one that does not.
    subject = f"provider {provider!r}"
    if PROVIDERS.get(provider, {}).get("vision"):
        subject = f"model {capabilities.model!r} of {subject}"
    for message in messages:
        if _is_parts(message.get("content")) and any(
            part.get("type") == "image" for part in message["content"]
        ):
            raise LLMError(
                f"{subject} has no vision support; image parts are "
                f"only accepted by: "
                f"{', '.join(name for name in PROVIDERS if PROVIDERS[name]['vision'])}"
            )


def chat(
    messages: list[dict[str, Any]],
    cfg: LLMConfig,
    *,
    max_tokens: int | None = None,
    temperature: float | None = None,
    stop: list[str] | None = None,
    on_delta=None,
    tools: list[Any] | tuple[Any, ...] | None = None,
    tool_choice: Any = None,
    parallel_tool_calls: bool | None = None,
    should_cancel=None,
    post_json,
    post_sse,
    call_state: CallState | None = None,
) -> dict[str, Any]:
    """Route one normalized request through the configured provider adapter."""
    try:
        spec = provider_spec(cfg.provider)
        base = cfg.base_url or spec["base_url"]
        model = cfg.model or spec["model"]
        # The same resolver `explain_model_capabilities` projects, so the tools
        # and streaming this call decides are the ones the UI can explain.
        capabilities = request_capabilities(cfg)
        if credential_missing(cfg, capabilities):
            raise MissingCredentialError(
                f"no API key configured for provider {cfg.provider!r}: set the "
                f"OPENAI4S_{cfg.provider.upper()}_API_KEY (or generic OPENAI4S_LLM_API_KEY) "
                f"environment variable, or add it to a .env file at the repo root. "
                f"See .env.example."
            )
        if not capabilities.vision and any(
            IMAGE_PARTS_KEY in message for message in messages
        ):
            # G-98: images a tool result carries (``host.view_image``) are not
            # the user's request; a text-only model is told they were left out
            # instead of the whole call being refused.
            messages = strip_image_parts(messages)
        _guard_vision(cfg.provider, messages, capabilities=capabilities)
        validate_model_request(
            cfg.provider,
            model,
            base_url=base,
            parallel_tool_calls=bool(parallel_tool_calls),
            vision=any(carries_images(message) for message in messages),
            # `on_delta` is deliberately not passed as `streaming=`. A delta
            # callback means "deliver deltas if this wire can", not "refuse
            # unless you stream": the Web turn always supplies one, so as a
            # hard requirement it made every turn on a blocking wire raise
            # `CapabilityError` before a request was sent. The Gemini adapter
            # accepts the callback and returns the whole reply, which is what
            # the configuration guide says it does.
            max_output_tokens=max_tokens,
        )
        wire = spec["wire"]
        caller = _WIRE_DISPATCH[wire]
        # Local auto-discovery establishes only OpenAI wire compatibility. Until a
        # deployment/model capability override explicitly enables tool calling,
        # keep that request on the Code-as-Action path instead of sending an
        # unsupported schema and failing the whole turn.
        canonical_tools = (
            _canonical_tool_specs(tools) if capabilities.tool_calling else []
        )
        if canonical_tools and not capabilities.strict_tool_schema:
            canonical_tools = [
                {**declaration, "strict": False} for declaration in canonical_tools
            ]
        effective_parallel = parallel_tool_calls
        if canonical_tools and effective_parallel is None:
            effective_parallel = capabilities.parallel_tool_calls
        if not canonical_tools:
            effective_parallel = None
        state = (
            call_state
            or getattr(should_cancel, "call_state", None)
            or CallState.from_config(cfg, should_cancel=should_cancel)
        )
        context = dict(
            provider=cfg.provider, should_cancel=state.should_cancel, call_state=state
        )
        reasoning_sink = getattr(state, "on_reasoning", None)
        if callable(reasoning_sink):
            # G-59: streamed reasoning deltas leave the adapter. Bound only
            # when someone listens, and only where the adapter accepts it, so
            # an injected adapter without the keyword keeps working.
            caller = bind_call_context(caller, on_reasoning=reasoning_sink)
        bound_json = bind_call_context(post_json, **context)
        bound_sse = bind_call_context(post_sse, **context)
        # `responses` is SSE-only; `gemini` has no streaming adapter. The two wires
        # that stream *and* keep a blocking fallback need both transports.
        transport_args = {"post_sse": bound_sse}
        if wire in ("openai", "anthropic"):
            transport_args["post_json"] = bound_json
        elif wire == "gemini":
            transport_args = {"post_json": bound_json}
    except Exception as error:
        error.llm_not_started = True
        raise
    raw_usage = None
    if "post_json" in transport_args:
        send_json = transport_args["post_json"]

        def json_with_evidence(*args, **context):
            nonlocal raw_usage
            body = bind_call_context(send_json, **context)(*args)
            if isinstance(body, dict):
                raw_usage = body.get("usageMetadata" if wire == "gemini" else "usage")
            return body

        transport_args["post_json"] = json_with_evidence
    try:
        reply = caller(
            messages,
            cfg,
            base,
            model,
            max_tokens,
            temperature,
            stop,
            on_delta=on_delta,
            tools=canonical_tools,
            tool_choice=tool_choice,
            parallel_tool_calls=effective_parallel,
            **transport_args,
        )
    except Exception as error:
        # Not started means: no bytes left this process AND nothing came back.
        # The old `state.attempts and not state.sent` reported a failure raised
        # BEFORE the first attempt was counted -- `check_send` finding the total
        # deadline already spent, which `deadline_error` does not flag itself --
        # as *started*. A failed call's usage is attested-but-empty, so that
        # answer becomes two `llm_*_unknown` rows, and `check_quota` refuses the
        # whole window on their mere presence with nothing able to clear them.
        # `not state.sent` alone is the opposite error: an injected transport
        # never sets `sent`, so a reply that demonstrably arrived (it carries
        # counters) would read as free. Observed usage is that evidence.
        evidence = getattr(error, "usage", None)
        observed = evidence if evidence is not None else raw_usage
        error.llm_not_started = getattr(error, "llm_not_started", False) or (
            not state.sent and not observed
        )
        error.usage = _with_model(
            with_unanswered_sends(
                normalize_usage(observed, capabilities.usage_mapping),
                getattr(state, "unanswered_sends", 0),
            ),
            model,
        )
        raise
    # A send that got no byte of an answer and was asked again was a provider
    # call too: the usage says so, and the session meter records it.
    reply["usage"] = _with_model(
        with_unanswered_sends(
            normalize_usage(reply.get("usage"), capabilities.usage_mapping),
            getattr(state, "unanswered_sends", 0),
        ),
        model,
    )
    if getattr(state, "unanswered_sends", 0):
        # Spent: a reply is always metered. The G-53 fallback goes on under
        # this same state with a chat of its own, and its outcome reports
        # only the sends after this reply. A failure keeps them, since the
        # fallback replaces a failure without metering it: they go on to the
        # fallback's outcome instead.
        state.unanswered_sends = 0
    return reply


def _with_model(usage: Any, model: str) -> Any:
    """H-57: which model the counters came from, for a meter that has no config.

    An attribute, not a key: JSON and every counter reader see what they saw.
    """
    try:
        usage.model = str(model or "")
    except AttributeError:
        pass
    return usage
