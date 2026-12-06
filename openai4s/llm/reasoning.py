"""G-44: one reasoning-effort choice, mapped onto each wire's own parameter.

The choice is ``low`` / ``medium`` / ``high`` (or nothing: the provider's own
default). It reaches a request as ``LLMConfig.reasoning_effort`` -- a session's
choice, else the instance default -- and is mapped only where the capability
table says the model reasons and the wire has a parameter for it:

========================  ===========================================  ======
wire / provider           parameter                                    levels
========================  ===========================================  ======
OpenAI-compatible Chat    ``reasoning_effort``                         as is
Volcengine Ark            ``thinking.type`` / ``reasoning_effort``     see below
OpenAI Responses          ``reasoning.effort``                         as is
Anthropic, Claude 4.6+    ``output_config.effort`` (also Opus 4.5)     as is
Anthropic, older Claude   ``thinking`` with ``budget_tokens``          2k / 8k / 16k
Gemini 3                  ``thinkingConfig.thinkingLevel``             low / high / high
Gemini 2.5                ``thinkingConfig.thinkingBudget``            1k / 8k / 24k
========================  ===========================================  ======

Anything else (a local Ollama server, a model the table does not mark as
reasoning, a Claude or Gemini id this module cannot place) is reported as not
adjustable with a reason, and nothing is sent. ``OPENAI4S_LLM_REASONING_EFFORT``
keeps its old meaning as the lowest-priority default on the two wires it
always reached (Chat ``reasoning_effort`` and Responses ``reasoning.effort``).

Ark (the Agent Plan gateway) takes two switches, and no single value of either
works on every model it serves. Measured on 2026-12-06 against all eleven plan
models: ``thinking.type = auto`` is refused (HTTP 400) by both Doubao Seed
models, so ``medium`` mapped to it failed every call; ``thinking.type =
disabled`` is refused by GLM 5.3 and GLM 5.3 Flash, and ``reasoning_effort =
minimal`` by GLM 5.3. ``reasoning_effort`` ``low`` / ``medium`` / ``high`` and
``thinking.type = enabled`` are accepted by all of them. So ``low`` turns
thinking off (``reasoning_effort = low`` for a GLM id, the least it takes),
``medium`` is ``reasoning_effort = medium``, and ``high`` is ``thinking.type =
enabled``.
"""

from __future__ import annotations

import os
import re
from typing import Any

EFFORTS = ("low", "medium", "high")

#: Ark model ids that refuse ``thinking.type = disabled`` (HTTP 400); their
#: least thinking is ``reasoning_effort = low``.
_ARK_NO_THINKING_OFF = re.compile(r"^glm-", re.IGNORECASE)
#: The lowest effort, which turns thinking off where a wire allows and asks the
#: other reasoning wires for their least (H-34). Used for auxiliary calls.
LEAST_EFFORT = "low"
#: The one mapping where "low" would switch thinking ON for a model that does
#: not think by default (an older Claude's fixed budget): left alone.
_RAISES_THINKING = frozenset({"thinking.budget_tokens"})
#: Anthropic ``budget_tokens`` for models that take a fixed thinking budget.
_ANTHROPIC_BUDGET = {"low": 2048, "medium": 8192, "high": 16384}
_GEMINI3_LEVEL = {"low": "low", "medium": "high", "high": "high"}
_GEMINI25_BUDGET = {"low": 1024, "medium": 8192, "high": 24576}

_CLAUDE_MODEL = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?!\d)")


def normalize_effort(value: Any) -> str:
    """``low`` / ``medium`` / ``high``, or ``""`` for anything else."""

    text = str(value or "").strip().lower()
    return text if text in EFFORTS else ""


def env_effort() -> str:
    """The legacy ``OPENAI4S_LLM_REASONING_EFFORT`` value, unvalidated."""

    return str(os.environ.get("OPENAI4S_LLM_REASONING_EFFORT") or "").strip()


def chosen_effort(cfg: Any) -> str:
    """The effort a session or the instance chose (never the environment)."""

    return normalize_effort(getattr(cfg, "reasoning_effort", ""))


