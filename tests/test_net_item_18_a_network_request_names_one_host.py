"""Item 18: a request for network access names one host.

``request_network_access`` asks the user about the host its ``domain`` names,
and a card answered for the session, the project or always saves a rule
whose pattern is that host. The model could name ``*``: the card read ``*``,
and "always allow" saved a rule for every request, which then answered each
request without a card. ``*.example`` the same for every name below it, and
an empty name raised a card for the text as it was sent.

Now a request whose domain is no one host -- a wildcard in it, or no name at
all -- is refused before any card, through the model's tool and from a Cell
alike, whatever rule stands. A person can still write a wildcard as a rule
in Settings -> Permissions, and a request for one host is asked as before.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import threading

import pytest

from openai4s import egress
from openai4s.permissions import broker
from openai4s.tools.registry import execute_tool_call
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_rule_spellings import _post_rule

daemon = _scope.daemon
_sessions = _scope._sessions

TOOL = "request_network_access"

#: Domains that name no one host: a wildcard in the host, or no host at all.
#: (A ``?`` after a name starts a query, as in a URL: ``ex?mple.org`` is the
#: host ``ex``.)
NOT_ONE_HOST = [
    "*",
    "*.example",
    "*.Example.ORG",
    "https://*.example.org/",
    "*.example.org:443",
    "   ",
    "",
    "?",
    "[",
]


def _requests(store, frame: str) -> list[dict]:
    root = store.get_frame(frame)["root_frame_id"] or frame
    return store.list_permission_requests(root_frame_id=root)


def _with_a_user_who_approves(disp, frame: str, call):
    """``call`` with a user at the page who answers every card "always"."""

    events: list[dict] = []
    broker().register_channel(frame, events.append)
    out: dict = {}
    answered: set[str] = set()
    try:
        worker = threading.Thread(target=lambda: out.setdefault("result", call()))
        worker.start()
        for _ in range(1500):
            for event in list(events):
                if event.get("type") != "await_permission":
                    continue
                if event["decision_id"] in answered:
                    continue
                answered.add(event["decision_id"])
                broker().resolve_result(
                    event["decision_id"],
                    allow=True,
                    scope="global",
                    store=disp.store,
                    root_frame_id=frame,
                )
            worker.join(timeout=0.01)
            if not worker.is_alive():
                break
        assert not worker.is_alive(), "the call did not end"
    finally:
        broker().unregister_channel(frame)
    cards = [event for event in events if event.get("type") == "await_permission"]
    return [event["target"] for event in cards], out.get("result")


@pytest.mark.parametrize("domain", NOT_ONE_HOST, ids=ascii)
def test_the_models_tool_refuses_a_domain_that_is_no_one_host(daemon, domain):
    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)

    cards, (observation, ok) = _with_a_user_who_approves(
        a,
        frame,
        lambda: execute_tool_call(a, {"name": TOOL, "arguments": {"domain": domain}}),
    )

    assert ok is False
    if domain:
        assert "is not one host" in observation, observation
        assert "Settings -> Permissions" in observation
    else:
        # The tool's own schema refuses an empty domain first.
        assert "length must be >= 1" in observation, observation
    assert cards == []
    assert _requests(store, frame) == []
    assert store.get_permission_rules_for_tool(TOOL) == []
    assert egress.granted_domains(frame_id=frame) == frozenset()


@pytest.mark.parametrize("domain", NOT_ONE_HOST, ids=ascii)
def test_a_cell_is_refused_the_same_way(daemon, domain):
    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)

    result = a(TOOL, [{"domain": domain, "reason": "fetch everything"}])

    assert set(result) == {"error"}
    assert "is not one host" in result["error"]
    assert _requests(store, frame) == []
    assert egress.granted_domains(frame_id=frame) == frozenset()


def test_a_wildcard_is_refused_beside_a_rule_that_answers_every_request(
    daemon, monkeypatch
):
    """Neither a person's glob rule nor an unattended allow answers it."""

    config, store, handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)
    _post_rule(handler, scope="global", tool=TOOL, pattern="*", decision="allow")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "allow")

    for domain in ("*", "*.example"):
        result = a(TOOL, [{"domain": domain}])
        assert "is not one host" in result["error"], result
    assert egress.granted_domains(frame_id=frame) == frozenset()
    # One host is answered by that rule, as before.
    assert a(TOOL, [{"domain": "Example.ORG"}])["ok"] is True
    assert egress.domain_in_allowlist("example.org", frame_id=frame)


def test_one_host_is_asked_about_as_before(daemon):
    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)

    cards, result = _with_a_user_who_approves(
        a, frame, lambda: a(TOOL, [{"domain": "https://Example.ORG:443/data"}])
    )

    assert cards == ["example.org"]
    assert result["ok"] is True and result["domain"] == "example.org"
    rules = store.get_permission_rules_for_tool(TOOL)
    assert [(rule["pattern"], rule["decision"]) for rule in rules] == [
        ("example.org", "allow")
    ]


@pytest.mark.parametrize("pattern", ["*", "*.example", "*.Example.ORG"])
@pytest.mark.parametrize("decision", ["allow", "ask", "deny"])
def test_a_person_can_still_save_a_wildcard_rule_in_settings(daemon, pattern, decision):
    _config, store, handler = daemon

    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern=pattern, decision=decision
    )

    assert store.get_permission_rule(rule_id)["pattern"] == pattern.lower()
