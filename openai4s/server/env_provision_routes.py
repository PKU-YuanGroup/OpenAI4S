"""Build the managed science environments from the browser.

``GET /environments/provision`` reports the provisioning job (idle, running,
succeeded, failed or interrupted) with a tail of its log; it is a read and
starts nothing. ``POST /environments/provision`` starts the job for
``{"environments": ["python", "r"], "repair": false}`` (both optional) and
answers ``202`` with the new status, or ``409`` while a build is running.
With ``OPENAI4S_ENV_PROVISION=off`` the daemon starts no build and the
``POST`` answers ``403`` (``provision_disabled``) before anything is touched.
Building writes an instance-global environment every session may run in, so
in team mode it is an admin's action, like the model setup.

The job itself lives in :mod:`openai4s.kernel.env_provision`; this module
only reads the request and the settings the build honours.
"""

from __future__ import annotations

from typing import Any

from openai4s.server import contract, team_policy

_STATUS = contract.RouteSpec(
    "environments.provision_status",
    "GET",
    r"/environments/provision",
    mutates=False,
)
_START = contract.RouteSpec(
    "environments.provision_start",
    "POST",
    r"/environments/provision",
    mutates=True,
)

ROUTES = contract.validate_routes((_STATUS, _START))


def _provisioner(cfg: Any, store: Any):
    from openai4s.kernel.env_provision import provisioner_for

    getter = getattr(store, "get_setting", None)
    return provisioner_for(cfg.data_dir, settings=getter if callable(getter) else None)


def handle(self: Any, method: str, sub: str, q: dict, *, store: Any, cfg: Any) -> bool:
    """Answer a provisioning route, or report that this group does not own it."""

    del q
    if sub.split("?")[0] != "/environments/provision":
        return False

    if _STATUS.match(method, sub):
        self._json(_provisioner(cfg, store).status())
        return True

    if _START.match(method, sub):
        from openai4s.kernel.env_provision import (
            DAEMON_BUILDS_ENV,
            ProvisionBusy,
            ProvisionRefused,
            daemon_builds_enabled,
        )

        if not team_policy.may_change_instance_config(self):
            self._json({"error": "admin only", "code": "admin_only"}, 403)
            return True
        if not daemon_builds_enabled():
            self._json(
                {
                    "error": (
                        "building environments from the browser is turned off "
                        f"on this server ({DAEMON_BUILDS_ENV}=off); run "
                        "`openai4s setup` in a terminal instead"
                    ),
                    "code": "provision_disabled",
                },
                403,
            )
            return True
        # A malformed body is the gateway's 400 (`_body` raises it).
        body = self._body() or {}
        names = body.get("environments")
        if names is not None and (
            not isinstance(names, list)
            or not all(isinstance(name, str) for name in names)
        ):
            self._json(
                {
                    "error": "environments must be a list of names",
                    "code": "bad_request",
                },
                400,
            )
            return True
        provisioner = _provisioner(cfg, store)
        try:
            status = provisioner.start(names, repair=body.get("repair") is True)
        except ProvisionRefused as error:
            self._json({"error": str(error), "code": "unknown_environment"}, 400)
            return True
        except ProvisionBusy as error:
            self._json(
                {
                    "error": str(error),
                    "code": "provision_running",
                    "status": provisioner.status(),
                },
                409,
            )
            return True
        self._json(status, 202)
        return True

    return False
