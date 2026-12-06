"""A network request's card names the host each answer to it remembers.

``request_network_access(domain=".com")``: the card asked about ``.com``,
and "always allow" stored the rule ``com`` -- a rule for that name and every
name below it, so the card read one text and the person's answer opened
every ``.com`` host without another card. The same with ``。com。。``,
``..com`` and ``。a.com。。`` (an input method's full stop is a dot): a leading
dot stays in the host a request is read as, and a rule reads it as "this
name and below" and drops it.

Now a request is refused, before any card, unless the rule each answer
would store, as an allow and as a deny, is the host the card names.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.storage.permissions import network_rule_text
from openai4s.tools.network_access import (
    RequestNetworkAccessTool,
    requested_host_refusal,
)

DECISIONS = ("allow", "deny")


def _card(domain: str) -> str:
    return RequestNetworkAccessTool().permission_target({"domain": domain})


@pytest.mark.parametrize(
    "domain",
    [
        ".com",
        "。com。。",
        "..com",
        "。a.com。。",
        ".example.org",
        " .example.org.",
        "．example.org",
    ],
)
def test_a_card_that_would_remember_another_host_is_not_raised(domain):
    assert requested_host_refusal({"domain": domain}) is not None


@pytest.mark.parametrize(
    ("domain", "host"),
    [
        ("example.org", "example.org"),
        ("Example.ORG.", "example.org"),
        ("https://Example.Org:8443/a?b", "example.org"),
        ("example.org。", "example.org"),
        ("bücher.example", "xn--bcher-kva.example"),
        ("192.0.2.1:80", "192.0.2.1"),
        ("[2001:DB8:0:0:0:0:0:1]:443", "2001:db8::1"),
        ("::ffff:192.0.2.1", "192.0.2.1"),
        ("localhost", "localhost"),
    ],
)
def test_a_host_is_asked_about_and_remembered_as_itself(domain, host):
    assert requested_host_refusal({"domain": domain}) is None
    assert _card(domain) == host
    for decision in DECISIONS:
        assert network_rule_text(host, decision) == host


_PIECES = [
    *["a", "com", "example", "org", "192", "0", "2001", "db8", "xn--", "-"],
    *[".", ".", "．", "。", "｡", "﹒", "․"],
    *[":", "443", "*", "[", "]", "/", "@", " ", "\xad", "​"],
]


@given(st.lists(st.sampled_from(_PIECES), min_size=1, max_size=7))
def test_every_card_raised_names_the_rule_each_answer_stores(pieces):
    """P: for every domain a request is not refused for, the card's host is
    the text an allow and a deny for it are stored under."""

    domain = "".join(pieces)
    if requested_host_refusal({"domain": domain}) is not None:
        return
    card = _card(domain)
    for decision in DECISIONS:
        assert network_rule_text(card, decision) == card, (decision, card)
