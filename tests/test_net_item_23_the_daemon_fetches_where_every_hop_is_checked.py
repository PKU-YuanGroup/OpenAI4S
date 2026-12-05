"""Item 23: where a deny rule or the network rules apply, the daemon fetches.

With the Ollama web tools configured, a ``web_fetch`` GET for markdown or
plain text is handed to that service. The first URL passes the network
rules, the tool's rules and the card, and the service follows a redirect on
its own side, where neither the network rules nor the tool's deny is asked
about the hop. R9-RULE-2 asked the deny of every hop for a fetch the daemon
makes itself, and said so of this route as the exception.

Now, where a deny rule for ``web_fetch`` stands in the call's scopes (the
conversation, the project, or global; a rule written for every tool too),
or the egress mode is ``allowlist``, ``web_fetch`` does not use the Ollama
route: the daemon fetches the page itself, and every hop is checked. Owner
decision 23 widens that to the egress mode ``ask``, under which a hop to a
host the network rules have not approved raises the card or is refused,
and to a deny rule for ``request_network_access`` in the call's scopes.
Otherwise -- the mode ``off`` and no such deny -- the route is as it was.
The cost is that such a page is converted to markdown by the daemon, not by
that service.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``, with a
stand-in for the Ollama service that records what it is handed.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from tests import test_r9_card_no_card_for_a_url_no_request_is_made_for as unsent
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card
from tests import (
    test_r9_rule_b_a_redirect_to_a_host_the_rule_denies_is_not_followed as rule2,
)

scene = card.scene
any_port = card.any_port
host = card.host

CARD = card.CARD


def _ollama(disp):
    disp._ollama_web_service = route = unsent._Elsewhere()
    return route


def _set_up(disp, monkeypatch, mode: str, frame: str) -> None:
    """Every host of the scenario passes the network rules, and the tool's
    rule lets every page through."""

    monkeypatch.setenv("OPENAI4S_EGRESS", mode)
    rule2._rule(disp, CARD, "*.example", "allow")
    rule2._rule(disp, "web_fetch", "*", "allow")
    disp.frame_id = frame


def _fetch(disp, any_port, **options):
    url = f"http://first.example:{any_port.port}/go"
    return url, disp("web_fetch", [{"url": url, **options}])


def _scope_id(scope: str, frame: str) -> str:
    return {"global": "", "project": "default", "conversation": frame}[scope]


def test_under_off_with_no_deny_the_page_goes_by_ollama_as_before(
    host, any_port, monkeypatch
):
    _set_up(host, monkeypatch, "off", "frame-item23-open-off")
    rule2._rule(host, "web_fetch", "other.example", "ask")
    rule2._rule(host, CARD, "other.example", "ask")
    route = _ollama(host)

    url, result = _fetch(host, any_port)

    assert result == {"url": url, "content": "fetched elsewhere"}
    assert route.fetched == [url]
    assert rule2._paths(any_port) == []


def test_under_ask_the_daemon_fetches_and_asks_about_each_hop(
    host, any_port, monkeypatch
):
    """Owner decision 23: with no deny anywhere, a redirect to a host no rule
    approves raises the card; with nobody to answer it, it is refused."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    rule2._rule(host, CARD, "first.example", "allow")
    rule2._rule(host, "web_fetch", "*", "allow")
    host.frame_id = "frame-item23-ask"
    route = _ollama(host)
    any_port.redirects["/go"] = f"http://plain.example:{any_port.port}/x".encode()

    _url, result = _fetch(host, any_port)

    assert route.fetched == []
    refusal = result["error"]
    assert "redirected" in refusal and "'plain.example'" in refusal, refusal
    assert "not approved" in refusal, refusal
    assert rule2._paths(any_port) == ["/go"]


@pytest.mark.parametrize("mode", ["off", "ask"])
@pytest.mark.parametrize("scope", ["global", "project", "conversation"])
def test_a_deny_for_web_fetch_has_the_daemon_ask_it_of_every_hop(
    host, any_port, monkeypatch, mode, scope
):
    frame = f"frame-item23-deny-{mode}-{scope}"
    _set_up(host, monkeypatch, mode, frame)
    rule2._rule(
        host,
        "web_fetch",
        "plain.example",
        "deny",
        scope=scope,
        scope_id=_scope_id(scope, frame),
    )
    route = _ollama(host)
    any_port.redirects["/go"] = f"http://plain.example:{any_port.port}/x".encode()

    _url, result = _fetch(host, any_port)

    assert route.fetched == []
    refusal = result["error"]
    assert "redirected" in refusal and "'plain.example" in refusal, refusal
    assert rule2._paths(any_port) == ["/go"]


