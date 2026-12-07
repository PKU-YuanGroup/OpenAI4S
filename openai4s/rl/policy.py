"""Provider-neutral behavior-policy adapter for external rollout samplers."""

from __future__ import annotations

import asyncio
import inspect
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence, cast

from openai4s.agent.models import Message, ModelReply


class PolicyProvider(Protocol):
    """External sampler contract owned by the trainer or model service."""

    def generate(
        self,
        observation: tuple[Message, ...],
        *,
        tools: Sequence[Mapping[str, object]] = (),
        config: Mapping[str, object],
    ) -> (
        ModelReply | Mapping[str, object] | Awaitable[ModelReply | Mapping[str, object]]
    ): ...


@dataclass(frozen=True)
class PolicyAdapter:
    """Normalize one provider response without inventing behavior telemetry."""

    provider: PolicyProvider
    policy_name: str
    policy_version: str
    config: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text("policy_name", self.policy_name)
        _text("policy_version", self.policy_version)
        if not isinstance(self.config, Mapping):
            raise TypeError("policy config must be a mapping")
        object.__setattr__(self, "config", dict(self.config))
        # A provider this adapter cannot call is refused here, not mid-rollout.
        _bind_generate(getattr(self.provider, "generate", None))

    def sample(
        self,
        observation: tuple[Message, ...],
        *,
        tools: Sequence[Mapping[str, object]] = (),
    ) -> ModelReply:
        detached_tools = tuple(deepcopy(dict(tool)) for tool in tools)
        raw = _generate(
            self.provider,
            observation,
            detached_tools,
            self.config,
        )
        if inspect.isawaitable(raw):
            close = getattr(raw, "close", None)
            if callable(close):
                close()
            raise TypeError(
                "policy provider returned an awaitable; use PolicyAdapter.sample_async()"
            )
        reply = _normalize_reply(raw)
        return self._decorate(reply)

    async def sample_async(
        self,
        observation: tuple[Message, ...],
        *,
        tools: Sequence[Mapping[str, object]] = (),
    ) -> ModelReply:
        """Sample from a sync or async provider without changing join keys.

        Async rollout workers may use a provider backed by an inference server
        while local tests and small trainers keep a synchronous ``generate``.
        A provider that returns an awaitable is only awaited here; the Engine
        still owns the subsequent action execution and ledger writes.
        """

        detached_tools = tuple(deepcopy(dict(tool)) for tool in tools)
        if inspect.iscoroutinefunction(getattr(self.provider, "generate", None)):
            raw = _generate(self.provider, observation, detached_tools, self.config)
            raw = await raw if inspect.isawaitable(raw) else raw
        else:
            raw = await asyncio.to_thread(
                _generate, self.provider, observation, detached_tools, self.config
            )
            if inspect.isawaitable(raw):
                raw = await raw
        return self._decorate(_normalize_reply(raw))

    def _decorate(self, reply: ModelReply) -> ModelReply:
        extra = dict(reply.extra)
        # The adapter is the authority for these join keys. A provider reply
        # cannot relabel itself after it has been admitted by the caller.
        extra["policy_name"] = self.policy_name
        extra["policy_version"] = self.policy_version
        extra["sampling_config"] = dict(self.config)
        # This flag describes evidence actually returned by the behavior
        # provider. A missing logprob stays missing; no second model is called
        # to estimate it after execution.
        extra.setdefault(
            "behavior_logprobs_available",
            reply.extra.get("action_logprob") is not None
            or reply.extra.get("token_logprobs") is not None,
        )
        return replace(reply, extra=extra)


