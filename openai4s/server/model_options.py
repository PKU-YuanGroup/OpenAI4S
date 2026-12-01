"""Per-session model options and their instance defaults (G-44, G-51, G-52).

* Reasoning effort (G-44). A session's choice lives in ``frames.effort``; the
  instance default is the ``default_reasoning_effort`` setting;
  ``OPENAI4S_LLM_REASONING_EFFORT`` stays the lowest-priority default on the
  wires it always reached. :func:`with_effort` puts the resolved choice on the
  turn's ``LLMConfig``, and ``openai4s.llm.reasoning`` maps it per wire, only
  where the capability table says it applies.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from openai4s.llm import reasoning
from openai4s.server.errors import GatewayError

#: The instance default for sessions that chose no effort.
DEFAULT_EFFORT_KEY = "default_reasoning_effort"


def session_effort(store: Any, frame_id: str | None) -> str:
    """The effort this session chose (``""`` for "use the default")."""

    if not frame_id:
        return ""
    frame = store.get_frame(frame_id) or {}
    return reasoning.normalize_effort(frame.get("effort"))


def default_effort(store: Any) -> str:
    return reasoning.normalize_effort(store.get_setting(DEFAULT_EFFORT_KEY))


def effective_effort(store: Any, frame_id: str | None) -> tuple[str, str]:
    """``(effort, source)``: ``session``, ``default``, ``env`` or ``provider``."""

    chosen = session_effort(store, frame_id)
    if chosen:
        return chosen, "session"
    instance = default_effort(store)
    if instance:
        return instance, "default"
    legacy = reasoning.normalize_effort(reasoning.env_effort())
    if legacy:
        return legacy, "env"
    return "", "provider"


def with_effort(llm_cfg: Any, store: Any, frame_id: str | None) -> Any:
    """The turn's config carrying the session's (or instance's) effort."""

    effort = session_effort(store, frame_id) or default_effort(store)
    if not effort or getattr(llm_cfg, "reasoning_effort", None) == effort:
        return llm_cfg
    try:
        return replace(llm_cfg, reasoning_effort=effort)
    except TypeError:  # pragma: no cover - a non-dataclass test double
        return llm_cfg


def _validated_effort(value: Any) -> str:
    if value is None or value == "":
        return ""
    effort = reasoning.normalize_effort(value)
    if not effort or str(value).strip().lower() != effort:
        raise GatewayError(
            400,
            "reasoning_effort must be one of "
            + ", ".join(reasoning.EFFORTS)
            + ", or empty for the default",
            "invalid_reasoning_effort",
        )
    return effort


def _support(llm_cfg: Any) -> dict[str, Any]:
    if llm_cfg is None:
        return {"supported": False, "parameter": "", "reason": "no_model"}
    return reasoning.effort_support(
        str(getattr(llm_cfg, "provider", "") or ""),
        str(getattr(llm_cfg, "model", "") or ""),
        str(getattr(llm_cfg, "base_url", "") or ""),
    )


def session_options(store: Any, frame_id: str, llm_cfg: Any) -> dict[str, Any]:
    """``GET /frames/{id}/model-options``."""

    effective, source = effective_effort(store, frame_id)
    return {
        "frame_id": frame_id,
        "reasoning_effort": session_effort(store, frame_id),
        "effective_reasoning_effort": effective,
        "reasoning_effort_source": source,
        "default_reasoning_effort": default_effort(store),
        "efforts": list(reasoning.EFFORTS),
        "reasoning_effort_support": _support(llm_cfg),
        "model": {
            "provider": str(getattr(llm_cfg, "provider", "") or ""),
            "model": str(getattr(llm_cfg, "model", "") or ""),
        },
    }


def patch_session(store: Any, frame_id: str, body: dict[str, Any]) -> None:
    """Validate every field the body names, then write them."""

    if "reasoning_effort" in body:
        effort = _validated_effort(body.get("reasoning_effort"))
        store.update_frame(frame_id, effort=effort or None)


def instance_defaults(store: Any) -> dict[str, Any]:
    """``GET /settings/model-defaults``."""

    legacy = reasoning.normalize_effort(reasoning.env_effort())
    return {
        "default_reasoning_effort": default_effort(store),
        "efforts": list(reasoning.EFFORTS),
        "env_reasoning_effort": legacy,
    }


def put_instance_defaults(store: Any, body: dict[str, Any]) -> None:
    if DEFAULT_EFFORT_KEY in body:
        effort = _validated_effort(body.get(DEFAULT_EFFORT_KEY))
        store.set_setting(DEFAULT_EFFORT_KEY, effort)


__all__ = [
    "DEFAULT_EFFORT_KEY",
    "default_effort",
    "effective_effort",
    "instance_defaults",
    "patch_session",
    "put_instance_defaults",
    "session_effort",
    "session_options",
    "with_effort",
]
