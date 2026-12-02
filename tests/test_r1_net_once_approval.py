"""R1-NET-1: "Allow once" on a Cell's egress card is once, not the session.

The card a Cell's held request raises (H-62) offers the same scopes as every
other approval, starts at "once", and says of it "Only this call. Nothing is
saved." The proxy remembered every human answer for the whole session until
the daemon stopped, so one "once" let every later Cell of that session reach
the host with no card, and nothing in Settings -> Permissions showed it or
could take it back. A wider answer is a standing rule the broker already
consults on every ask; remembering it in the proxy as well meant deleting
the rule changed nothing until a restart.

What is pinned here: an approval given once covers the Cell that asked (its
other connections to that host need no second card); the next Cell asks
again; an approval saved as a rule is honoured through the rule, so removing
the rule brings the card back. A refusal stays remembered for the session.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.permissions import broker
from tests.test_h62_egress_ask import world  # noqa: F401  (registers the fixture)
from tests.test_h62_egress_ask import ASKED, _cards, _Kernel, _open, _status, _wait


@pytest.fixture
def env(request):
    """H-62's offline proxy world: injected resolver/connector, real broker."""

    return request.getfixturevalue("world")


def _answer(env, sock, *, allow: bool, scope: str, pattern: str | None = None):
    """Answer the newest card and return the held connection's status line."""

    card = _cards(env["events"])[-1]
    assert broker().resolve(
        card["decision_id"], allow=allow, scope=scope, pattern=pattern
    )
    return _status(sock)


def test_allow_once_covers_the_asking_cell_and_the_next_cell_asks_again(env):
    env["attend"]("root-once")
    kernel = _Kernel("root-once", env["store"], cell="cell-1")
    lease = env["lease_for"](kernel)

    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(env["events"])) == 1)
        assert _answer(env, sock, allow=True, scope="once").startswith("HTTP/1.1 200")
    # The same Cell's next connection to the same host needs no second card.
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 200")
    assert len(_cards(env["events"])) == 1

    # A later Cell of the same session is asked again: "once" saved nothing.
    kernel.executing_cell_id = "cell-2"
    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(
            lambda: len(_cards(env["events"])) == 2
        ), "a later Cell reached the host on an earlier Cell's 'once'"
        assert _answer(env, sock, allow=False, scope="once").startswith("HTTP/1.1 403 ")
    # The process-wide allowlist was never widened by any of it.
    assert ASKED not in egress.granted_domains()


def test_an_approval_saved_as_a_rule_ends_when_the_rule_is_removed(env):
    store = env["store"]
    env["attend"]("root-rule")
    kernel = _Kernel("root-rule", store, cell="cell-1")
    lease = env["lease_for"](kernel)

    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(env["events"])) == 1)
        status = _answer(env, sock, allow=True, scope="conversation", pattern=ASKED)
    assert status.startswith("HTTP/1.1 200")
    rules = [
        rule
        for rule in store.get_permission_rules(
            scope="conversation", scope_id="root-rule"
        )
        if rule.get("tool") == "request_network_access"
    ]
    assert [(rule["pattern"], rule["decision"]) for rule in rules] == [(ASKED, "allow")]

    # The rule answers a later Cell without a card.
    kernel.executing_cell_id = "cell-2"
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 200")
    assert len(_cards(env["events"])) == 1

    # Settings -> Permissions removes the rule: the next Cell is asked again.
    store.delete_permission_rule(rules[0]["rule_id"])
    kernel.executing_cell_id = "cell-3"
    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(
            lambda: len(_cards(env["events"])) == 2
        ), "a removed rule still let the Cell through"
        _answer(env, sock, allow=False, scope="once")


def test_a_refusal_is_still_remembered_for_the_session(env):
    env["attend"]("root-no")
    kernel = _Kernel("root-no", env["store"], cell="cell-1")
    lease = env["lease_for"](kernel)
    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(env["events"])) == 1)
        assert "declined" in _answer(env, sock, allow=False, scope="once")
    kernel.executing_cell_id = "cell-2"
    with _open(lease, f"{ASKED}:443") as sock:
        assert "declined" in _status(sock)
    assert len(_cards(env["events"])) == 1
