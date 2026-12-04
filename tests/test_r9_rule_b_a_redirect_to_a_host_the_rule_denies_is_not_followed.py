"""R9-RULE-2: a redirect to a host the tool's rule denies is not followed.

A deny written for ``web_fetch`` or ``web_download`` was asked about the
first URL of a call, and about no other. A server the rule lets through can
answer with a ``Location``, and the request went on to the host that names:
the one the rule denies too. With the network rules off nothing else is
asked about a hop, and under ``ask`` a hop to a host that is approved, or in
a category that is switched on, is followed.

Now every hop of a redirect is asked of the tool's rule as the first URL is,
by the text R9-RULE-1 gives it, and a hop the rule denies is not followed.
An ask is for the call: it is asked about the first URL and not again for a
hop.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``: every name is
answered with one address, and a socket connects only to the stand-in.
"""

from __future__ import annotations

import pytest

from openai4s import egress, webtools
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card

scene = card.scene
any_port = card.any_port
host = card.host

CARD = card.CARD
TOOLS = ("web_fetch", "web_download")

#: A ``Location`` that names the host the rule denies, the ways one can.
LOCATIONS = {
    "as_the_rule_names_it": "http://plain.example:{port}/x",
    "after_a_scheme_in_capitals": "HTTP://PLAIN.Example:{port}/x",
    "with_a_dot_after_it": "http://plain.example.:{port}/x",
    "with_www": "http://www.plain.example:{port}/x",
    "with_an_escaped_letter": "http://pl%61in.example:{port}/x",
    "on_its_schemes_own_port": "http://plain.example/x",
    "with_no_scheme": "//plain.example:{port}/x",
}


def _rule(disp, tool: str, pattern: str, decision: str, **scope) -> None:
    disp.store.set_permission_rule(
        scope=scope.get("scope", "global"),
        scope_id=scope.get("scope_id", ""),
        tool=tool,
        pattern=pattern,
        decision=decision,
    )


def _set_up(disp, monkeypatch, mode: str, tool: str, frame: str) -> None:
    """The network rules let every host of the scenario through, and the
    tool's rule lets through all but ``plain.example``."""

    monkeypatch.setenv("OPENAI4S_EGRESS", mode)
    _rule(disp, CARD, "*.example", "allow")
    _rule(disp, tool, "*", "allow")
    _rule(disp, tool, "plain.example", "deny")
    disp.frame_id = frame


def _paths(seen) -> list[str]:
    return [path for _method, path, _host in seen.hits]


@pytest.mark.parametrize("mode", ["off", "ask"])
@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", list(LOCATIONS))
def test_a_redirect_to_a_host_the_rule_denies_is_not_followed(
    host, any_port, monkeypatch, mode, tool, form
):
    _set_up(host, monkeypatch, mode, tool, f"frame-rule2-{mode}-{tool}-{form}")
    port = any_port.port
    any_port.redirects["/go"] = LOCATIONS[form].format(port=port).encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    refusal = result["error"]
    assert "Permission denied" in refusal and "redirected" in refusal, refusal
    assert "'plain.example" in refusal and tool in refusal, refusal
    assert _paths(any_port) == ["/go"]
    assert card._names(any_port) == {"first.example"}


@pytest.mark.parametrize("tool", TOOLS)
def test_a_later_hop_is_asked_of_the_rule_too(host, any_port, monkeypatch, tool):
    _set_up(host, monkeypatch, "off", tool, f"frame-rule2-chain-{tool}")
    port = any_port.port
    any_port.redirects["/go"] = f"http://middle.example:{port}/on".encode()
    any_port.redirects["/on"] = f"http://plain.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "redirected" in result["error"], result
    assert _paths(any_port) == ["/go", "/on"]
    assert card._names(any_port) == {"first.example", "middle.example"}


