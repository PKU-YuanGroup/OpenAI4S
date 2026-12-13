"""Human-approved network-policy widening control tool."""

from __future__ import annotations

from typing import Any

from openai4s import egress
from openai4s.tools.base import Tool
from openai4s.tools.contexts import ControlToolContext


class RequestNetworkAccessTool(Tool):
    """Request one durable egress decision; never grants without Host policy."""

    name = "request_network_access"
    host_method = "request_network_access"
    description = "Request human approval for outbound access to one domain."
    parameters = {
        "properties": {
            "domain": {
                "type": "string",
                "minLength": 1,
                "maxLength": 255,
                "description": "Domain only, for example example.org.",
            },
            "reason": {"type": "string", "minLength": 1, "maxLength": 2000},
        },
        "required": ["domain"],
    }
    read_only = False
    dangerous = True
    side_effect_class = "high_risk"
    permission_target_key = "domain"
    resource_key_prefix = "network_policy"
    resource_target_key = "domain"

    def permission_target(self, arguments: Any) -> str:
        """The host as every later ask names it (R1-NET-12).

        A rule remembered from this card is matched against the Host's and
        the kernel proxy's asks, which name the host lower case, without a
        trailing dot or port, in its ASCII form; ``Example.COM.`` remembered
        as written answered none of them.
        """
        target = super().permission_target(arguments)
        return egress.domain_of(target) or target

    def execute(self, runtime: ControlToolContext, arguments: dict) -> dict:
        return runtime.invoke(self.host_method, dict(arguments))


def requested_host_refusal(arguments: Any) -> str | None:
    """Why a request for network access names no one host, or None.

    Item 18: the card asks about the host the request names, and an answer
    for the session, the project or always is saved as a rule with that
    host as its pattern. ``*`` named as the domain raised a card that read
    ``*``, and "always allow" saved a rule that answered every request
    without a card; ``*.example`` the same for every name below it. Such a
    request is refused before any card. A person can still write a glob as
    a rule in Settings -> Permissions.

    The host is judged as a client dials it, in ASCII, and as the rule a
    card for it would remember is stored (:func:`_remembered_as_one_host`).
    ``egress.domain_of`` keeps a name as it was typed where the IDNA codec
    cannot spell it as a host in ASCII, and a rule is read in its ASCII
    spelling. ``＊.com.`` with a soft hyphen after the last dot (an empty
    label to the codec) had no ASCII wildcard in it: it raised a card that
    read it as typed, and "always allow" was stored as the glob ``*.com``.
    """

    raw = arguments.get("domain") if isinstance(arguments, dict) else None
    named = str(raw or "")
    host = egress.domain_of(named)
    if host.isascii() and _remembered_as_one_host(host):
        return None
    return (
        f"request_network_access: the domain {named!r} is not one host, and "
        "nothing was asked. Name the one host to reach (example.org, or an "
        "address such as 192.0.2.1). A rule for several hosts "
        "(*.example.org) is written by a person in Settings -> Permissions, "
        "not approved from a request."
    )


def _remembered_as_one_host(host: str) -> bool:
    """Whether ``host`` names one host, and each rule a card for it would remember does.

    A card answered for the session, the project or always is stored by
    ``network_rule_text``, one way for an allow and another for a deny or
    an ask, and not saved where it would match no request (item 14). A
    host whose rule would not be saved is no host a request goes to:
    ``". ."`` raised a card for ``". "``, which only "once" could answer.

    And each rule is stored as the host the card names. A dot before a name
    stays in the host a request is read as, and a rule reads it as "this
    name and the names below it": ``.com`` raised a card that read ``.com``,
    and "always allow" stored ``com``, a rule for every ``.com`` host.
    """

    from openai4s.storage.permissions import network_rule_refusal, network_rule_text

    return egress.rule_names_host(host) and all(
        network_rule_text(host, decision) == host
        and network_rule_refusal(host, decision) is None
        for decision in ("allow", "deny")
    )


__all__ = ["RequestNetworkAccessTool", "requested_host_refusal"]
