"""Network settings the Settings -> Network page changes while the daemon runs.

``GET /network/settings`` reports them; ``PUT /network/settings`` changes the
fields its body names and answers with the same object as the GET.

* ``egress_mode`` (G-88): the outbound policy for the agent's host-side
  network tools. It used to be read once from ``OPENAI4S_EGRESS`` at start, so
  the page could only hand over a restart command. It is now a stored setting
  read at every request. ``OPENAI4S_EGRESS``, when set, still wins: a PUT that
  would change the mode is refused with ``409 egress_mode_env_locked`` rather
  than saved and silently overridden, and the GET says where the mode comes
  from (``source``: ``env`` / ``setting`` / ``default``).
* ``categories`` (G-87): the allowlist categories, each switched on or off by
  id (``{"categories": {"literature": false}}``), reported with their host
  lists; an unknown id or a non-boolean is ``400 invalid_egress_categories``.
  Under the default mode ``ask`` a page or download outside the enabled
  categories raises the domain approval card.
* ``proxy_url`` / ``conda_channel_alias`` / ``pypi_index_url`` (G-26): what
  package installs and environment builds use (``openai4s.network_prefs``),
  reported under ``install`` with ``env_overrides`` naming a server variable
  that wins over a stored value. A URL with credentials is
  ``400 credentials_in_url``; any other bad URL ``400 invalid_network_url``.
* ``contact_email`` (G-96): sent only to the scholarly APIs that ask for one
  (``network_prefs.CONTACT_RECIPIENTS``), reported under ``contact`` with that
  host list; an address that is not one is ``400 invalid_contact_email``.

A PUT validates every field it names before it writes any. Writes are
instance-wide, so in team mode they are an administrator's
(``team_policy.INSTANCE_CONFIG_PATHS``); members keep the read.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, unquote

from openai4s import egress, network_prefs
from openai4s.server import contract, team_policy
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec(
    "network.settings.get", "GET", r"/network/settings", mutates=False
)
_PUT = contract.RouteSpec(
    "network.settings.put", "PUT", r"/network/settings", mutates=True
)
#: R1-NET-5: take back a process-wide grant (an approved request_network_access).
_REVOKE = contract.RouteSpec(
    "network.grants.revoke", "DELETE", r"/network/grants/([^/]+)", mutates=True
)

#: R3-NET-3: take back one session's grant, and only that session's. A
#: frame-addressed route, dispatched after the gateway's frame scope guard:
#: in team mode a session the caller may not see is 404, and one they may
#: read but not control is refused like any other session mutation.
_REVOKE_SESSION = contract.RouteSpec(
    "network.session_grants.revoke",
    "DELETE",
    r"/frames/([^/]+)/network-grants/([^/]+)",
    mutates=True,
)

ROUTES = contract.validate_routes((_GET, _PUT, _REVOKE, _REVOKE_SESSION))

_PATH = "/network/settings"
_GRANTS_PREFIX = "/network/grants/"

#: R1-NET-5: a saved request_network_access allow rule's scope, as listed.
_RULE_SCOPES = {
    "conversation": "session",
    "project": "saved_rule",
    "global": "saved_rule",
}


def _visible(store: Any, identity: Any, rule_scope: str, scope_id: str) -> bool:
    """Whether a team member may see a grant that belongs to this scope."""

    if identity is None or getattr(identity, "is_admin", False):
        return True
    if rule_scope == "conversation":
        return team_policy.may_use_session(store, identity, scope_id)
    if rule_scope == "project":
        return team_policy.may_read_project(store, identity, scope_id)
    return rule_scope == "global"


def grants_in_effect(store: Any, identity: Any = None) -> list[dict[str, Any]]:
    """R1-NET-5: every network grant in effect, its scope and where it came from.

    ``session`` with no ``rule_id`` (R1-NET-13): an approved
    ``request_network_access`` with no rule saved, bound to the session that
    asked until the daemon stops or it is revoked here, for that session
    alone (``DELETE /frames/{session}/network-grants/{host}``, R3-NET-3; the
    session's own control is the guard). ``process``: a grant
    made with no session at all (an operator's), for every caller.
    ``session`` / ``saved_rule`` with a ``rule_id``: a saved allow rule for
    ``request_network_access`` (conversation; project or global), the whole of
    what an approval with that scope puts in effect, removed through
    ``DELETE /permissions/{rule_id}``. ``once``: an approval given once on a
    running Cell's egress card, which ends with that Cell. In team mode a
    member sees the grants of sessions and projects they may read, and a
    process-wide grant's host without its session.

    ``effect`` (R2-16) says what a row does. ``grant``: its host is reachable.
    ``auto_approve``: a saved rule whose pattern is a glob (``*``,
    ``*.example.org``), which since R2-13 opens no host by itself -- it
    answers a request without a card, and ``host`` holds its pattern. Listed
    as a host in effect it read "every host is allowed", which is not so.
    A rule row names its ``tool``: ``request_network_access``, or ``*`` for
    a rule written for every tool, which answers this tool's card too and
    is always ``auto_approve`` (R3-NET-2). Or a glob this tool's name
    matches (``request_*``): the gate matches a rule's tool the way it
    matches its pattern, and such a rule is a row like one for every tool
    (R6-REV-6).

    ``closed_by_deny: true`` (R3-NET-8) on a ``grant`` row whose host a saved
    deny rule closes wherever the row applies: a deny wins over a grant
    (R3-NET-1) and over an allow rule, so without it the list said a host
    is reachable when every request to it is refused. Absent otherwise.

    A saved rule no request can match (R4-LEAD-2,
    ``egress.rule_matches_nothing``: a pattern of only spaces; a path with no
    scheme such as ``10.0.0.0/8``; a spelling saved before R3-NET-6 and never
    written again; in a rule for every tool, text that names something other
    than a host) is in effect for nothing here and is not a row. Nor is a
    glob that can match no host (R5-REV-7): one with a ``/``, a capital
    letter or an input method's stop in it, or a dot at its end -- judged
    only where that is certain. In a glob with a character class the text
    around the class is judged like any other (R6-REV-9), and what a class
    of two characters or more stands for is not, so ``data/[0-9]*.csv`` is
    no row and ``[a-z]*.example.org`` is one. A rule whose pattern is kept
    as typed -- written for a tool name that covers the card, or saved
    before R3-NET-6 -- is judged the way the gate reads it (R7-REV-3): it
    is a row only if some request can match it both as stored and as a
    network rule is stored. Settings -> Permissions still shows and removes
    every rule.
    """

    grants: list[dict[str, Any]] = []
    for record in egress.grant_records():
        host = str(record["host"])
        root = record.get("root_frame_id")
        visible = bool(root) and _visible(store, identity, "conversation", str(root))
        # R1-NET-13: an approval with no rule behind it is bound to the session
        # that asked; only those who may read that session see it.
        if record.get("scope") == "session" and not visible:
            continue
        entry: dict[str, Any] = {
            "host": host,
            "scope": "session" if record.get("scope") == "session" else "process",
            "source": str(record.get("source") or "request_network_access"),
            "effect": "grant",
            "granted_at": record.get("granted_at"),
            # R3-NET-3: a session's grant is revoked for that session alone.
            "revoke": {
                "method": "DELETE",
                "path": (
                    f"/frames/{quote(str(root), safe='')}/network-grants/{host}"
                    if root
                    else _GRANTS_PREFIX + host
                ),
            },
        }
        if visible:
            entry["root_frame_id"] = str(root)
        if egress.closed_by_deny(host, root_frame_id=str(root or "")):
            entry["closed_by_deny"] = True
        grants.append(entry)
    try:
        # R3-NET-2, R6-REV-6: the rules the card's gate reads for this tool:
        # written for it, for every tool, or for a tool name it matches
        # (``request_*``). Looked up under the first two names alone, a rule
        # that reached the tool through a glob approved every request and
        # was no row here.
        rules = store.get_permission_rules_for_tool("request_network_access")
    except Exception:  # noqa: BLE001 - an unreadable table lists no rules
        rules = []
    for rule in rules:
        rule_scope = str(rule.get("scope") or "")
        scope_id = str(rule.get("scope_id") or "")
        if rule.get("decision") != "allow" or rule_scope not in _RULE_SCOPES:
            continue
        if not _visible(store, identity, rule_scope, scope_id):
            continue
        # An empty pattern is the matcher's "*" (storage/permissions.py).
        pattern = str(rule.get("pattern") or "*")
        # And a rule saved with no tool name is the gate's "every tool".
        tool = str(rule.get("tool") or "*")
        if egress.rule_matches_nothing(pattern):
            # R4-LEAD-2: in effect for nothing here, so not in this list.
            continue
        names_host = tool == "request_network_access" and egress.rule_names_host(
            pattern
        )
        entry = {
            "host": pattern,
            "scope": _RULE_SCOPES[rule_scope],
            "rule_scope": rule_scope,
            "tool": tool,
            "source": "permission rule",
            "effect": "grant" if names_host else "auto_approve",
            "rule_id": str(rule.get("rule_id") or ""),
            "revoke": {"method": "DELETE", "path": f"/permissions/{rule['rule_id']}"},
        }
        if rule_scope == "conversation":
            entry["root_frame_id"] = scope_id
        elif rule_scope == "project":
            entry["project_id"] = scope_id
        if names_host and egress.closed_by_deny(
            pattern,
            root_frame_id=scope_id if rule_scope == "conversation" else "",
            project_id=scope_id if rule_scope == "project" else "",
        ):
            entry["closed_by_deny"] = True
        grants.append(entry)
    from openai4s.security import egress_proxy

    for approval in egress_proxy.cell_approvals_in_effect():
        if not _visible(store, identity, "conversation", approval["root_frame_id"]):
            continue
        grants.append(
            {
                **approval,
                "scope": "once",
                "effect": "grant",
                "source": "approval card (a Cell's egress request)",
                "revoke": None,
            }
        )
    return grants


def settings_body(store: Any, identity: Any = None) -> dict[str, Any]:
    """The GET body: every network setting the page shows."""

    return {
        "egress": egress.egress_mode_state(),
        "categories": egress.category_state(),
        "install": network_prefs.state(store),
        "contact": network_prefs.contact_state(store),
        "grants": grants_in_effect(store, identity),
    }


def _categories(body: dict[str, Any]) -> dict[str, bool]:
    """The validated category switches a PUT asks for (``{}`` when none)."""

    if "categories" not in body:
        return {}
    requested = body.get("categories")
    if not isinstance(requested, dict) or not all(
        isinstance(key, str)
        and key in egress.EGRESS_CATEGORY_IDS
        and isinstance(value, bool)
        for key, value in requested.items()
    ):
        raise GatewayError(
            400,
            "categories must map category ids ("
            + ", ".join(egress.EGRESS_CATEGORY_IDS)
            + ") to true or false",
            "invalid_egress_categories",
        )
    return dict(requested)


def _egress_mode(body: dict[str, Any]) -> str | None:
    """The validated mode a PUT asks for, or ``None`` when it names none."""

    if "egress_mode" not in body:
        return None
    requested = body.get("egress_mode")
    parsed = egress.parse_egress_mode(requested) if isinstance(requested, str) else None
    if parsed is None or parsed not in egress.EGRESS_MODES:
        raise GatewayError(
            400,
            "egress_mode must be one of " + ", ".join(egress.EGRESS_MODES),
            "invalid_egress_mode",
        )
    forced = egress.env_egress_mode()
    if forced is not None and forced != parsed:
        raise GatewayError(
            409,
            f"OPENAI4S_EGRESS={forced} is set for this server and wins over "
            "the Network page; unset it and restart to choose here",
            "egress_mode_env_locked",
        )
    return parsed


def _apply(store: Any, body: dict[str, Any]) -> None:
    """Validate every field the body names, then write them all (or none)."""

    mode = _egress_mode(body)
    switches = _categories(body)
    try:
        staged = network_prefs.validate(body)
    except network_prefs.NetworkPrefError as exc:
        raise GatewayError(400, str(exc), exc.code) from exc
    if mode is not None:
        egress.set_stored_egress_mode(store, mode)
    for category, enabled in switches.items():
        egress.set_category_enabled(store, category, enabled)
    network_prefs.save(store, staged)


def handle(self: Any, method: str, sub: str, store: Any) -> bool:
    """Answer a network-settings route, or report that this group does not own it."""

    path = sub.split("?")[0]
    identity = getattr(self, "_team_identity", None)
    revoke = _REVOKE.match(method, path)
    if revoke:
        host = egress.domain_of(unquote(revoke.group(1)))
        if not host or not egress.revoke_domain(host):
            raise GatewayError(
                404, f"{host or revoke.group(1)!r} is not granted", "grant_not_found"
            )
        self._json(settings_body(store, identity))
        return True
    session_revoke = _REVOKE_SESSION.match(method, path)
    if session_revoke:
        frame_id = unquote(session_revoke.group(1))
        frame = store.get_frame(frame_id)
        root = str((frame or {}).get("root_frame_id") or frame_id)
        host = egress.domain_of(unquote(session_revoke.group(2)))
        if not host or not egress.revoke_session_grant(root, host):
            raise GatewayError(
                404,
                f"{host or session_revoke.group(2)!r} is not granted to this session",
                "grant_not_found",
            )
        self._json(settings_body(store, identity))
        return True
    if path != _PATH:
        return False
    if _GET.match(method, path):
        self._json(settings_body(store, identity))
        return True
    if _PUT.match(method, path):
        body = self._body()
        if not isinstance(body, dict):
            raise GatewayError(400, "body must be a JSON object", "bad_request")
        _apply(store, body)
        self._json(settings_body(store, identity))
        return True
    return False


__all__ = ["ROUTES", "handle", "settings_body"]
