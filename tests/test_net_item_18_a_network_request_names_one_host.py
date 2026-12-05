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

The domain is judged as a client dials it, in ASCII, and as the rule
remembered from its card is stored. ``＊.com.`` (a full-width star) with a
soft hyphen after the last dot is no name the IDNA codec can spell, so the
rules kept it as typed, with no ASCII wildcard in it: its card was raised,
and "always allow" was stored in its ASCII spelling as the glob ``*.com``,
which then approved ``evil.com`` without a card.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools
import threading

import pytest

from openai4s import egress
from openai4s.permissions import broker
from openai4s.storage.permissions import network_rule_refusal, network_rule_text
from openai4s.tools.network_access import (
    RequestNetworkAccessTool,
    requested_host_refusal,
)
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

#: Domains with no ASCII wildcard in them that name no one host once read
#: the way a rule remembered from their card is stored. The IDNA codec spells
#: none of the first six as a host in ASCII (an invisible character after the
#: last dot is an empty label once it goes; a full-width bracket is a
#: bracket to it), so the rules kept each as typed, while a rule is read in
#: its ASCII spelling: "always allow" on the first three was stored as
#: ``*.com`` or ``*.example``. Item 14 does not save the rule of the other
#: four, so only "once" answered their card: ``. .`` is the host ``. `` to
#: the rules, and no host is written that way.
NO_HOST_AS_REMEMBERED = [
    "\uff0a.com.\xad",
    "\uff0a.example.\u200b",
    "\uff0a.example.\ufeff",
    "\ufe61.com.\xad",
    "\uff0a.\xad",
    "\uff3b",
    ". .",
]

#: Of those, the ones "always allow" stored as a glob, with a host each glob
#: then approved without a card.
STORED_AS_A_GLOB = {
    "\uff0a.com.\xad": "evil.com",
    "\uff0a.example.\u200b": "evil.example",
    "\uff0a.example.\ufeff": "evil.example",
}


def _requests(store, frame: str) -> list[dict]:
    root = store.get_frame(frame)["root_frame_id"] or frame
    return store.list_permission_requests(root_frame_id=root)


def _with_a_user_who_approves(disp, frame: str, call):
    """``call`` with a user at the page who answers every card "always".

    Where item 14 does not save the card's rule, the user answers "once",
    so that the call ends rather than wait for the card's deadline.
    """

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
                for scope in ("global", "once"):
                    answer = broker().resolve_result(
                        event["decision_id"],
                        allow=True,
                        scope=scope,
                        store=disp.store,
                        root_frame_id=frame,
                    )
                    if answer.get("code") != "network_rule_refused":
                        break
            worker.join(timeout=0.01)
            if not worker.is_alive():
                break
        assert not worker.is_alive(), "the call did not end"
    finally:
        broker().unregister_channel(frame)
    cards = [event for event in events if event.get("type") == "await_permission"]
    return [event["target"] for event in cards], out.get("result")


@pytest.mark.parametrize("domain", [*NOT_ONE_HOST, *NO_HOST_AS_REMEMBERED], ids=ascii)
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


@pytest.mark.parametrize("domain", [*NOT_ONE_HOST, *NO_HOST_AS_REMEMBERED], ids=ascii)
def test_a_cell_is_refused_the_same_way(daemon, domain):
    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)

    result = a(TOOL, [{"domain": domain, "reason": "fetch everything"}])

    assert set(result) == {"error"}
    assert "is not one host" in result["error"]
    assert _requests(store, frame) == []
    assert egress.granted_domains(frame_id=frame) == frozenset()


@pytest.mark.parametrize("domain", NO_HOST_AS_REMEMBERED, ids=ascii)
def test_a_cell_with_a_user_at_the_page_saves_no_rule(daemon, domain):
    """A user who would answer "always" is not asked from a Cell either."""

    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)

    cards, result = _with_a_user_who_approves(
        a, frame, lambda: a(TOOL, [{"domain": domain}])
    )

    assert cards == []
    assert "is not one host" in result["error"], result
    assert store.get_permission_rules_for_tool(TOOL) == []
    assert egress.granted_domains(frame_id=frame) == frozenset()


@pytest.mark.parametrize(
    ("domain", "later"), sorted(STORED_AS_A_GLOB.items()), ids=ascii
)
def test_no_glob_is_remembered_that_approves_a_later_request(
    daemon, monkeypatch, domain, later
):
    """An "always allow" stored ``*.com``, which approved ``evil.com`` unasked."""

    config, store, _handler = daemon
    a, _b, frame, _frame_b = _sessions(config, store)
    _with_a_user_who_approves(
        a,
        frame,
        lambda: execute_tool_call(a, {"name": TOOL, "arguments": {"domain": domain}}),
    )
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")

    result = a(TOOL, [{"domain": later}])

    assert result.get("ok") is not True, result
    assert not egress.domain_in_allowlist(later, frame_id=frame)


@pytest.mark.parametrize(
    ("domain", "host"),
    [
        ("Example.ORG.", "example.org"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("straße.de", "strasse.de"),
        ("ex\xadample.org", "example.org"),
        ("ｅｘａｍｐｌｅ．ｏｒｇ", "example.org"),
        ("example.org。", "example.org"),
        ("192.0.2.1", "192.0.2.1"),
        ("[2001:db8::1]", "2001:db8::1"),
    ],
    ids=ascii,
)
def test_one_host_written_another_way_is_asked_about_as_before(domain, host):
    """A name the codec spells in ASCII is that host, as it was."""

    assert requested_host_refusal({"domain": domain}) is None
    assert RequestNetworkAccessTool().permission_target({"domain": domain}) == host


def test_every_domain_asked_about_is_remembered_as_one_host():
    """A sweep over parts the request and a rule read apart.

    Full-width and small wildcards and brackets, invisible characters, an
    input method's stops and spaces, around a dot. Where such a domain is
    asked about, its card names an ASCII host, and the rule remembered from
    the card, as an allow and as a deny, names one host and is saved.
    """

    tool = RequestNetworkAccessTool()
    firsts = [
        "",
        "a",
        "*",
        "\uff0a",
        "\ufe61",
        "\uff3b",
        "\uff0e",
        "\u3002",
        "\xad",
        " ",
    ]
    labels = ["com", "a\xad", "\u200b", ""]
    tails = ["", ".", ".\xad", ".\u200b", ".\ufeff", "\xad", " .", "\u3002\u200b"]
    asked: set[str] = set()
    for first, dot, label, tail in itertools.product(
        firsts, (".", "\uff0e"), labels, tails
    ):
        domain = first + dot + label + tail
        if requested_host_refusal({"domain": domain}) is not None:
            continue
        target = tool.permission_target({"domain": domain})
        asked.add(target)
        assert target.isascii(), ascii(domain)
        for decision in ("allow", "deny"):
            stored = network_rule_text(target, decision)
            assert egress.rule_names_host(stored), (ascii(domain), stored)
            assert network_rule_refusal(target, decision) is None, ascii(domain)
    # Not every domain is refused: one host is still asked about.
    assert {"a.com"} <= asked, sorted(asked)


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
