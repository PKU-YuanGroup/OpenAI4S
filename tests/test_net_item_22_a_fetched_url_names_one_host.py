"""Item 22: a URL with a ``*`` in its host is refused before any card.

A rule for ``web_fetch`` or ``web_download`` is a glob, and the approval card
offers the host of a call as the rule to remember (``webtools.rule_target``).
A URL was not refused for a ``*`` in its host: ``http://*.example/x`` was a
call for the host ``*.example`` and ``https://*/x`` one for ``*``. Under
egress mode ``ask`` the domain card named that text, a download's own card
did too, and "always allow" saved a rule for every host it matches. No one
host was ever requested for it.

Now such a URL is refused for the way it is written, as a user name before
the host or a port that is none is (R9-CARD-2), before anything is asked,
resolved or dialled: typed, or in escapes (``%2A``), for the first URL and
for a redirect, and whatever route the fetch would have gone by. A ``*`` in
a path or a query is part of the request, as before.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``.
"""

from __future__ import annotations

import pytest

from openai4s import egress, webtools
from openai4s.tools.registry import get_tool_by_host_method
from tests import test_r9_card_no_card_for_a_url_no_request_is_made_for as unsent
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card

scene = card.scene
any_port = card.any_port
host = card.host

CARD = card.CARD
#: What the refusal says.
ONE_HOST = "host has a '*' in it"

#: ``the URL, the host the card named for it``.
WILDCARD_HOSTS = {
    "a_wildcard_label": ("http://*.example/x", "*.example"),
    "a_wildcard_alone": ("https://*/x", "*"),
    "in_escapes": ("http://%2A.example/x", "*.example"),
    "inside_a_label": ("https://a*b.example/", "a*b.example"),
    "with_a_port": ("https://*.example.org:8443/x", "*.example.org"),
    "no_scheme": ("*.example.org/data", "*.example.org"),
}


def test_the_card_would_have_named_a_wildcard(host):
    """What the rules read in each, under ``ask``: the host a card was
    raised for."""

    for url, named in WILDCARD_HOSTS.values():
        assert egress.ask_host_for_call("web_fetch", [{"url": url}]) == named, url


@pytest.mark.parametrize("form", list(WILDCARD_HOSTS))
def test_it_is_refused_for_the_way_it_is_written(form):
    url, _named = WILDCARD_HOSTS[form]

    with pytest.raises(webtools.UnsupportedURL) as refused:
        webtools.refuse_as_written(url)

    assert ONE_HOST in str(refused.value)
    assert "example" not in str(refused.value)
    for method in ("web_fetch", "web_download"):
        assert ONE_HOST in egress.unsent_for_call(method, [{"url": url}])


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(WILDCARD_HOSTS))
def test_no_card_is_raised_and_nothing_is_dialled(host, any_port, form, method):
    url, _named = WILDCARD_HOSTS[form]
    frame = f"frame-wildcard-{form}-{method}"
    host.frame_id = frame

    result = host(method, [unsent._arguments(method, url)])

    assert ONE_HOST in result["error"]
    assert "Permission denied" not in result["error"]
    assert card._cards(host, frame) == []
    assert any_port.asked == []
    assert any_port.dialled == []


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(WILDCARD_HOSTS))
def test_the_refusal_is_the_tools_own(host, any_port, form, method):
    url, _named = WILDCARD_HOSTS[form]
    host.frame_id = f"frame-wildcard-words-{form}-{method}"
    arguments = unsent._arguments(method, url)

    own = get_tool_by_host_method(method).execute(host._tool_context, arguments)

    assert host(method, [arguments]) == own
    assert set(own) == {"error"}


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
def test_a_user_at_the_page_is_not_asked_and_nothing_is_saved(host, any_port, method):
    url, _named = WILDCARD_HOSTS["a_wildcard_label"]
    frame = f"frame-wildcard-card-{method}"
    host.frame_id = frame

    cards, result = unsent._with_a_user_who_approves(
        host, frame, lambda: host(method, [unsent._arguments(method, url)])
    )

    assert cards == []
    assert ONE_HOST in result["error"]
    assert not egress.granted_domains()
    for tool in (CARD, method):
        assert [
            rule["pattern"]
            for rule in host.store.get_permission_rules_for_tool(tool)
            if "*" in rule["pattern"]
            and rule["tool"] == tool
            and rule["pattern"] != "*"
        ] == []


def test_a_rule_that_allows_every_fetch_does_not_let_it_through(host, any_port):
    frame = "frame-wildcard-ruled"
    host.frame_id = frame
    for tool in (CARD, "web_fetch"):
        host.store.set_permission_rule(
            scope="global", tool=tool, pattern="*", decision="allow"
        )

    result = host("web_fetch", [{"url": "https://*/x"}])

    assert ONE_HOST in result["error"]
    assert any_port.dialled == []


def test_it_is_not_handed_to_another_route(host, any_port):
    """The Ollama web tools would read the URL their own way."""

    frame = "frame-wildcard-elsewhere"
    host.frame_id = frame
    host._ollama_web_service = elsewhere = unsent._Elsewhere()

    cards, result = unsent._with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": "http://*.example/x"}])
    )

    assert cards == []
    assert ONE_HOST in result["error"]
    assert elsewhere.fetched == []


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize(
    "location", ["http://*.second.example:{port}/x", "http://%2A:{port}/x"]
)
def test_a_redirect_to_such_a_host_is_refused_without_a_card(
    host, any_port, method, location
):
    any_port.redirects["/go"] = location.format(port=any_port.port).encode("ascii")
    frame = f"frame-wildcard-hop-{method}-{location[7:9]}"
    host.frame_id = frame
    if method == "web_download":
        host.store.set_permission_rule(
            scope="conversation",
            scope_id=frame,
            tool="web_download",
            pattern="*",
            decision="allow",
        )

    cards, result = unsent._with_a_user_who_approves(
        host,
        frame,
        lambda: host(
            method,
            [unsent._arguments(method, f"http://first.example:{any_port.port}/go")],
        ),
    )

    assert [target for _tool, target in cards if target != "first.example"] == []
    assert ONE_HOST in result["error"]
    assert [hit[1] for hit in any_port.hits] == ["/go"]
    assert card._names(any_port) == {"first.example"}


def test_a_star_in_a_path_is_requested_as_before(host, any_port):
    frame = "frame-wildcard-path"
    host.frame_id = frame
    url = f"http://first.example:{any_port.port}/a*b?c=*"

    cards, result = unsent._with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": url}])
    )

    assert cards == [(CARD, "first.example")]
    assert "error" not in result, result
    assert [hit[1] for hit in any_port.hits] == ["/a*b?c=*"]