@pytest.mark.parametrize("mode", ["off", "ask"])
@pytest.mark.parametrize("tool", TOOLS)
def test_a_redirect_to_another_host_is_followed_as_before(
    host, any_port, monkeypatch, mode, tool
):
    _set_up(host, monkeypatch, mode, tool, f"frame-rule2-open-{mode}-{tool}")
    port = any_port.port
    any_port.redirects["/go"] = f"http://second.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "error" not in result, result
    assert _paths(any_port) == ["/go", "/x"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_that_names_a_port_stops_a_hop_to_that_port_alone(
    host, any_port, monkeypatch, tool
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    _rule(host, tool, "*", "allow")
    _rule(host, tool, "plain.example:8443", "deny")
    host.frame_id = f"frame-rule2-port-{tool}"
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()
    any_port.redirects["/to"] = b"http://plain.example:8443/y"

    followed = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])
    stopped = host(tool, [{"url": f"http://first.example:{port}/to", "path": "b.bin"}])

    assert "error" not in followed, followed
    assert "redirected" in stopped["error"], stopped
    assert _paths(any_port) == ["/go", "/x", "/to"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_for_the_conversation_stops_a_hop_of_that_conversation(
    host, any_port, monkeypatch, tool
):
    """The hop is asked in the scope the first URL was."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    frame = f"frame-rule2-scope-{tool}"
    _rule(host, tool, "*", "allow")
    _rule(host, tool, "plain.example", "deny", scope="conversation", scope_id=frame)
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()

    host.frame_id = frame
    stopped = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])
    host.frame_id = f"frame-rule2-other-{tool}"
    followed = host(tool, [{"url": f"http://first.example:{port}/go", "path": "b.bin"}])

    assert "redirected" in stopped["error"], stopped
    assert "error" not in followed, followed
    assert _paths(any_port) == ["/go", "/go", "/x"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_for_the_project_stops_a_hop_of_a_sub_agent_in_it(
    host, any_port, monkeypatch, tool
):
    """The rule of a sub-agent's call is its conversation's and that
    conversation's project's, as it is for the first URL."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    store = host.store
    root = store.new_frame(kind="turn", project_id="work")
    child = store.new_frame(parent_id=root, kind="delegate", name="general", depth=1)
    elsewhere = store.new_frame(kind="turn", project_id="other")
    _rule(host, tool, "*", "allow")
    _rule(host, tool, "plain.example", "deny", scope="project", scope_id="work")
    _rule(host, tool, "second.example", "deny", scope="conversation", scope_id=root)
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()
    any_port.redirects["/on"] = f"http://second.example:{port}/y".encode()

    answers = {}
    for frame, name in ((child, "child"), (elsewhere, "elsewhere")):
        host.frame_id = frame
        for path in ("/go", "/on"):
            answers[name, path] = host(
                tool, [{"url": f"http://first.example:{port}{path}", "path": "a.bin"}]
            )

    assert "redirected" in answers["child", "/go"]["error"], answers
    assert "redirected" in answers["child", "/on"]["error"], answers
    assert "error" not in answers["elsewhere", "/go"], answers
    assert "error" not in answers["elsewhere", "/on"], answers
    assert _paths(any_port) == ["/go", "/on", "/go", "/x", "/on", "/y"]


@pytest.mark.parametrize("tool", TOOLS)
def test_an_ask_is_not_asked_again_for_a_hop(host, any_port, monkeypatch, tool):
    """An ask is answered for the call, at its first URL. Nobody is at the
    page here: asked again, the hop would be refused."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    _rule(host, tool, "*", "allow")
    _rule(host, tool, "plain.example", "ask")
    frame = f"frame-rule2-ask-{tool}"
    host.frame_id = frame
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "error" not in result, result
    assert _paths(any_port) == ["/go", "/x"]
    assert host.store.list_permission_requests(root_frame_id=frame) == []


@pytest.mark.parametrize("tool", TOOLS)
def test_no_card_is_raised_for_a_hop_the_rule_denies(host, any_port, monkeypatch, tool):
    """Under ``ask`` a hop to a host outside the categories raises the domain
    card (R1-NET-3). The tool's deny is asked first: nobody is asked to
    approve a host the request is not going to."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    frame = f"frame-rule2-card-{tool}"
    _rule(host, CARD, "first.example", "allow")
    _rule(host, tool, "*", "allow")
    _rule(host, tool, "plain.example", "deny")
    host.frame_id = frame
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "standing 'deny' permission rule" in result["error"], result
    assert card._cards(host, frame) == []
    assert _paths(any_port) == ["/go"]


@pytest.mark.parametrize("tool, other", [TOOLS, TOOLS[::-1]])
def test_a_deny_for_the_other_tool_stops_no_hop_of_this_one(
    host, any_port, monkeypatch, tool, other
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    _rule(host, tool, "*", "allow")
    _rule(host, other, "plain.example", "deny")
    host.frame_id = f"frame-rule2-other-tool-{tool}"
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "error" not in result, result
    assert _paths(any_port) == ["/go", "/x"]


@pytest.mark.parametrize("tool", TOOLS)
def test_the_refusal_names_the_hop_as_a_rule_is_asked_about_it(
    host, any_port, monkeypatch, tool
):
    """The text a rule is asked about (R9-RULE-1): the host, and the port
    where that is not the scheme's own."""

    _set_up(host, monkeypatch, "off", tool, f"frame-rule2-text-{tool}")
    port = any_port.port
    any_port.redirects["/go"] = f"HTTP://WWW.Plain.Example.:{port}/x?y#z".encode()
    any_port.redirects["/to"] = b"http://plain.example/x"

    with_a_port = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a"}])
    without = host(tool, [{"url": f"http://first.example:{port}/to", "path": "b"}])

    assert with_a_port["error"] == (
        "Permission denied: the request was redirected to "
        f"'plain.example:{port}', which was not followed: {tool} to it is "
        "blocked by a standing 'deny' permission rule"
    )
    assert "redirected to 'plain.example', which" in without["error"], without


def test_each_url_of_a_batch_is_a_fetch_whose_redirects_are_asked(
    host, any_port, monkeypatch
):
    """``web_fetch_many`` with URLs serves each as a ``web_fetch`` of its
    own: the rule is that call's, and so is what refuses its redirects."""

    _set_up(host, monkeypatch, "off", "web_fetch", "frame-rule2-many")
    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()
    any_port.redirects["/on"] = f"http://second.example:{port}/y".encode()

    result = host(
        "web_fetch_many",
        [
            {
                "urls": [
                    f"http://first.example:{port}/go",
                    f"http://first.example:{port}/on",
                ]
            }
        ],
    )

    stopped, followed = result["results"]
    assert "standing 'deny' permission rule" in stopped["error"], stopped
    assert "error" not in followed, followed
    assert _paths(any_port) == ["/go", "/on", "/y"]


def test_every_hop_is_asked_of_the_refuser_and_before_the_decider(monkeypatch):
    """``egress.check_redirect_hop``: a hop that needs no approval, and one
    to a host already decided, are asked of the refuser too; one it refuses
    is not asked of the decider."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    egress.reset_grants()
    asked: list[tuple[str, str]] = []

    def refuse(url: str) -> None:
        asked.append(("refuse", url))
        if "closed" in url:
            raise egress.EgressBlocked("not followed")

    def decide(named: str) -> None:
        asked.append(("decide", named))

    listed = "https://pypi.org/simple/"
    assert egress.hop_access(listed) == "allowed"
    assert egress.hop_access("http://closed.example/x") == "needs approval"
    with egress.redirect_hops_decided_by(decide, refuse):
        egress.check_redirect_hop(listed, set())
        egress.check_redirect_hop("http://open.example/x", {"open.example"})
        egress.check_redirect_hop("http://open.example/y", set())
        with pytest.raises(egress.EgressBlocked, match="not followed"):
            egress.check_redirect_hop("http://closed.example/x", set())

    assert asked == [
        ("refuse", listed),
        ("refuse", "http://open.example/x"),
        ("refuse", "http://open.example/y"),
        ("decide", "open.example"),
        ("refuse", "http://closed.example/x"),
    ]


def test_a_refuser_is_the_rule_of_the_call_that_bound_it(monkeypatch):
    """A binding inside the block clears the outer one, as it does for the
    decider, and the outer one stands again after it."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    asked: list[str] = []
    hop = "http://plain.example/x"

    with egress.redirect_hops_decided_by(None, asked.append):
        egress.check_redirect_hop(hop)
        with egress.redirect_hops_decided_by(None):
            egress.check_redirect_hop(hop)
        egress.check_redirect_hop(hop)
    egress.check_redirect_hop(hop)

    assert asked == [hop, hop]


def test_a_fetch_asked_for_directly_follows_as_before(any_port):
    """No rule is the tool's where no Host serves the call."""

    port = any_port.port
    any_port.redirects["/go"] = f"http://plain.example:{port}/x".encode()

    result = webtools.web_fetch(f"http://first.example:{port}/go")

    assert result["url"] == f"http://plain.example:{port}/x"
    assert _paths(any_port) == ["/go", "/x"]
