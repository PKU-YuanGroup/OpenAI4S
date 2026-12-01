"""G-53: continue a turn once on a profile's fallback model.

A saved model profile may name another saved profile as its fallback
(``fallback_profile_id``, edited on Settings -> Models). When a Web turn's
model call ends in a safety refusal or an empty stop, or the transport gives
up after its own retries without having streamed anything, the turn switches
to that fallback once and stays on it for the rest of the turn:

* never silent: the transcript gets a plain sentence saying which model
  stopped, why, and which one continues (a stored prose block and a
  ``model_fallback`` event);
* always metered: the refused reply's usage is accounted like an abandoned
  reply, and every fallback call goes through the same admission, quota and
  ledger path as any model call; the turn's Action Ledger records the
  fallback's provider and model from the switch on;
* never loops: one switch per turn, and the fallback's own fallback is not
  followed;
* the credential follows the destination: the fallback profile's own key (or
  the session owner's own key for that provider in team mode), never the
  primary's.

The owner's rule on a stalled request is unchanged: the same call is not
retried by this; only a different profile is tried, after the final failure.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable, Mapping

#: Provider finish reasons that mean "declined for safety", lower-cased.
REFUSAL_FINISH_REASONS = frozenset(
    {
        "refusal",
        "content_filter",
        "safety",
        "prohibited_content",
        "blocklist",
        "spii",
        "recitation",
        "image_safety",
    }
)

#: Finish reasons under which an empty reply is not an "empty stop".
_NOT_A_STOP = frozenset({"length", "max_tokens", "tool_calls", "cancelled"})

_NOTICE = {
    "en": {
        "refusal": "declined this request",
        "empty": "returned an empty reply",
        "transport": "could not be reached after its retries",
        "line": "_{source} {why}; this turn continues on the fallback model {target}._",
    },
    "zh": {
        "refusal": "拒绝了这个请求",
        "empty": "返回了空回复",
        "transport": "多次重试后仍无法连接",
        "line": "_{source} {why}；本轮改由备用模型 {target} 继续。_",
    },
}


def refusal_reason(reply: Any) -> str | None:
    """``refusal`` or ``empty`` when a reply should hand over, else None."""

    if not isinstance(reply, Mapping):
        return None
    finish = str(
        reply.get("provider_finish_reason") or reply.get("finish_reason") or ""
    ).lower()
    if finish in REFUSAL_FINISH_REASONS:
        return "refusal"
    content = str(reply.get("content") or "").strip()
    if content or reply.get("tool_calls") or finish in _NOT_A_STOP:
        return None
    return "empty"


def transport_gave_up(error: BaseException) -> bool:
    """A transport failure the retries could not fix, with nothing streamed."""

    from openai4s.llm.models import (
        StreamReadError,
        TransportError,
        llm_failure_code,
        status_is_retryable,
    )

    if not isinstance(error, TransportError):
        return False
    if getattr(error, "output_committed", False):
        return False
    status = getattr(error, "status", None)
    if status is None:
        # No response at all: a refused connect, a dropped stream, a timeout.
        return True
    return bool(
        status_is_retryable(status)
        # Any server-side failure (529 "overloaded" included).
        or (isinstance(status, int) and status >= 500)
        or isinstance(error, StreamReadError)
        or llm_failure_code(error) is not None
    )


def current_profile_id(store: Any, st: Any) -> str:
    """The profile this turn runs on: its frozen pin, else the active one."""

    frozen = getattr(st, "frozen_model_binding", None)
    if frozen and str(frozen[0] or ""):
        return str(frozen[0])
    return str(store.get_setting("active_model_profile") or "")


def fallback_profile(store: Any, profile_id: str) -> dict[str, Any] | None:
    """The saved, live profile ``profile_id`` names as its fallback."""

    if not profile_id:
        return None
    profiles = {
        str(item.get("id") or ""): item
        for item in store.list_model_profiles()
        if not item.get("deleted_at")
    }
    own = profiles.get(profile_id) or {}
    target = str(own.get("fallback_profile_id") or "")
    if not target or target == profile_id:
        return None
    found = profiles.get(target)
    return dict(found) if found is not None else None


class TurnFallback:
    """One Web turn's model calls, with at most one switch to the fallback."""

    def __init__(
        self,
        *,
        resolve: Callable[[], tuple[dict[str, Any], Any] | None],
        announce: Callable[[str, dict[str, Any]], None],
        meter_discarded: Callable[[Mapping[str, Any]], None],
        cancelled: Callable[[], bool],
        language: str = "en",
        source_name: Callable[[], str] = lambda: "",
    ) -> None:
        self._resolve = resolve
        self._announce = announce
        self._meter_discarded = meter_discarded
        self._cancelled = cancelled
        self._language = "zh" if str(language).startswith("zh") else "en"
        self._source_name = source_name
        self.used = False
        self.active: Any = None
        self.target: dict[str, Any] | None = None

    def call(self, cfg: Any, invoke: Callable[[Any], Any]) -> Any:
        if self.active is not None:
            return invoke(self.active)
        try:
            reply = invoke(cfg)
        except Exception as error:
            if self.used or self._cancelled() or not transport_gave_up(error):
                raise
            target = self._switch("transport", cfg)
            if target is None:
                raise
            return invoke(target)
        reason = refusal_reason(reply)
        if reason is None or self.used or self._cancelled():
            return reply
        target = self._switch(reason, cfg)
        if target is None:
            return reply
        # The declined reply never becomes history, but it was paid for.
        self._meter_discarded(reply)
        return invoke(target)

    def _switch(self, reason: str, cfg: Any) -> Any:
        self.used = True
        resolved = self._resolve()
        if resolved is None:
            return None
        profile, target = resolved
        self.active = target
        self.target = profile
        words = _NOTICE[self._language]
        source = self._source_name() or str(getattr(cfg, "model", "") or "")
        name = str(profile.get("name") or profile.get("model") or profile.get("id"))
        line = words["line"].format(source=source, why=words[reason], target=name)
        self._announce(
            line,
            {
                "reason": reason,
                "from_model": str(getattr(cfg, "model", "") or ""),
                "to_profile_id": str(profile.get("id") or ""),
                "to_provider": str(getattr(target, "provider", "") or ""),
                "to_model": str(getattr(target, "model", "") or ""),
            },
        )
        return target