def _claude_kind(model: str) -> str:
    """``effort`` (Opus 4.5, Claude 4.6 and later), ``budget`` (older), or ``""``.

    Sonnet 4.5 and Haiku 4.5 refuse ``output_config.effort``; they take a
    thinking budget like the models before them.
    """

    match = _CLAUDE_MODEL.search(str(model or "").lower())
    if match is None:
        return ""
    family, major, minor = match[1], int(match[2]), int(match[3] or 0)
    if major >= 5 or (major == 4 and minor >= 6):
        return "effort"
    if family == "opus" and major == 4 and minor == 5:
        return "effort"
    if major >= 3:
        return "budget"
    return ""


def _gemini_kind(model: str) -> str:
    name = str(model or "").lower()
    if name.startswith(("gemini-3", "models/gemini-3")):
        return "level"
    if name.startswith(("gemini-2.5", "models/gemini-2.5")):
        return "budget"
    return ""


def effort_support(provider: str, model: str, base_url: str = "") -> dict[str, Any]:
    """Whether a reasoning-effort choice reaches this model, and how.

    ``{"supported": bool, "parameter": str, "reason": str}``; ``reason`` is a
    stable code (``not_reasoning``, ``local_server``, ``unknown_model``,
    ``unknown_provider``) when ``supported`` is false.
    """

    try:
        from .capabilities import get_model_capabilities

        caps = get_model_capabilities(provider, model, base_url=base_url or None)
    except Exception:  # noqa: BLE001 - an unknown provider is "not adjustable"
        return {"supported": False, "parameter": "", "reason": "unknown_provider"}
    if not caps.reasoning:
        return {"supported": False, "parameter": "", "reason": "not_reasoning"}
    wire = str(caps.wire or "")
    if provider == "ollama" or getattr(caps, "local_endpoint", False):
        return {"supported": False, "parameter": "", "reason": "local_server"}
    if provider == "ark":
        return {"supported": True, "parameter": "thinking.type", "reason": ""}
    if wire == "openai":
        return {"supported": True, "parameter": "reasoning_effort", "reason": ""}
    if wire == "responses":
        return {"supported": True, "parameter": "reasoning.effort", "reason": ""}
    if wire == "anthropic":
        kind = _claude_kind(model)
        if kind == "effort":
            return {
                "supported": True,
                "parameter": "output_config.effort",
                "reason": "",
            }
        if kind == "budget":
            return {
                "supported": True,
                "parameter": "thinking.budget_tokens",
                "reason": "",
            }
        return {"supported": False, "parameter": "", "reason": "unknown_model"}
    if wire == "gemini":
        kind = _gemini_kind(model)
        if kind == "level":
            return {
                "supported": True,
                "parameter": "thinkingConfig.thinkingLevel",
                "reason": "",
            }
        if kind == "budget":
            return {
                "supported": True,
                "parameter": "thinkingConfig.thinkingBudget",
                "reason": "",
            }
        return {"supported": False, "parameter": "", "reason": "unknown_model"}
    return {"supported": False, "parameter": "", "reason": "unknown_provider"}


def apply_chat(payload: dict, cfg: Any, effort: str) -> None:
    """OpenAI-compatible Chat: ``reasoning_effort``, or Ark's ``thinking``.

    ``effort`` is what ``chat_effort`` returned; an Ark choice made in the UI
    becomes ``thinking.type``, while the legacy environment value keeps going
    out as ``reasoning_effort`` exactly as before.
    """

    chosen = chosen_effort(cfg)
    if chosen and getattr(cfg, "provider", "") == "ark":
        model = str(payload.get("model") or getattr(cfg, "model", "") or "")
        payload.update(ark_effort_fields(chosen, model))
        return
    if effort:
        payload["reasoning_effort"] = effort


def ark_effort_fields(chosen: str, model: str = "") -> dict[str, Any]:
    """The Ark request fields for one effort choice (see the module docstring)."""

    if chosen == "low":
        if _ARK_NO_THINKING_OFF.match(str(model or "").strip()):
            return {"reasoning_effort": "low"}
        return {"thinking": {"type": "disabled"}}
    if chosen == "medium":
        return {"reasoning_effort": "medium"}
    if chosen == "high":
        return {"thinking": {"type": "enabled"}}
    return {}


