"""Per-session model options and their instance defaults (G-44, G-51, G-52).

* Reasoning effort (G-44). A session's choice lives in ``frames.effort``; the
  instance default is the ``default_reasoning_effort`` setting;
  ``OPENAI4S_LLM_REASONING_EFFORT`` stays the lowest-priority default on the
  wires it always reached. :func:`with_effort` puts the resolved choice on the
  turn's ``LLMConfig``, and ``openai4s.llm.reasoning`` maps it per wire, only
  where the capability table says it applies.
* Sub-agent model (G-51). The ``subagent_model`` setting is the instance
  default and ``subagent_model:{frame_id}`` a session's override, each a
  model-list entry id (a saved profile's id, or a bare model id on the main
  endpoint). :func:`subagent_model_spec` turns it into the ``model`` a
  delegation spec that names none receives, so the capability and key-scope
  checks of ``agent/child_model.py`` apply to it exactly as to a model the
  spec named. Empty means "same as the main model".
"""

from __future__ import annotations

import copy
import os
from typing import Any

import openai4s.llm.reasoning as reasoning
from openai4s.server.errors import GatewayError

#: The instance default for sessions that chose no effort.
DEFAULT_EFFORT_KEY = "default_reasoning_effort"
#: The instance default sub-agent model ("" = the main model).
SUBAGENT_MODEL_KEY = "subagent_model"
#: A session override meaning "the main model", whatever the default says.
SAME_AS_MAIN = "__main__"
#: G-52: the review model's instance default (``server/reviews.py`` reads it)
#: and the title model (``server/titles.py``; ``OPENAI4S_TITLE_MODEL`` stands
#: behind it).
REVIEWER_MODEL_KEY = "reviewer_model"
TITLE_MODEL_KEY = "title_model"
TITLE_MODEL_ENV = "OPENAI4S_TITLE_MODEL"
_MAX_MODEL_ID = 512


def _session_subagent_key(frame_id: str) -> str:
    return f"{SUBAGENT_MODEL_KEY}:{frame_id}"


def subagent_model_choice(store: Any, frame_id: str | None) -> tuple[str, str]:
    """``(entry id or "", source)``: ``session``, ``default`` or ``main``."""

    if frame_id:
        own = store.get_setting(_session_subagent_key(frame_id))
        if own == SAME_AS_MAIN:
            return "", "session"
        if own:
            return str(own), "session"
    instance = str(store.get_setting(SUBAGENT_MODEL_KEY) or "")
    if instance:
        return instance, "default"
    return "", "main"


def subagent_model_spec(store: Any, frame_id: str | None) -> Any:
    """The ``model`` value a delegation spec naming none receives, or None."""

    chosen, _source = subagent_model_choice(store, frame_id)
    if not chosen:
        return None
    profile = next(
        (
            item
            for item in store.list_model_profiles()
            if str(item.get("id") or "") == chosen and not item.get("deleted_at")
        ),
        None,
    )
    if profile is None:
        # A bare model id: the main endpoint, another model.
        return chosen
    spec = {
        key: str(profile.get(key) or "").strip()
        for key in ("provider", "model", "base_url")
        if str(profile.get(key) or "").strip()
    }
    return spec or None


def _validated_model_id(value: Any, field: str) -> str:
    text = "" if value is None else str(value).strip()
    if len(text) > _MAX_MODEL_ID or any(ord(ch) < 32 for ch in text):
        raise GatewayError(400, f"{field} is not a model id", "invalid_model_id")
    return text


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
    # A copy, not ``dataclasses.replace``: replace re-runs ``__post_init__``,
    # which refills an empty key, endpoint or model from the environment --
    # another provider's generic key included.
    carried = copy.copy(llm_cfg)
    try:
        carried.reasoning_effort = effort
    except (AttributeError, TypeError):  # pragma: no cover - a frozen double
        return llm_cfg
    return carried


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
        # G-51: the override as stored ("" = inherit, "__main__" = main model),
        # and what a delegation naming no model runs on.
        "subagent_model": str(store.get_setting(_session_subagent_key(frame_id)) or ""),
        "effective_subagent_model": subagent_model_choice(store, frame_id)[0],
        "subagent_model_source": subagent_model_choice(store, frame_id)[1],
        "default_subagent_model": str(store.get_setting(SUBAGENT_MODEL_KEY) or ""),
    }


def patch_session(store: Any, frame_id: str, body: dict[str, Any]) -> None:
    """Validate every field the body names, then write them."""

    effort = (
        _validated_effort(body.get("reasoning_effort"))
        if "reasoning_effort" in body
        else None
    )
    subagent = (
        _validated_model_id(body.get("subagent_model"), "subagent_model")
        if "subagent_model" in body
        else None
    )
    if effort is not None:
        store.update_frame(frame_id, effort=effort or None)
    if subagent is not None:
        store.set_setting(_session_subagent_key(frame_id), subagent)


def instance_defaults(store: Any) -> dict[str, Any]:
    """``GET /settings/model-defaults``.

    G-52: the instance's model defaults in one place -- the active model (as
    the Models page sets it), reasoning effort, sub-agent model, review model
    and title model -- with the environment values that stand behind them.
    """

    legacy = reasoning.normalize_effort(reasoning.env_effort())
    return {
        "default_model": str(
            store.get_setting("active_model_profile")
            or store.get_setting("llm_model")
            or ""
        ),
        "default_reasoning_effort": default_effort(store),
        "efforts": list(reasoning.EFFORTS),
        "env_reasoning_effort": legacy,
        "subagent_model": str(store.get_setting(SUBAGENT_MODEL_KEY) or ""),
        "reviewer_model": str(store.get_setting(REVIEWER_MODEL_KEY) or ""),
        "title_model": str(store.get_setting(TITLE_MODEL_KEY) or ""),
        "env_title_model": os.environ.get(TITLE_MODEL_ENV, "").strip(),
    }


def put_instance_defaults(store: Any, body: dict[str, Any]) -> None:
    effort = (
        _validated_effort(body.get(DEFAULT_EFFORT_KEY))
        if DEFAULT_EFFORT_KEY in body
        else None
    )
    subagent = (
        _validated_model_id(body.get(SUBAGENT_MODEL_KEY), SUBAGENT_MODEL_KEY)
        if SUBAGENT_MODEL_KEY in body
        else None
    )
    if subagent == SAME_AS_MAIN:
        subagent = ""
    named = {
        key: _validated_model_id(body.get(key), key)
        for key in (REVIEWER_MODEL_KEY, TITLE_MODEL_KEY)
        if key in body
    }
    if effort is not None:
        store.set_setting(DEFAULT_EFFORT_KEY, effort)
    if subagent is not None:
        store.set_setting(SUBAGENT_MODEL_KEY, subagent)
    for key, value in named.items():
        store.set_setting(key, value)


__all__ = [
    "DEFAULT_EFFORT_KEY",
    "REVIEWER_MODEL_KEY",
    "TITLE_MODEL_KEY",
    "SAME_AS_MAIN",
    "SUBAGENT_MODEL_KEY",
    "default_effort",
    "effective_effort",
    "instance_defaults",
    "patch_session",
    "put_instance_defaults",
    "session_effort",
    "session_options",
    "subagent_model_choice",
    "subagent_model_spec",
    "with_effort",
]
