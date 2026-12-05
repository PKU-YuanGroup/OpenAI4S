"""R9-LOOK-3: a card's remembered answer is kept where a rule change is refused.

A card answered "for this session", "for this project" or "always" stores its
answer as a rule, under the text on the card: the host the card is about, or
what the user typed in its place. The Store was handed that text as
Settings -> Permissions hands it a rule whose decision is changed, and since
R9-LOOK-2 it refuses two such changes: one where the text the rule would be
stored as is another rule's, and one of a deny or an ask typed with a
character class that an allow stores another way.

An answer on a card changes no rule the user is looking at, and there is
nowhere for the refusal to be shown. On the live path it was dropped with
every other error: the card's answer said the rule was remembered, and there
was none. After a restart the decision was recorded and the answer was
"unknown or expired decision", the second time too.

Now the answer is stored as a rule typed anew where the change is refused:
under the text that decision stores, in the row that holds that text or in a
new one. A change that can be made in the row is made there as before, and
Settings -> Permissions is refused as before.

Found by the review of R9-LOOK-2.

Item 14: an answer whose text would be a rule that matches no request is
refused before it is recorded, and the card stays up
(``tests/test_net_item_14_a_network_rule_that_matches_nothing_is_not_saved.py``).

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools
import threading

from openai4s.permissions import PermissionBroker, broker
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look

scene = card.scene
any_port = card.any_port
host = card.host
daemon = look.daemon

TOOL = look.TOOL
ROOT = "root-look3"


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _answered_on_the_card(disp, frame: str, *, allow: bool, typed: str):
    """Ask for ``other.example`` with a user at the page who types ``typed``
    for what to remember and answers "always"; the card's answer and the
    call's."""

    events: list[dict] = []
    broker().register_channel(frame, events.append)
    out: dict = {}
    answers: list[dict] = []
    answered: set[str] = set()
    call = lambda: disp(TOOL, [{"domain": "other.example"}])  # noqa: E731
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
                answers.append(
                    broker().resolve_result(
                        event["decision_id"],
                        allow=allow,
                        scope="global",
                        pattern=typed,
                        store=disp.store,
                        root_frame_id=frame,
                    )
                )
            worker.join(timeout=0.01)
            if not worker.is_alive():
                break
        assert not worker.is_alive(), "the call did not end"
    finally:
        broker().unregister_channel(frame)
    (answer,) = answers
    return answer, out.get("result")


def _asked_before_a_restart(store, decision_id: str) -> None:
    """A card that was up when the daemon stopped: on record, and no thread
    waits on it."""

    store.create_permission_request(
        decision_id=decision_id,
        root_frame_id=ROOT,
        frame_id=ROOT,
        project_id="default",
        tool=TOOL,
        target="other.example",
        payload={"type": "await_permission", "frame_id": ROOT},
        canonical_arguments=[{"domain": "other.example"}],
    )


def _answered_after_a_restart(store, decision_id: str, *, allow: bool, typed: str):
    return PermissionBroker().resolve_result(
        decision_id,
        allow=allow,
        scope="global",
        pattern=typed,
        store=store,
        root_frame_id=ROOT,
    )


# -- at the card ---------------------------------------------------------------


def test_an_always_allow_typed_with_a_class_is_remembered(host, any_port):
    """Beside an ask typed with the same class, which an allow stores in
    lower case: not a change of that ask, and stored beside it."""

    store = host.store
    _rule(store, "[A-C]x.example", "ask")
    frame = "frame-look3-class"
    host.frame_id = frame

    answer, result = _answered_on_the_card(
        host, frame, allow=True, typed="[A-C]x.example"
    )

    assert (answer["ok"], answer["scope"]) == (True, "global")
    assert result["ok"] is True
    assert look._texts(store) == {
        ("[A-C]x.example", "ask"),
        ("[a-c]x.example", "allow"),
    }
    assert look._decides(store, "ax.example") == "allow"


def test_an_always_deny_of_a_text_another_rule_holds_is_remembered(host, any_port):
    """A row a released build kept as it was typed, and the rule a deny of
    that text is stored as: the deny is that rule's decision now."""

    store = host.store
    look._kept_as_typed(store, "Example.ORG", "allow")
    held = _rule(store, "example.org", "ask")
    frame = "frame-look3-held"
    host.frame_id = frame

    answer, result = _answered_on_the_card(
        host, frame, allow=False, typed="Example.ORG"
    )

    assert (answer["ok"], answer["scope"]) == (True, "global")
    assert "denied" in result["error"]
    assert look._texts(store) == {("Example.ORG", "allow"), ("example.org", "deny")}
    assert {row["rule_id"] for row in look._rows(store)} == {"perm_kept", held}
    assert look._decides(store, "example.org") == "deny"


def test_a_change_that_can_be_made_in_the_row_is_made_there_as_before(host, any_port):
    store = host.store
    look._kept_as_typed(store, "Example.ORG", "ask")
    frame = "frame-look3-row"
    host.frame_id = frame

    answer, _result = _answered_on_the_card(
        host, frame, allow=True, typed="Example.ORG"
    )

    assert answer["ok"] is True
    (row,) = look._rows(store)
    assert (row["rule_id"], row["pattern"], row["decision"]) == (
        "perm_kept",
        "example.org",
        "allow",
    )


# -- after a restart -------------------------------------------------------------