def _text(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _reply_mapping(value: Mapping[str, object]) -> Mapping[str, object]:
    """Accept common trainer names while keeping ModelReply provider-neutral."""

    normalized = dict(value)
    if "content" not in normalized and isinstance(normalized.get("text"), str):
        normalized["content"] = normalized["text"]
    if "token_logprobs" not in normalized and "logprobs" in normalized:
        normalized["token_logprobs"] = normalized["logprobs"]
    return normalized


def _normalize_reply(value: ModelReply | Mapping[str, object]) -> ModelReply:
    if isinstance(value, ModelReply):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("policy provider must return ModelReply or a mapping")
    return ModelReply.from_mapping(_reply_mapping(value))


#: How ``generate`` is called: by position, each slot's value (``"tools"`` or
#: ``"config"``) or, for a positional-only slot it cannot skip, ``(default,)``;
#: by keyword, ``(parameter, value)`` pairs. The observation always comes first.
_Binding = tuple[tuple[Any, ...], tuple[tuple[str, str], ...]]
_POSITIONAL = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
)
_VARIADIC = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


def _bind_generate(generate: Any) -> _Binding | None:
    """Bind the tools and the config to the parameters that name them.

    ``tools`` takes the parameter named ``tools``; the config takes ``config``
    (else ``sampling_config``), else ``**kwargs``, else -- an older adapter's
    unnamed ``settings``/``options`` slot -- the first other positional
    parameter. A provider with neither gets neither, so a one-argument
    provider stays one. Each value is passed by keyword where the parameter
    allows it, so it never lands in another slot by position. ``None`` when
    the signature cannot be read (the observation alone is passed); a
    signature that leaves a required parameter unfilled is refused.
    """
    if not callable(generate):
        raise TypeError("policy provider must have a callable generate()")
    try:
        parameters = list(inspect.signature(generate).parameters.values())
    except (TypeError, ValueError):
        return None
    if not parameters or parameters[0].kind not in (
        *_POSITIONAL,
        inspect.Parameter.VAR_POSITIONAL,
    ):
        raise TypeError("policy provider generate() must take the observation first")
    var_keyword = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
    slots = [p for p in parameters[1:] if p.kind not in _VARIADIC]
    names = [p.name for p in slots]
    assigned: dict[str, str] = {"tools": "tools"} if "tools" in names else {}
    config: str | None = next(
        (name for name in ("config", "sampling_config") if name in names), None
    )
    if config is None and not var_keyword:
        config = next(
            (p.name for p in slots if p.kind in _POSITIONAL and p.name not in assigned),
            None,
        )
    if config is not None:
        assigned[config] = "config"
    positional: list[Any] = []
    skipped: list[Any] = []
    keywords = [
        (key, key)
        for key in ("tools", "config")
        if var_keyword and key not in assigned.values()
    ]
    for parameter in slots:
        value = assigned.get(parameter.name)
        if value is not None and parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            positional += [(default,) for default in skipped] + [value]
            skipped = []
        elif value is not None:
            keywords.append((parameter.name, value))
        elif parameter.default is inspect.Parameter.empty:
            raise TypeError(
                f"policy provider generate() parameter {parameter.name!r} is "
                "neither the observation, tools nor config and has no default"
            )
        elif parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            skipped.append(parameter.default)
    return tuple(positional), tuple(keywords)


def _generate(
    provider: PolicyProvider,
    observation: tuple[Message, ...],
    tools: Sequence[Mapping[str, object]],
    config: Mapping[str, object],
) -> ModelReply | Mapping[str, object] | Awaitable[ModelReply | Mapping[str, object]]:
    """Call modern providers while retaining the original two-argument seam."""

    # Signature inspection is the compatibility boundary: the Protocol keeps
    # the modern shape typed, while this cast permits legacy providers with a
    # positional tools/config slot to remain supported at runtime.
    generate = cast(Callable[..., Any], provider.generate)
    binding = _bind_generate(generate)
    if binding is None:
        return generate(observation)
    values: dict[str, Any] = {"tools": tools, "config": config}
    positional, keywords = binding
    args = [values[slot] if isinstance(slot, str) else slot[0] for slot in positional]
    return generate(
        observation, *args, **{name: values[value] for name, value in keywords}
    )


__all__ = ["PolicyAdapter", "PolicyProvider"]
