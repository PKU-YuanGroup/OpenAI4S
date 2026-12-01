"""Settings -> Compute: the cluster profiles form (G-83).

``GET /cluster/config`` answers ``{path, exists, config, error?,
restart_required}``: the operator's editable view of ``<data_dir>/cluster.toml``
(partition and QoS included, since that is what the form edits), or why the
file cannot be read. ``PUT /cluster/config`` ``{config}`` validates the document
with the reader the daemon and ``openai4s cluster`` use, keeps the previous
file as ``cluster.toml.bak``, writes the new one atomically, and answers like
the GET with ``saved: true``.

The running daemon builds its cluster backend from the file when it starts,
so ``restart_required`` says whether the file on disk differs from what this
daemon loaded. The member-facing ``GET /orchestration/profiles`` is unchanged
and still never names a queue. Both routes are an operator's
(``403 admin_only`` for a team member).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openai4s.orchestration.slurm import profile_edit
from openai4s.orchestration.slurm.profiles import (
    CLUSTER_CONFIG_FILENAME,
    ClusterConfig,
    ClusterConfigError,
    load_cluster_config,
)

from . import contract, team_policy
from .errors import GatewayError

_GET = contract.RouteSpec(
    "cluster.config.get", "GET", r"/cluster/config", mutates=False
)
_PUT = contract.RouteSpec("cluster.config.put", "PUT", r"/cluster/config", mutates=True)

ROUTES = contract.validate_routes((_GET, _PUT))


def _require_operator(self: Any) -> None:
    if team_policy.enabled(self) and not team_policy.is_admin(self):
        raise GatewayError(
            403, "only an admin may edit the cluster profiles", "admin_only"
        )


def config_view(data_dir: Any, loaded: ClusterConfig | None) -> dict[str, Any]:
    path = Path(data_dir).expanduser() / CLUSTER_CONFIG_FILENAME
    body: dict[str, Any] = {"path": str(path), "exists": path.exists()}
    try:
        current = load_cluster_config(data_dir)
    except ClusterConfigError as exc:
        body["error"] = str(exc)
        body["config"] = profile_edit.editable_view(ClusterConfig())
        body["restart_required"] = True
        return body
    body["config"] = profile_edit.editable_view(current)
    running = loaded if loaded is not None else ClusterConfig()
    body["restart_required"] = profile_edit.editable_view(running) != body["config"]
    return body


def handle(self: Any, method: str, sub: str, runner: Any, cfg: Any) -> bool:
    if not sub.startswith("/cluster/"):
        return False
    if _GET.match(method, sub):
        _require_operator(self)
        self._json(config_view(cfg.data_dir, getattr(runner, "cluster_config", None)))
        return True
    if _PUT.match(method, sub):
        _require_operator(self)
        body = self._body() or {}
        try:
            profile_edit.save(cfg.data_dir, body.get("config"))
        except ClusterConfigError as exc:
            raise GatewayError(400, str(exc), "invalid_cluster_config") from exc
        view = config_view(cfg.data_dir, getattr(runner, "cluster_config", None))
        view["saved"] = True
        self._json(view)
        return True
    return False


__all__ = ["ROUTES", "config_view", "handle"]
