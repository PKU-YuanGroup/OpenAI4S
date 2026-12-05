"""Item 14: a network rule that would match no request is not saved.

A rule for ``request_network_access`` is matched against the host a request
goes to, and some texts name no host: ``10.0.0.0/8``, a text of only spaces,
a name with a path (``example.org/data``), an allow that begins with a
bracket that opens no address (``[::1]x``, stored with a literal bracket no
host begins with). Such a rule was saved, and matched nothing. Since
R4-LEAD-2 Settings -> Network leaves it out of what is in effect, and saving
it still did not fail, so whoever wrote it never learned that it does
nothing.

Now saving such a rule is refused: ``POST /permissions`` answers
``400 network_rule_refused`` with a message that names the forms a network
rule takes, and nothing is written. A rule is judged as it would be stored
and as the gate reads it -- an allow where both of its readings must match,
a deny or an ask where any reading may -- so no rule that matches a request
is refused: ``[::1]*`` as a deny still denies every host that begins with
``1`` or ``:``.

An approval card remembers its answer as a rule, under the text typed on it
or the host it asks about. That text is asked about before the answer is
taken: refused, the answer is not recorded, the card stays up, and the call
waits for an answer the card can take. A valid text is remembered as
before. A session package whose network rule matches nothing is imported
without that rule.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools
import threading

import pytest

from openai4s import egress
from openai4s.permissions import PermissionBroker, broker
from openai4s.storage.permissions import (
    NETWORK_RULE_REFUSAL,
    NetworkRuleRefused,
    network_rule_refusal,
    network_rule_text,
)
from tests import test_r1_net_approval_scope as _scope
from tests import test_r7_rev_deny_keeps_its_class as r7
from tests import test_r9_imp_an_imported_deny_is_not_cut_to_an_ask as imp
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look
from tests.test_r3_net_rule_spellings import _post_rule

daemon = _scope.daemon

TOOL = "request_network_access"
DECISIONS = ("allow", "ask", "deny")

#: Texts that name no host, whatever the decision.
NO_HOST = [
    "10.0.0.0/8",
    "192.0.2.0/24",
    "example.org/data",
    "/etc/hosts",
    "data/*.csv",
    "   ",
    "\t",
    "　",
    "\xa0 ",
    "​",
    "。",
    ":",
    "*.",
    "[[]::1]*",
    # A bracket, or an at sign, that a host never holds, whatever the class
    # before it reads as.
    "[::1]]",
    "[::1]@evil.example",
]

#: Texts that name no host as an allow stores them: a bracket group that
#: opens no address is a literal bracket there (R6-REV-4). A deny or an ask
#: keeps it as the character class it was typed as (R7-REV-6).
NO_HOST_AS_AN_ALLOW = ["[::1]x", "[::1]*", "[!:]*"]

#: The forms the refusal names.
FORMS = ("example.org", "*.example.org", "192.0.2.1", "2001:db8::1", "https://")


def _rows(store) -> list[dict]:
    return look._rows(store)


# -- POST /permissions ---------------------------------------------------------


@pytest.mark.parametrize("decision", DECISIONS)
@pytest.mark.parametrize("typed", NO_HOST, ids=ascii)
def test_a_text_that_names_no_host_is_refused_with_the_forms_that_do(
    daemon, typed, decision
):
    _config, store, handler = daemon
    before = _rows(store)

    refused = look._refused(
        handler, scope="global", tool=TOOL, pattern=typed, decision=decision
    )

    assert (refused.code, refused.error_code) == (400, "network_rule_refused")
    assert refused.message == NETWORK_RULE_REFUSAL.format(typed=typed)
    for form in FORMS:
        assert form in refused.message, form
    assert _rows(store) == before


def test_what_settings_sends_for_a_rule_of_only_spaces_is_refused(daemon):
    """Owner decision 14: Settings -> Permissions sends a network rule typed
    as only spaces as it was typed (``PermissionsTab.test.tsx`` pins the
    body). It sent ``*``, which is saved as an allow that answers every
    request with nobody asked."""

    _config, store, handler = daemon
    sent = {"scope": "global", "scope_id": "", "tool": TOOL, "decision": "allow"}

    refused = look._refused(handler, **sent, pattern="   ")

    assert (refused.code, refused.error_code) == (400, "network_rule_refused")
    for form in FORMS:
        assert form in refused.message, form
    assert _rows(store) == []
    assert store.resolve_permission(tool=TOOL, pattern_input="evil.example") == "ask"

    # What it used to send.
    _post_rule(handler, **sent, pattern="*")
    assert store.resolve_permission(tool=TOOL, pattern_input="evil.example") == "allow"


@pytest.mark.parametrize("typed", NO_HOST_AS_AN_ALLOW, ids=ascii)
def test_an_allow_that_names_no_host_is_refused_and_a_deny_of_it_is_saved(
    daemon, typed
):
    """The deny keeps the class it was typed with, which matches hosts."""

    _config, store, handler = daemon

    refused = look._refused(
        handler, scope="global", tool=TOOL, pattern=typed, decision="allow"
    )
    assert refused.error_code == "network_rule_refused"
    assert _rows(store) == []

    for decision in ("deny", "ask"):
        rule_id = _post_rule(
            handler, scope="global", tool=TOOL, pattern=typed, decision=decision
        )
        assert store.get_permission_rule(rule_id)["pattern"] == typed
        store.delete_permission_rule(rule_id)


def test_a_deny_typed_with_a_class_still_denies_what_it_did(daemon):
    _config, store, handler = daemon
    _post_rule(handler, scope="global", tool=TOOL, pattern="*", decision="allow")
    _post_rule(handler, scope="global", tool=TOOL, pattern="[::1]*", decision="deny")

    assert look._decides(store, "10.0.0.5") == "deny"
    assert look._decides(store, "listed.example") == "allow"


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("example.org", "example.org"),
        ("Example.ORG:443", "example.org"),
        ("https://example.org/data", "example.org"),
        ("*.example.org", "*.example.org"),
        ("192.0.2.1", "192.0.2.1"),
        ("[2001:DB8::1]:443", "2001:db8::1"),
        ("*", "*"),
        ("", "*"),
    ],
)
@pytest.mark.parametrize("decision", DECISIONS)
def test_a_text_that_names_a_host_is_saved_as_before(daemon, typed, stored, decision):
    _config, store, handler = daemon

    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern=typed, decision=decision
    )

    assert store.get_permission_rule(rule_id)["pattern"] == stored


def test_a_rule_for_every_tool_is_saved_as_typed(daemon):
    """For another tool its pattern may be a path: it is not a network rule."""

    _config, store, handler = daemon
    for tool in ("*", "request_*", "read_file"):
        rule_id = _post_rule(
            handler, scope="global", tool=tool, pattern="data/out.csv", decision="deny"
        )
        assert store.get_permission_rule(rule_id)["pattern"] == "data/out.csv"


def test_a_change_of_a_kept_row_to_a_decision_it_names_nothing_under_is_refused(
    daemon,
):
    """A row an earlier build saved: its decision is not changed to one under
    which it would match nothing, and it can still be deleted."""

    _config, store, handler = daemon
    look._kept_as_typed(store, "10.0.0.0/8", "deny")
    (row,) = _rows(store)

    refused = look._refused(
        handler, scope="global", tool=TOOL, pattern="10.0.0.0/8", decision="allow"
    )

    assert refused.error_code == "network_rule_refused"
    assert _rows(store) == [row]
    store.delete_permission_rule(row["rule_id"])
    assert _rows(store) == []


# -- no rule that matches a request is refused ---------------------------------

#: Hosts as a request names them, near every text swept below.
ASKED = sorted(
    set(look.HOSTS)
    | set(r7.ASKED)
    | {"10.0.0.5", "10.1.2.3", "1evil.example", "listed.example", "data.example"}
)

SWEPT = sorted(
    set(look.TYPED)
    | {text for text, _denied, _allow in look.CLASSES}
    | set(r7.SWEPT)
    | set(NO_HOST)
    | set(NO_HOST_AS_AN_ALLOW)
)


def _answers_with(store, pattern: str, decision: str) -> list[str]:
    """What a row holding ``pattern`` answers for each host, beside an allow
    of every host for a deny or an ask (so that one that matches shows)."""

    beside = []
    if decision != "allow":
        beside.append(look._kept_as_typed(store, "*", "allow", rule_id="perm_all"))
    look._kept_as_typed(store, pattern, decision, rule_id="perm_swept")
    try:
        return [look._decides(store, host) for host in ASKED]
    finally:
        for rule_id in ("perm_swept", *beside):
            store.delete_permission_rule(rule_id)


def test_no_rule_that_matches_a_request_is_refused(daemon):
    """Every swept text under every decision: where it is refused, the rule
    it would have been -- stored as today, or kept as typed by an earlier
    build -- answers no host here with its decision. Where it is saved, it is
    stored as before."""

    _config, store, _handler = daemon
    refused = saved = 0
    for typed, decision in itertools.product(SWEPT, DECISIONS):
        case = ascii((typed, decision))
        why = network_rule_refusal(typed, decision)
        try:
            rule_id = store.set_permission_rule(
                scope="global", tool=TOOL, pattern=typed, decision=decision
            )
        except NetworkRuleRefused as refusal:
            assert str(refusal) == why, case
            assert _rows(store) == [], case
            stored = network_rule_text(typed, decision)
            for kept in {stored, typed or "*"}:
                answers = _answers_with(store, kept, decision)
                assert decision not in answers, (case, ascii(kept))
            refused += 1
            continue
        assert why is None, case
        assert store.get_permission_rule(rule_id)["pattern"] == network_rule_text(
            typed, decision
        ), case
        store.delete_permission_rule(rule_id)
        saved += 1

    # Both are tried: 622 refusals and 803 rules saved of 475 texts.
    assert refused >= 3 * len(NO_HOST) and refused > 600, refused
    assert saved > 750, saved


@pytest.mark.parametrize("decision", ["ask", "deny"])
def test_a_deny_is_refused_only_where_every_reading_matches_nothing(decision):
    assert egress.deny_matches_nothing("10.0.0.0/8")
    assert egress.deny_matches_nothing("   ")
    assert not egress.deny_matches_nothing("[::1]*")
    assert not egress.deny_matches_nothing("Example.ORG")
    assert network_rule_refusal("[::1]*", decision) is None
    assert network_rule_refusal("[::1]*", "allow") is not None


# -- the card ------------------------------------------------------------------


def _card_answered(disp, frame: str, given: list[dict]):
    """Ask for ``other.example`` and answer its card with each of ``given``
    in turn, until one is taken.

    After an answer that is refused, the call is still waiting and the card
    still pending. Returns the answers, the call's result, and how many
    cards came up.
    """

    events: list[dict] = []
    broker().register_channel(frame, events.append)
    out: dict = {}
    answers: list[dict] = []
    call = lambda: disp(TOOL, [{"domain": "other.example"}])  # noqa: E731
    try:
        worker = threading.Thread(target=lambda: out.setdefault("result", call()))
        worker.start()
        for _ in range(1500):
            cards = [e for e in events if e.get("type") == "await_permission"]
            if cards and len(answers) < len(given):
                (card,) = cards
                answer = broker().resolve_result(
                    card["decision_id"],
                    store=disp.store,
                    root_frame_id=frame,
                    **given[len(answers)],
                )
                answers.append(answer)
                if answer.get("ok") is not True:
                    worker.join(timeout=0.2)
                    assert worker.is_alive(), answer
                    request = disp.store.get_permission_request(card["decision_id"])
                    assert request["state"] == "pending", answer
            worker.join(timeout=0.01)
            if not worker.is_alive():
                break
        assert not worker.is_alive(), "the call did not end"
    finally:
        broker().unregister_channel(frame)
    cards = [e for e in events if e.get("type") == "await_permission"]
    return answers, out.get("result"), len(cards)


@pytest.mark.parametrize("allow", [True, False])
def test_a_card_whose_text_names_no_host_is_answered_again(daemon, allow):
    config, store, _handler = daemon
    frame = store.new_frame(kind="turn")
    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(config, frame_id=frame)

    answers, result, cards = _card_answered(
        disp,
        frame,
        [
            {"allow": allow, "scope": "global", "pattern": "10.0.0.0/8"},
            {"allow": allow, "scope": "global", "pattern": "other.example"},
        ],
    )

    first, second = answers
    assert first == {
        "ok": False,
        "error": NETWORK_RULE_REFUSAL.format(typed="10.0.0.0/8"),
        "code": "network_rule_refused",
    }
    assert second["ok"] is True and second["allow"] is allow, second
    assert cards == 1
    assert (result.get("ok") is True) is allow, result
    decision = "allow" if allow else "deny"
    assert look._texts(store) == {("other.example", decision)}


def test_a_card_remembered_with_a_host_is_as_before(daemon):
    config, store, _handler = daemon
    frame = store.new_frame(kind="turn")
    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(config, frame_id=frame)

    answers, result, _cards = _card_answered(
        disp,
        frame,
        [{"allow": True, "scope": "global", "pattern": "Other.Example:443"}],
    )

    assert [answer["ok"] for answer in answers] == [True]
    assert result.get("ok") is True, result
    assert look._texts(store) == {("other.example", "allow")}


def _asked_before_a_restart(store, decision_id: str, root: str) -> None:
    store.create_permission_request(
        decision_id=decision_id,
        root_frame_id=root,
        frame_id=root,
        project_id="default",
        tool=TOOL,
        target="other.example",
        payload={"type": "await_permission", "frame_id": root},
        canonical_arguments=[{"domain": "other.example"}],
    )


@pytest.mark.parametrize("allow", [True, False])
def test_after_a_restart_the_answer_is_refused_and_can_be_given_again(daemon, allow):
    _config, store, _handler = daemon
    root = "root-item14"
    _asked_before_a_restart(store, "perm-item14", root)

    first = PermissionBroker().resolve_result(
        "perm-item14",
        allow=allow,
        scope="project",
        pattern="   ",
        store=store,
        root_frame_id=root,
    )

    assert first["code"] == "network_rule_refused" and first["ok"] is False
    assert store.get_permission_request("perm-item14")["state"] == "pending"
    assert store.get_permission_rules(scope="project", scope_id="default") == []

    again = PermissionBroker().resolve_result(
        "perm-item14",
        allow=allow,
        scope="project",
        pattern=None,
        store=store,
        root_frame_id=root,
    )

    assert again["ok"] is True, again
    state = store.get_permission_request("perm-item14")["state"]
    assert state == ("allowed" if allow else "denied")
    rules = store.get_permission_rules(scope="project", scope_id="default")
    assert [(rule["pattern"], rule["decision"]) for rule in rules] == [
        ("other.example", "allow" if allow else "deny")
    ]


def test_an_answer_for_once_is_never_refused_for_its_text(daemon):
    """Nothing is remembered for an answer given once."""

    _config, store, _handler = daemon
    root = "root-item14-once"
    _asked_before_a_restart(store, "perm-item14-once", root)

    answer = PermissionBroker().resolve_result(
        "perm-item14-once",
        allow=True,
        scope="once",
        pattern="10.0.0.0/8",
        store=store,
        root_frame_id=root,
    )

    assert answer["ok"] is True, answer
    assert _rows(store) == []


# -- the decision route --------------------------------------------------------


def test_the_decision_route_answers_400_with_the_refusal(daemon):
    _config, store, handler = daemon
    root = store.new_frame(kind="turn")
    _asked_before_a_restart(store, "perm-item14-route", root)

    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: {
        "decision_id": "perm-item14-route",
        "allow": True,
        "scope": "global",
        "pattern": "example.org/data",
    }
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api("POST", f"/frames/{root}/decision")

    code, body = replies[-1]
    assert code == 400
    assert body["code"] == "network_rule_refused"
    assert body["error"] == NETWORK_RULE_REFUSAL.format(typed="example.org/data")
    assert store.get_permission_request("perm-item14-route")["state"] == "pending"


# -- an imported session -------------------------------------------------------


def test_an_imported_rule_that_matches_nothing_is_left_out(tmp_path):
    store, rules, _root, _project = imp._imported(
        tmp_path,
        "conversation",
        TOOL,
        [
            ("10.0.0.0/8", "deny"),
            ("closed.example", "deny"),
            ("   ", "ask"),
            ("asked.example", "allow"),
        ],
    )
    try:
        assert sorted(rules) == [("asked.example", "ask"), ("closed.example", "deny")]
    finally:
        store.close()