def can_lower_thinking(cfg: Any, model: str = "") -> bool:
    """Whether a call may ask this model to think less (H-34).

    True where the capability table says the model reasons and the wire has a
    parameter for it -- except a fixed thinking budget, where asking for the
    least would switch thinking on for a model that does not think by default.
    """

    try:
        support = effort_support(
            str(getattr(cfg, "provider", "") or ""),
            model or str(getattr(cfg, "model", "") or ""),
            str(getattr(cfg, "base_url", "") or ""),
        )
    except Exception:  # noqa: BLE001 - an auxiliary call never refuses on this
        return False
    return bool(support.get("supported")) and (
        support.get("parameter") not in _RAISES_THINKING
    )


def with_least_thinking(cfg: Any, model: str = "") -> Any:
    """``cfg`` asking for the least thinking, for an auxiliary model call.

    A Reviewer verdict, a memory proposal or a context summary is a bounded
    answer, and a reasoning model spent minutes thinking over each one: a
    review's 1 800-token budget was used up by its reasoning before any JSON
    came out, and a memory capture capped at 600 tokens produced 4 914. The
    session's own config is never changed: a copy is returned, or ``cfg``
    itself where nothing can be lowered (or it is not a dataclass).
    """

    import dataclasses

    if not dataclasses.is_dataclass(cfg) or isinstance(cfg, type):
        return cfg
    if not can_lower_thinking(cfg, model):
        return cfg
    try:
        lowered = dataclasses.replace(cfg, reasoning_effort=LEAST_EFFORT)
    except Exception:  # noqa: BLE001 - keep the caller's config
        return cfg
    # `__post_init__` refills an empty key from the environment; the
    # destination is unchanged, so the caller's own key is the right one.
    if hasattr(cfg, "api_key"):
        lowered.api_key = getattr(cfg, "api_key", "")
    return lowered


def chat_effort(cfg: Any) -> str:
    """The Chat wire's effort value: the choice, else the environment's."""

    if getattr(cfg, "provider", "") == "ollama":
        return env_effort()
    return chosen_effort(cfg) or env_effort()


def responses_effort(cfg: Any) -> str:
    """``reasoning.effort`` for the Responses wire (``high`` by default)."""

    return chosen_effort(cfg) or env_effort() or "high"


def apply_anthropic(
    payload: dict, cfg: Any, model: str, *, tool_choice: Any = None
) -> None:
    """Anthropic Messages: ``output_config.effort`` or a thinking budget.

    A fixed budget needs room under ``max_tokens`` (at least 1024 thinking
    tokens and some answer), no ``temperature``, and no forced tool choice;
    when one of those cannot hold, nothing is sent.
    """

    chosen = chosen_effort(cfg)
    if not chosen:
        return
    kind = _claude_kind(model)
    if kind == "effort":
        output = dict(payload.get("output_config") or {})
        output["effort"] = chosen
        payload["output_config"] = output
        return
    if kind != "budget":
        return
    if tool_choice not in (None, "auto"):
        return
    limit = int(payload.get("max_tokens") or 0)
    budget = min(_ANTHROPIC_BUDGET[chosen], limit - 1024)
    if budget < 1024:
        return
    payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
    payload.pop("temperature", None)


def apply_gemini(payload: dict, cfg: Any, model: str) -> None:
    """Gemini: ``generationConfig.thinkingConfig``."""

    chosen = chosen_effort(cfg)
    if not chosen:
        return
    kind = _gemini_kind(model)
    generation = payload.setdefault("generationConfig", {})
    if kind == "level":
        generation["thinkingConfig"] = {"thinkingLevel": _GEMINI3_LEVEL[chosen]}
    elif kind == "budget":
        generation["thinkingConfig"] = {"thinkingBudget": _GEMINI25_BUDGET[chosen]}


__all__ = [
    "EFFORTS",
    "apply_anthropic",
    "apply_chat",
    "apply_gemini",
    "chat_effort",
    "chosen_effort",
    "effort_support",
    "env_effort",
    "normalize_effort",
    "responses_effort",
]
