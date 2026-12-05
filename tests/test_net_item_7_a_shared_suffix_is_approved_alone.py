"""Item 7: an approval of a shared suffix opens that name alone.

An approval of a host -- a grant left by a card answered "once", or the rule
a card answered "always" saves -- covers that host and the names below it,
and an approval of a name with no dot covers that name alone (R3-NET-4). A
two-level suffix under which unrelated parties each register a site of their
own was approved as an ordinary domain: an approval of ``github.io`` opened
every GitHub Pages site, ``co.uk`` every company in the United Kingdom and
``amazonaws.com`` every bucket and server under it, to the session's Host
tools and to its kernel.

Now a built-in short list (``egress.SHARED_SUFFIXES``, a few dozen of the
most common two-level country suffixes and hosting platforms) names such
suffixes, and an approval of one of them opens that exact name alone. A site
below one (``lab.github.io``) is approved as before and covers the names
below it. A deny is asked about as before.

Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_sessions = _scope._sessions

#: The three the item names: a country suffix and two hosting platforms.
SUFFIXES = ("co.uk", "github.io", "amazonaws.com")


def _always(store, pattern: str, decision: str = "allow") -> str:
    """What the card answered "always" saves."""

    return store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern=pattern,
        decision=decision,
    )


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_a_suffix_approved_once_opens_that_name_alone(daemon, suffix):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)

    _approve_once(a, suffix)

    assert suffix in egress.granted_domains(frame_id=frame_a)
    assert _reach(frame_a, suffix) == (True, True)
    for below in ("site." + suffix, "a.site." + suffix):
        assert _reach(frame_a, below) == (False, False), below


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_a_suffix_approved_always_opens_that_name_alone(daemon, suffix):
    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)

    _always(store, suffix)

    assert _reach(frame_a, suffix) == (True, True)
    for below in ("site." + suffix, "a.site." + suffix):
        assert _reach(frame_a, below) == (False, False), below


def test_a_site_below_a_suffix_still_covers_its_own_names(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)

    _approve_once(a, "lab.github.io")
    _always(store, "group.ac.uk")

    assert _reach(frame_a, "lab.github.io") == (True, True)
    assert _reach(frame_a, "docs.lab.github.io") == (True, True)
    assert _reach(frame_a, "www.group.ac.uk") == (True, True)
    # Its sibling under the suffix is another party's site.
    assert _reach(frame_a, "other.github.io") == (False, False)
    assert _reach(frame_a, "other.ac.uk") == (False, False)


def test_a_name_not_on_the_list_covers_the_names_below_it_as_before(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)

    _approve_once(a, "example.org")
    _always(store, "example.net")

    assert _reach(frame_a, "data.example.org") == (True, True)
    assert _reach(frame_a, "data.example.net") == (True, True)


def test_a_deny_of_a_site_below_a_suffix_still_closes_it(daemon):
    """The names between a host and its grant are asked for a deny as
    before."""

    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, "lab.github.io")
    _always(store, "lab.github.io", "deny")

    assert _reach(frame_a, "docs.lab.github.io") == (False, False)


def test_the_list_is_short_and_spelled_as_a_host_is_read():
    """A few dozen names, each a name below a top label, each written the way
    a request's host and a rule are, and none a built-in category's entry
    (the catalog answers its own hosts before any approval is read)."""

    suffixes = egress.SHARED_SUFFIXES
    assert 24 <= len(suffixes) <= 72
    assert set(SUFFIXES) <= suffixes
    for suffix in suffixes:
        assert "." in suffix, suffix
        assert egress.domain_of(suffix) == suffix, suffix
        assert egress.rule_pattern(suffix) == suffix, suffix
        assert egress.rule_names_host(suffix), suffix
    catalog = {
        egress.domain_of(domain)
        for group in egress.EGRESS_GROUPS
        for key in ("domains", "exact_domains")
        for domain in group.get(key, ())
    }
    assert not catalog & suffixes
