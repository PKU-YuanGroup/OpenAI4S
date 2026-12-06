"""MCP connector discovery and tool invocation for host RPC calls.

The service deliberately keeps the connector lookup and error boundary used by
the legacy dispatcher.  Policy such as permission gating and untrusted-output
screening remains outside this class.  The one integration hook is the optional
governed-MHS route below: it wraps the same manager call for an MHS connector
row and applies that integration's connector/endpoint/device policy; every
non-MHS row keeps the original behaviour.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from typing import Any, Callable, Mapping, Protocol

#: Bundled stdio servers that confine every user-supplied path to one root and
#: gate formal model calls behind a live-process canary. Both properties are
#: launch-time environment, so they have to be applied by whoever builds the
#: launch config -- see :func:`confine_bundled_connector`.
_CONFINED_BUNDLED_CONNECTORS = frozenset({"protein-design"})


def is_confined_connector(connector: dict) -> bool:
    """Whether this row names a bundled server that must be confined."""
    return str(connector.get("connector_id") or "") in _CONFINED_BUNDLED_CONNECTORS


def confine_bundled_connector(
    config: dict, connector: dict, *, workspace: str | None
) -> dict:
    """Apply a bundled scientific server's path root and admission requirement.

    Every spawn path must call this. The gate lives in the child's environment,
    so a caller that builds a launch config without it starts the same server
    with `os.getcwd()` as its path authority and `require_admission` off -- one
    connector serving two security postures depending on which code path
    reached it. An operator's explicit values stay authoritative.
    """
    if not is_confined_connector(connector):
        return config
    env = dict(config.get("env") or {})
    # An *empty* stored value must not count as the operator having chosen
    # one. The connector editor writes `""` for a bare `NAME=` line, and
    # `setdefault` would treat that as present -- silently turning the
    # admission gate off and dropping the root back to the daemon's cwd.
    if not str(env.get("OPENAI4S_PROTEIN_DESIGN_REQUIRE_ADMISSION") or "").strip():
        env["OPENAI4S_PROTEIN_DESIGN_REQUIRE_ADMISSION"] = "1"
    if workspace:
        # Bind the root to the caller's workspace rather than the daemon's
        # checkout/cwd, and partition the cached MCP process by the same
        # identity so two sessions never share one path authority. The scope is
        # digested because `MCPManager._cache_scope` refuses one over 256
        # characters, which a deep data-dir path reaches on its own.
        if not str(env.get("OPENAI4S_PROTEIN_DESIGN_ROOT") or "").strip():
            env["OPENAI4S_PROTEIN_DESIGN_ROOT"] = workspace
        digest = hashlib.sha256(workspace.encode("utf-8")).hexdigest()[:32]
        config["cache_scope"] = f"protein-design-workspace:{digest}"
    config["env"] = env
    if config.get("timeout") is None:
        config["timeout"] = _backend_request_deadline(env)
    return config


#: The backend's own bound when the operator has not set one, mirroring
#: `ProteinDesignService`'s default. Structure prediction and backbone
#: generation are minutes-to-hours of GPU work.
_PROTEIN_DESIGN_BACKEND_BUDGET_S = 7200.0
#: Headroom for spawn, checkpoint hashing and the terminal-record write, so the
#: transport outlives the backend rather than racing it.
_BACKEND_DEADLINE_MARGIN_S = 300.0


def _backend_request_deadline(env: dict) -> float:
    """A transport deadline that outlives the backend's own timeout.

    The two bounds have to be ordered, not merely both present: whichever
    expires first decides the failure mode. The backend expiring first is a
    `DesignToolError` with a terminal record; the transport expiring first
    kills the server mid-run, orphans the compute child, writes no terminal
    record, and loses the process-scoped admission ledger with it.
    """
    raw = str(env.get("OPENAI4S_PROTEIN_DESIGN_TIMEOUT_S") or "").strip()
    budget = _PROTEIN_DESIGN_BACKEND_BUDGET_S
    try:
        parsed = float(raw)
    except ValueError:
        parsed = 0.0
    if parsed > 0 and parsed != float("inf"):
        budget = parsed
    return budget + _BACKEND_DEADLINE_MARGIN_S


class MCPStore(Protocol):
    """Minimal connector persistence used by :class:`MCPService`."""

    def get_connector(self, connector_id: str) -> dict | None: ...

    def list_connectors(self) -> list[dict]: ...

    def index_datapro_result(self, **kwargs: Any) -> dict[str, Any]: ...


def _disabled(server: Any) -> str:
    return (
        f"connector {server!r} is disabled; enable it in Settings \u2192 "
        f"Connectors to use it"
    )


def _datapro_tool_only(connector: dict) -> bool:
    """Whether this managed connector exposes only its one allowed tool."""

    return connector.get("connector_id") == "volcengine-datapro"


def _datapro_narrow_error() -> dict[str, str]:
    return {"error": "volcengine-datapro only permits dataPro_search"}


def _looks_like_mhs_connector(connector: Mapping[str, Any]) -> bool:
    """Cheap row check before importing the optional MHS integration.

    The authoritative resolution (settings document, endpoint/device binding)
    lives in ``openai4s_mhs.hostroute``; this only decides whether that module
    is worth consulting for this row.
    """
    command = connector.get("command")
    if isinstance(command, (list, tuple)):
        parts = [str(part) for part in command]
    elif isinstance(command, str):
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = command.split()
    else:
        parts = []
    args = connector.get("args")
    if isinstance(args, (list, tuple)):
        parts.extend(str(part) for part in args)
    return any(str(part).replace("\\", "/").endswith("mhs.mcp") for part in parts)


class MCPService:
    """Resolve configured MCP servers and dispatch MCP control operations."""

    def __init__(
        self,
        store: MCPStore,
        *,
        manager_factory: Callable[[], Any] | None = None,
        frame_id: Callable[[], str | None] | None = None,
        workspace: Callable[[], Any] | None = None,
    ) -> None:
        self.store = store
        self._manager_factory = manager_factory
        self._frame_id = frame_id or (lambda: None)
        self._workspace = workspace
        #: Tri-state connector allowlist: None inherits, [] denies everything,
        #: a list is exactly those. Armed by
        #: `HostDispatcher.set_child_execution_policy`, the choke point every
        #: delegated child passes through.
        self._allowed_connectors: object = None

    def set_allowed_connectors(self, allowed: object) -> None:
        """Restrict this service to these connectors. Only narrows.

        Composed through `resource_allowlist.narrow` for the reason the Skill
        half is: a delegation chain applies a policy per hop, and a hop that
        could widen is the way out of the one before it. `None` inherits the
        existing restriction rather than clearing it.
        """
        from openai4s.host import resource_allowlist

        self._allowed_connectors = resource_allowlist.narrow(
            self._allowed_connectors, allowed
        )

    def _permits(self, connector: dict) -> bool:
        """Whether this specialist may reach one resolved connector row.

        Matched against the id *and* the display name because `connector()`
        accepts either: an allowlist that understood only one spelling would
        deny access the user granted, or — worse — grant the spelling of a
        name the user denied.
        """
        from openai4s.host import resource_allowlist

        if resource_allowlist.normalise(self._allowed_connectors) is None:
            return True
        return any(
            resource_allowlist.permits(
                self._allowed_connectors, str(connector.get(key) or "")
            )
            for key in ("connector_id", "name")
        )

    def _resolve_manager_factory(self) -> Callable[[], Any]:
        if self._manager_factory is not None:
            return self._manager_factory
        # Keep this lookup dynamic.  The legacy dispatcher imported manager at
        # call time, which also lets tests and embedders replace the process-wide
        # manager without rebuilding the service.
        from openai4s.mcp_client import manager

        return manager

    def _mhs_hostroute(self) -> Any:
        """The optional governed-MHS adapter, imported only for an MHS row.

        Kept optional on purpose: OpenAI4S must remain importable and runnable
        without the integration package.  The dispatcher's trusted-stop bypass
        uses the same lookup, so the bypass and the route cannot disagree.
        """
        try:
            from openai4s_mhs import hostroute  # type: ignore[import-not-found]

            return hostroute
        except ModuleNotFoundError as exc:
            if exc.name != "openai4s_mhs":
                raise
            return None

    def is_trusted_estop(self, spec: dict) -> bool:
        """Whether ``spec`` names the narrow trusted e-stop for this host.

        Used *only* to decide whether the ordinary approval prompt may be
        skipped.  It is not the authorization decision: the adapter still
        re-checks connector enablement, MHS identity, endpoint/device binding
        and the hardware-only refusal before a stop is attempted.
        """
        if not isinstance(spec, dict):
            return False
        if str(spec.get("tool") or "") != "mhs__estop":
            return False
        arguments = spec.get("args")
        arguments = arguments if isinstance(arguments, Mapping) else {}
        if not str(spec.get("device_id") or arguments.get("device_id") or "").strip():
            return False
        server = str(spec.get("server") or "")
        if not server:
            return False
        try:
            connector = self.connector(server)
        except Exception:  # noqa: BLE001 - an unreadable store is not consent
            return False
        if not connector or not connector.get("enabled"):
            return False
        if not _looks_like_mhs_connector(connector):
            return False
        return self._mhs_hostroute() is not None

    def emergency_stop(self, spec: dict) -> Any:
        """The named trusted e-stop action for an enabled MHS connector.

        Policy (connector enablement, MHS row, endpoint/device allow-list,
        hardware-only refusal, ledger audit) lives in the integration adapter;
        this method is the host entry point that the dispatcher's named action
        and the ``mcp_call`` e-stop exemption both reach.  Ordinary approval is
        deliberately not consulted here.
        """
        server = spec.get("server")
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": _disabled(server)}
        if not _looks_like_mhs_connector(connector):
            return {
                "error": f"connector {server!r} is not a governed MHS connector; "
                "the trusted e-stop action only applies to MHS connectors"
            }
        hostroute = self._mhs_hostroute()
        if hostroute is None:
            return {
                "error": "the MHS integration is not importable; the trusted "
                "e-stop route is unavailable"
            }
        try:
            manager = self._resolve_manager_factory()()
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp manager unavailable for the trusted stop: {exc}"}
        try:
            return hostroute.trusted_emergency_stop(
                connector,
                self._config(connector),
                dict(spec or {}),
                call_tool=manager.call_tool,
            )
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp trusted stop failed: {exc}"}

    def connector(self, server: str) -> dict | None:
        """Resolve by connector id first, then by exact display name.

        Allowlist-filtered here rather than in each of the six RPC entry
        points: this is the single lookup all of them share, and the launch
        config is built out of the row it returns. A connector this specialist
        may not reach therefore cannot have its process started — there is no
        command to start it with, which is stronger than refusing at each call
        site and forgetting one. Reported as absent rather than refused, so a
        distinct refusal cannot be used to enumerate what exists.
        """
        connector = self.store.get_connector(server)
        if connector:
            return connector if self._permits(connector) else None
        for candidate in self.store.list_connectors():
            if candidate.get("name") == server:
                return candidate if self._permits(candidate) else None
        return None

    def _config(self, connector: dict) -> dict:
        # One factory is shared with the Web routes so an Agent and the
        # dedicated DataPro UI cannot drift onto different transports or
        # credential paths.  Custom connectors retain the existing stdio
        # config; only the fixed managed connector receives authenticated HTTP.
        from openai4s.datapro import connector_runtime_config

        config = connector_runtime_config(self.store, connector)
        workspace = str(self._workspace()) if self._workspace is not None else None
        return confine_bundled_connector(config, connector, workspace=workspace)

    def list(self) -> list:
        """Return the public projection of enabled, permitted connectors only.

        The catalogue is filtered as well as the call. A name the agent can see
        is a name it will ask for, and this listing is what the model's
        connector catalogue is built from: gating only the invocation would
        still advertise every connector on the host to a specialist restricted
        to one, and an advertised-but-unreachable name is both a leak and a
        dead end.
        """
        return [
            {
                "id": connector["connector_id"],
                "name": connector["name"],
                "description": connector.get("description"),
            }
            for connector in self.store.list_connectors()
            if connector.get("enabled") and self._permits(connector)
        ]

    def tools(self, server: str) -> Any:
        """List tools on an enabled connector.

        Zero-spawn when disabled. `call` already refused a disabled connector,
        but discovery did not — and discovery is what launches the process, so
        an agent could make the host run a command out of a connector row the
        user had explicitly turned off. `enabled` is a user control; it has to
        gate the spawn, not just the invocation.
        """
        manager_factory = self._resolve_manager_factory()
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": _disabled(server)}
        if connector["connector_id"] == "volcengine-datapro":
            from openai4s import datapro

            # Answer the managed connector's discovery locally.  ``mcp_tools``
            # carries ``requires_approval = False``, decided when discovery could
            # only fork/exec a locally configured binary; over the managed HTTP
            # transport it opened an authenticated session that put the user's
            # live key on the wire with no gate, and told the model whether that
            # key was valid.  The answer is fixed anyway -- the reply was
            # filtered down to this single tool.
            return {"tools": [datapro.tool_descriptor()]}
        config = self._config(connector)
        try:
            tools = manager_factory().list_tools(
                connector["connector_id"],
                config,
            )
            return {"tools": tools}
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp tools failed: {exc}"}

    def call(self, spec: dict) -> Any:
        """Call one tool on an enabled connector."""
        manager_factory = self._resolve_manager_factory()
        server = spec.get("server")
        tool = spec.get("tool")
        args = spec.get("args") or {}
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": f"connector {server!r} is disabled"}
        if connector["connector_id"] == "volcengine-datapro":
            from openai4s import datapro

            if tool != "dataPro_search":
                return {"error": "volcengine-datapro only permits dataPro_search"}
            if not isinstance(args, dict) or set(args) != {"query"}:
                return {"error": "dataPro_search requires exactly one string query"}
            try:
                args = {"query": datapro.validate_query(args.get("query"))}
            except ValueError as error:
                return {"error": str(error)}
        config = self._config(connector)
        try:
            manager = manager_factory()
            if _looks_like_mhs_connector(connector):
                # The MHS route is governed at the same seam the generic path
                # uses: the transport below is this connector's real manager
                # call, not a second connector.  Non-MHS connectors and the
                # non-capability MHS tools fall through unchanged.
                hostroute = self._mhs_hostroute()
                if hostroute is None:
                    # An MHS row without its integration cannot be governed.
                    # Running it as an ordinary connector would silently drop
                    # the journal/ledger contract, so fail closed instead.
                    return {
                        "error": "the MHS integration is not importable; refusing "
                        f"to run MHS connector {server!r} ungoverned"
                    }
                if tool == "mhs__estop":
                    return hostroute.trusted_emergency_stop(
                        connector,
                        config,
                        spec,
                        call_tool=manager.call_tool,
                    )
                # The adapter also returns None when its discovery fails.
                # Resolve descriptors here so that failure cannot fall through
                # to a command without its journal and ledger. The adapter
                # consumes the same successful snapshot without a second RPC.
                tools = manager.list_tools(connector["connector_id"], config)
                governed = hostroute.governed_call(
                    connector,
                    config,
                    spec,
                    call_tool=manager.call_tool,
                    list_tools=lambda _server, _config: tools,
                )
                if governed is not None:
                    return governed
            secret_before = ""
            if connector["connector_id"] == "volcengine-datapro":
                secret_before = datapro.resolve_agent_plan_key(self.store)
            result = manager.call_tool(
                connector["connector_id"],
                config,
                tool,
                args,
            )
            if connector["connector_id"] == "volcengine-datapro":
                secret_after = datapro.resolve_agent_plan_key(self.store)
                safe = datapro.redact_mcp_result(result, secret_before)
                if secret_after and secret_after != secret_before:
                    safe = datapro.redact_secret(safe, secret_after)
                receipt = datapro.index_successful_search(
                    self.store,
                    query=args["query"],
                    result=safe,
                    frame_id=self._frame_id(),
                    secrets=(secret_before, secret_after),
                )
                if receipt is not None:
                    safe["index"] = receipt
                return safe
            return result
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp_call({server}.{tool}) failed: {exc}"}

    def resources(self, spec: dict) -> Any:
        """List resource metadata on an enabled connector. Zero-spawn when
        disabled — see :meth:`tools`."""

        manager_factory = self._resolve_manager_factory()
        server = spec.get("server")
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": _disabled(server)}
        if _datapro_tool_only(connector):
            return _datapro_narrow_error()
        try:
            return manager_factory().list_resources(
                connector["connector_id"],
                self._config(connector),
                spec.get("cursor"),
            )
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp resources failed: {exc}"}

    def read_resource(self, spec: dict) -> Any:
        """Read one resource from an enabled connector."""

        manager_factory = self._resolve_manager_factory()
        server = spec.get("server")
        uri = spec.get("uri")
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": f"connector {server!r} is disabled"}
        if _datapro_tool_only(connector):
            return _datapro_narrow_error()
        try:
            return manager_factory().read_resource(
                connector["connector_id"],
                self._config(connector),
                uri,
            )
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp resource read({server}:{uri}) failed: {exc}"}

    def prompts(self, spec: dict) -> Any:
        """List prompt metadata on an enabled connector. Zero-spawn when
        disabled — see :meth:`tools`."""

        manager_factory = self._resolve_manager_factory()
        server = spec.get("server")
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": _disabled(server)}
        if _datapro_tool_only(connector):
            return _datapro_narrow_error()
        try:
            return manager_factory().list_prompts(
                connector["connector_id"],
                self._config(connector),
                spec.get("cursor"),
            )
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp prompts failed: {exc}"}

    def get_prompt(self, spec: dict) -> Any:
        """Render one named prompt from an enabled connector."""

        manager_factory = self._resolve_manager_factory()
        server = spec.get("server")
        name = spec.get("name")
        connector = self.connector(server)
        if not connector:
            return {"error": f"connector {server!r} not found"}
        if not connector.get("enabled"):
            return {"error": f"connector {server!r} is disabled"}
        if _datapro_tool_only(connector):
            return _datapro_narrow_error()
        try:
            return manager_factory().get_prompt(
                connector["connector_id"],
                self._config(connector),
                name,
                spec.get("arguments"),
            )
        except Exception as exc:  # noqa: BLE001 - preserve host soft-fail contract
            return {"error": f"mcp prompt get({server}.{name}) failed: {exc}"}


def call_step_request(spec: Mapping[str, Any]) -> str:
    """``example.calc(expression="1376 + 4")``: the call, as the card shows it.

    The card showed only the result, so a reader could not tell what a
    connector had been asked (CHAT-7). Bounded: an argument can be a file.
    """

    args = spec.get("args")
    rendered = ", ".join(
        f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
        for key, value in (args.items() if isinstance(args, Mapping) else ())
    )
    return f"{spec.get('server')}.{spec.get('tool')}({rendered})"[:600]


def call_step_output(result: Any) -> tuple[dict[str, Any], str]:
    """(card output, one-line summary) for a finished connector call.

    A tool result is ``{"is_error", "text", "raw"}``; the card printed that
    whole envelope as JSON. Its text is the answer, and a short one is also
    the summary.
    """

    if not isinstance(result, Mapping) or not isinstance(result.get("text"), str):
        return ({"result": _clip(result, 2000)}, "done")
    text = result["text"].strip()
    line = " ".join(text.split())
    summary = line if 0 < len(line) <= 80 else "done"
    # R1-REV-16: whether the connector reported an error, ahead of its text;
    # after 2,000 characters of it, a bounded reader never saw the flag.
    return ({"is_error": bool(result.get("is_error")), "result": text[:2000]}, summary)


def _clip(value: Any, limit: int) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= limit:
        return text
    # A limit below one leaves no room even for the marker.
    return text[: limit - 1] + "…" if limit >= 1 else ""


__all__ = ["MCPService", "call_step_output", "call_step_request"]