def fallback_config(runner: Any, st: Any, profile: Mapping[str, Any]) -> Any:
    """The fallback profile's current revision as a dispatchable config.

    Its own credential (the rule ``ModelProfileService.credential`` applies to
    any profile), then the session owner's own key rule and the session's
    reasoning effort, as for the primary. None when it is not dispatchable.
    """

    from openai4s.server import model_options
    from openai4s.server.model_profiles import ModelProfileService

    service = ModelProfileService(
        runner.store, runner.cfg, providers=lambda: runner_providers()
    )
    recorded = ModelProfileService.revision_config(
        profile, int(profile.get("revision") or 0)
    ) or {key: profile.get(key) for key in ("provider", "base_url", "model")}
    credential = service.credential(profile, recorded)
    if not credential.usable:
        return None
    config = replace(
        runner.cfg.llm,
        provider=str(recorded.get("provider") or "") or runner.cfg.llm.provider,
        base_url=str(recorded.get("base_url") or "") or None,
        model=str(recorded.get("model") or ""),
        api_key=credential.api_key,
    )
    config.api_key = credential.api_key
    config = runner._apply_user_llm_key(config, st)  # noqa: SLF001
    return model_options.with_effort(config, runner.store, st.root_frame_id)


def runner_providers() -> Any:
    from openai4s.llm import PROVIDERS

    return PROVIDERS


def turn_fallback(
    runner: Any,
    st: Any,
    *,
    emit: Callable[[dict], None],
    assistant_visible: list[dict],
    action_ledger: Any,
    meter_discarded: Callable[[Mapping[str, Any]], None],
    language: str,
) -> TurnFallback:
    """The Web composition: resolve from the session, announce in its stream."""

    def resolve() -> tuple[dict[str, Any], Any] | None:
        profile = fallback_profile(runner.store, current_profile_id(runner.store, st))
        if profile is None:
            return None
        try:
            config = fallback_config(runner, st, profile)
        except Exception:  # noqa: BLE001 - an unusable fallback keeps the error
            return None
        return (profile, config) if config is not None else None

    def announce(line: str, detail: dict[str, Any]) -> None:
        root = str(st.root_frame_id)
        assistant_visible.append({"at": int(time.time() * 1000), "text": line})
        emit(
            {
                "type": "text_chunk",
                "frame_id": root,
                "block_type": "text",
                "chunk": "\n\n" + line + "\n\n",
            }
        )
        emit({"type": "model_fallback", "frame_id": root, **detail})
        if action_ledger is not None:
            # From here on the turn's groups are the fallback's calls, priced
            # and attributed as such.
            action_ledger.provider = detail.get("to_provider") or action_ledger.provider
            action_ledger.model = detail.get("to_model") or action_ledger.model

    return TurnFallback(
        resolve=resolve,
        announce=announce,
        meter_discarded=meter_discarded,
        cancelled=st.cancel.is_set,
        language=language,
    )


__all__ = [
    "REFUSAL_FINISH_REASONS",
    "TurnFallback",
    "current_profile_id",
    "fallback_config",
    "fallback_profile",
    "refusal_reason",
    "transport_gave_up",
    "turn_fallback",
]
