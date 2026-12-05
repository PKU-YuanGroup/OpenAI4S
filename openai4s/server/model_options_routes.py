"""Model options of a session and their instance defaults.

* ``GET /frames/{id}/model-options`` reports the session's reasoning effort
  (G-44: its own choice, the effective value and where it comes from) and
  whether the session's model can take one (``reasoning_effort_support``:
  ``supported``, the wire ``parameter``, or a ``reason`` code).
  ``PATCH`` changes the fields its body names; an unknown effort is
  ``400 invalid_reasoning_effort``.
* ``GET /settings/model-defaults`` reports the instance defaults
  (``default_reasoning_effort``); ``PUT`` changes them. Writes are instance
  config, so in team mode they are an administrator's
  (``team_policy.INSTANCE_CONFIG_PATHS``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from openai4s.server import contract, model_options
from openai4s.server.errors import GatewayError

_SESSION_GET = contract.RouteSpec(
    "model_options.get", "GET", r"/frames/([^/]+)/model-options", mutates=False
)
_SESSION_PATCH = contract.RouteSpec(
    "model_options.patch", "PATCH", r"/frames/([^/]+)/model-options", mutates=True
)
_DEFAULTS_GET = contract.RouteSpec(
    "model_defaults.get", "GET", r"/settings/model-defaults", mutates=False
)
_DEFAULTS_PUT = contract.RouteSpec(
    "model_defaults.put", "PUT", r"/settings/model-defaults", mutates=True
)

ROUTES = contract.validate_routes(
    (_SESSION_GET, _SESSION_PATCH, _DEFAULTS_GET, _DEFAULTS_PUT)
)


def _object_body(self: Any) -> dict[str, Any]:
    body = self._body()
    if not isinstance(body, dict):
        raise GatewayError(400, "body must be a JSON object", "bad_request")
    return body


def _session_llm_cfg(runner: Any, frame_id: str) -> Any:
    """The configuration the session's next turn would use, if it resolves."""

    state = runner._existing_state(frame_id) or SimpleNamespace(  # noqa: SLF001
        root_frame_id=frame_id, frozen_model_binding=None, model=None
    )
    try:
        return runner._llm_cfg(state, apply_user_key=False)  # noqa: SLF001
    except Exception:  # noqa: BLE001 - a dangling pin answers "no model"
        return None


def handle(self: Any, method: str, sub: str, runner: Any, store: Any) -> bool:
    """Answer a model-options route, or report that this group does not own it."""

    path = sub.split("?")[0]
    for spec in (_SESSION_GET, _SESSION_PATCH):
        match = spec.match(method, path)
        if not match:
            continue
        frame = store.get_frame(match.group(1))
        if frame is None:
            raise GatewayError(404, "session not found", "session_not_found")
        root = str(frame.get("root_frame_id") or match.group(1))
        if spec is _SESSION_PATCH:
            model_options.patch_session(store, root, _object_body(self))
        self._json(
            model_options.session_options(store, root, _session_llm_cfg(runner, root))
        )
        return True
    if _DEFAULTS_GET.match(method, path):
        self._json(model_options.instance_defaults(store))
        return True
    if _DEFAULTS_PUT.match(method, path):
        model_options.put_instance_defaults(store, _object_body(self))
        self._json(model_options.instance_defaults(store))
        return True
    return False


__all__ = ["ROUTES", "handle"]