@pytest.mark.parametrize("scope", ["global", "project", "conversation"])
def test_under_off_a_deny_for_request_network_access_has_the_daemon_fetch(
    host, any_port, monkeypatch, scope
):
    """Owner decision 23. Under ``off`` the network rules are asked about no
    fetch of a page, a hop included, so this changes who fetches it."""

    frame = f"frame-item23-network-deny-{scope}"
    _set_up(host, monkeypatch, "off", frame)
    rule2._rule(
        host,
        CARD,
        "plain.example",
        "deny",
        scope=scope,
        scope_id=_scope_id(scope, frame),
    )
    route = _ollama(host)

    _url, result = _fetch(host, any_port)

    assert route.fetched == []
    assert "error" not in result, result
    assert result.get("source") != "ollama"
    assert rule2._paths(any_port) == ["/go"]


@pytest.mark.parametrize("tool", ["*", "request_*", "web_*"])
def test_a_deny_written_for_a_tool_glob_counts(host, any_port, monkeypatch, tool):
    _set_up(host, monkeypatch, "off", f"frame-item23-glob-{tool}")
    rule2._rule(host, tool, "plain.example", "deny")
    route = _ollama(host)

    _url, _result = _fetch(host, any_port)

    assert route.fetched == []
    assert rule2._paths(any_port) == ["/go"]


def test_a_deny_written_for_every_tool_is_asked_of_every_hop(
    host, any_port, monkeypatch
):
    _set_up(host, monkeypatch, "off", "frame-item23-every-tool")
    rule2._rule(host, "*", "plain.example", "deny")
    route = _ollama(host)
    any_port.redirects["/go"] = f"http://plain.example:{any_port.port}/x".encode()

    _url, result = _fetch(host, any_port)

    assert route.fetched == []
    assert "redirected" in result["error"], result


def test_a_page_with_no_redirect_is_fetched_by_the_daemon_where_a_deny_stands(
    host, any_port, monkeypatch
):
    """The cost: the daemon converts the page, not the service."""

    _set_up(host, monkeypatch, "off", "frame-item23-page")
    rule2._rule(host, "web_fetch", "plain.example", "deny")
    route = _ollama(host)

    url, result = _fetch(host, any_port)

    assert route.fetched == []
    assert "error" not in result, result
    assert result.get("source") != "ollama"
    assert rule2._paths(any_port) == ["/go"]


@pytest.mark.parametrize("tool", ["web_fetch", CARD])
def test_a_deny_in_another_session_leaves_the_route_as_it_was(
    host, any_port, monkeypatch, tool
):
    _set_up(host, monkeypatch, "off", "frame-item23-mine")
    rule2._rule(
        host,
        tool,
        "plain.example",
        "deny",
        scope="conversation",
        scope_id="frame-item23-theirs",
    )
    route = _ollama(host)

    url, _result = _fetch(host, any_port)

    assert route.fetched == [url]


def test_under_the_allowlist_the_daemon_fetches_and_the_list_is_asked_of_each_hop(
    host, any_port, monkeypatch
):
    _set_up(host, monkeypatch, "allowlist", "frame-item23-allowlist")
    egress.grant_domain("first.example")
    route = _ollama(host)
    any_port.redirects["/go"] = f"http://second.example:{any_port.port}/x".encode()

    _url, result = _fetch(host, any_port)

    assert route.fetched == []
    assert "egress allowlist" in result["error"], result
    assert "'second.example'" in result["error"], result
    assert rule2._paths(any_port) == ["/go"]


@pytest.mark.parametrize(
    "options",
    [{"format": "html"}, {"method": "HEAD"}, {"user_agent": "probe/1"}],
    ids=["html", "head", "user_agent"],
)
def test_what_never_went_by_ollama_is_fetched_by_the_daemon_as_before(
    host, any_port, monkeypatch, options
):
    _set_up(host, monkeypatch, "off", f"frame-item23-direct-{sorted(options)[0]}")
    route = _ollama(host)

    _url, _result = _fetch(host, any_port, **options)

    assert route.fetched == []
    assert rule2._paths(any_port) == ["/go"]
