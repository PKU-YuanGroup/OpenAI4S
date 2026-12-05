"""HTTP adapter for the Provenance tabs this module's services feed.

``GET /artifacts/{id}/review?version=<vid>`` (G-109): the review findings that
concern one Artifact version (``artifact_review_link.version_review``). The
version defaults to the latest; a version of another artifact is a 404.

``GET /artifacts/{id}/reproduction?version=<vid>`` (G-108): which Cells a
standalone script for the version would be built from, whether it can be
(``reason``: ``no_cell``, ``unsupported_language`` or ``no_model``), and the
cached script when one was generated. Makes no model call.

``POST /artifacts/{id}/reproduction?version=<vid>`` (G-108): generate (or
regenerate) that script with one model call under the session's own model
configuration, quota gate and usage meter, cache it with the version and
return the same view. Refusals are ``{error, code}``:
``reproduction_unavailable`` / ``reproduction_no_model`` /
``reproduction_in_progress`` (409), ``reproduction_model_error`` /
``reproduction_too_long`` / ``reproduction_empty`` (502).

The ``/artifacts/{id}/...`` prefix is already guarded per artifact in team
mode (``_TEAM_SCOPE_ARTIFACT``): a member reaches only artifacts of sessions
they may see, and the POST needs control of that session.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from . import artifact_reproduction, artifact_review_link, contract
from .errors import GatewayError

_REVIEW = contract.RouteSpec(
    "artifacts.review", "GET", r"/artifacts/([^/]+)/review", mutates=False
)
_REPRO = contract.RouteSpec(
    "artifacts.reproduction", "GET", r"/artifacts/([^/]+)/reproduction", mutates=False
)
_REPRO_RUN = contract.RouteSpec(
    "artifacts.reproduction.generate",
    "POST",
    r"/artifacts/([^/]+)/reproduction",
    mutates=True,
)

ROUTES = contract.validate_routes((_REVIEW, _REPRO, _REPRO_RUN))


def _version(q: dict) -> str | None:
    raw = (q.get("version") or [None])[0]
    return str(raw) if raw else None


def _not_found(exc: Exception) -> GatewayError:
    return GatewayError(404, "artifact version not found", "artifact_version_not_found")


def _plan(store: Any, artifact_id: str, q: dict) -> artifact_reproduction.Plan:
    try:
        return artifact_reproduction.plan(store, artifact_id, _version(q))
    except KeyError as exc:
        raise _not_found(exc) from exc


def _model_ready(runner: Any) -> bool:
    missing = getattr(runner, "llm_credential_missing", None)
    try:
        return not (callable(missing) and missing())
    except Exception:  # noqa: BLE001 - an unknown model state claims nothing
        return True


def _generate(runner: Any, store: Any, plan: artifact_reproduction.Plan) -> dict:
    """The gateway's ports for one call: the session's config, quota and meter."""

    from openai4s import llm

    state = runner._state(plan.root_frame_id, plan.project_id)
    root = plan.root_frame_id
    return artifact_reproduction.generate(
        store,
        plan,
        llm_cfg=runner._llm_cfg(state),
        # Resolved at call time, so a late monkeypatch of `llm.chat` holds.
        chat_call=lambda messages, cfg, **kwargs: llm.chat(messages, cfg, **kwargs),
        usage_sink=lambda usage: runner._record_overhead_usage(
            root, usage, "reproduction"
        ),
        quota_gate=lambda: runner.enforce_llm_quota(root),
    )


def handle(self: Any, method: str, sub: str, q: dict, runner: Any, store: Any) -> bool:
    if not sub.startswith("/artifacts/"):
        return False
    m = _REVIEW.match(method, sub)
    if m:
        try:
            view = artifact_review_link.version_review(
                store, unquote(m.group(1)), _version(q)
            )
        except KeyError as exc:
            raise _not_found(exc) from exc
        self._json(view)
        return True
    m = _REPRO.match(method, sub)
    if m:
        plan = _plan(store, unquote(m.group(1)), q)
        self._json(
            artifact_reproduction.view(store, plan, model_ready=_model_ready(runner))
        )
        return True
    m = _REPRO_RUN.match(method, sub)
    if m:
        plan = _plan(store, unquote(m.group(1)), q)
        try:
            _generate(runner, store, plan)
        except artifact_reproduction.ReproductionError as exc:
            raise GatewayError(exc.status, exc.message, exc.code) from exc
        self._json(artifact_reproduction.view(store, plan, model_ready=True))
        return True
    return False


__all__ = ["ROUTES", "handle"]