def test_after_a_restart_an_always_allow_typed_with_a_class_is_remembered(daemon):
    _config, store, _handler = daemon
    _rule(store, "[A-C]x.example", "ask")
    _asked_before_a_restart(store, "perm-look3-class")

    answer = _answered_after_a_restart(
        store, "perm-look3-class", allow=True, typed="[A-C]x.example"
    )

    assert answer["ok"] is True, answer
    assert answer["resolution_context"] == "after_restart"
    assert store.get_permission_request("perm-look3-class")["state"] == "allowed"
    assert look._texts(store) == {
        ("[A-C]x.example", "ask"),
        ("[a-c]x.example", "allow"),
    }
    assert look._decides(store, "ax.example") == "allow"


def test_after_a_restart_an_always_deny_of_a_held_text_is_remembered(daemon):
    _config, store, _handler = daemon
    look._kept_as_typed(store, "Example.ORG", "allow")
    _rule(store, "example.org", "ask")
    _asked_before_a_restart(store, "perm-look3-held")

    answer = _answered_after_a_restart(
        store, "perm-look3-held", allow=False, typed="Example.ORG"
    )

    assert answer["ok"] is True, answer
    assert store.get_permission_request("perm-look3-held")["state"] == "denied"
    assert look._texts(store) == {("Example.ORG", "allow"), ("example.org", "deny")}
    assert look._decides(store, "example.org") == "deny"
    # Sent again, as a page that lost the first answer sends it: the same.
    again = _answered_after_a_restart(
        store, "perm-look3-held", allow=False, typed="Example.ORG"
    )
    assert again["ok"] is True, again
    assert look._texts(store) == {("Example.ORG", "allow"), ("example.org", "deny")}


# -- sweep ---------------------------------------------------------------------


def _denied_by_it_alone(store, typed: str) -> list[str]:
    """What a deny typed ``typed`` answers for each host, with no other rule."""

    rule_id = _rule(store, typed, "deny")
    answers = look._answers(store)
    store.delete_permission_rule(rule_id)
    assert look._rows(store) == []
    return answers


def test_an_answer_is_stored_whatever_rule_stands_beside_it(daemon):
    """Every text of the R9-LOOK-2 sweep typed on a card, beside a row a
    released build kept under that text and, where the answer is stored under
    another text, with and without a rule that already holds it.

    The answer is stored under the text its decision stores. A deny denies
    what a deny typed anew denies, and no host that was denied is let through
    for it.
    """

    _config, store, _handler = daemon
    texts = look.TYPED + [text for text, _denied, _allow in look.CLASSES]
    in_the_row = anew = held_rows = not_taken = 0
    asked = 0
    for typed, was, allow in itertools.product(texts, look.DECISIONS, (True, False)):
        to = "allow" if allow else "deny"
        if was == to:
            continue
        if look._names_no_host(typed, to):
            # Item 14: the answer is refused before it is recorded, and the
            # card stays pending; the kept row is as it was.
            look._kept_as_typed(store, typed, was)
            kept = look._texts(store)
            asked += 1
            decision_id = f"perm-look3-sweep-{asked}"
            _asked_before_a_restart(store, decision_id)
            answer = _answered_after_a_restart(
                store, decision_id, allow=allow, typed=typed
            )
            case = ascii((typed, was, to))
            assert (answer["ok"], answer["code"]) == (
                False,
                "network_rule_refused",
            ), case
            assert store.get_permission_request(decision_id)["state"] == "pending"
            assert look._texts(store) == kept, case
            store.delete_permission_rule("perm_kept")
            not_taken += 1
            continue
        key = look._stored_as(typed, to)
        alone = _denied_by_it_alone(store, typed) if not allow else []
        beside = [None]
        if key != typed:
            beside += [held for held in look.DECISIONS if held != to]
        for held in beside:
            case = ascii((typed, was, to, held))
            look._kept_as_typed(store, typed, was)
            if held is not None:
                look._kept_as_typed(store, key, held, rule_id="perm_held")
            before = look._answers(store)
            asked += 1
            decision_id = f"perm-look3-sweep-{asked}"
            _asked_before_a_restart(store, decision_id)

            answer = _answered_after_a_restart(
                store, decision_id, allow=allow, typed=typed
            )

            assert answer.get("ok") is True, (case, answer)
            stored = look._texts(store)
            assert (key, to) in stored, case
            if held is not None:
                # The rule that held the text took the answer; the kept row
                # is as it was.
                assert stored == {(typed, was), (key, to)}, case
                held_rows += 1
            elif (typed, was) in stored and key != typed:
                assert stored == {(typed, was), (key, to)}, case
                anew += 1
            else:
                assert stored == {(key, to)}, case
                in_the_row += 1
            if not allow:
                after = look._answers(store)
                for name, once, by_it, now in zip(look.HOSTS, before, alone, after):
                    if "deny" in (once, by_it):
                        assert now == "deny", (case, name)
            for row in look._rows(store):
                store.delete_permission_rule(row["rule_id"])
            assert look._rows(store) == []

    # Each way is tried: changed in the row, stored beside a kept row whose
    # change is refused, and taken by the rule that held the text.
    assert in_the_row > 100 and anew >= 8 and held_rows > 100, (
        in_the_row,
        anew,
        held_rows,
    )
    # Item 14: an allow of the four texts that begin with a class holding a
    # colon, and either answer for the URL with a wildcard host and a path,
    # each beside a kept row under the other two decisions.
    assert not_taken == (4 + 2) * 2, not_taken
