"""R9-CARD-3: nor is a card raised for a redirect no request is made for.

A hop of a request is refused for the way it is written by two checks: the
one for a host and port that are not ASCII (R9-IDN-3), and the guard's, for
a user name before the host, a host the client and the rules read two ways,
a host written as numbers, a port that is none and a URL that names no host
(R7-REV-1, R7-LEAD-6, R9-PORT-1). The first ran before the network rules
were asked about the hop. The guard's ran after them.

So under egress mode ``ask`` a redirect to ``http://a@second.example/``
raised the Host's card for ``second.example``, the host the rules read in
the ``Location``, and was refused once the card was approved: a user was
asked about a request that is never made, and an approval that was
remembered stored a rule for that host. Under ``allowlist`` a URL written
so, first or in a ``Location``, was answered with the list's refusal for
the host the rules read, which says to ask the user to approve that host.

Now both checks run before the rules are asked, for the first URL and for
every hop after it. R9-CARD-2 was the first URL at the Host's cards.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``.
"""

from __future__ import annotations

import pytest

from openai4s import egress, webtools
from tests import test_r9_card_no_card_for_a_url_no_request_is_made_for as unsent
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card

scene = card.scene
any_port = card.any_port
host = card.host

CARD = card.CARD

#: ``the Location, the host the rules read in it, what the refusal says``.
#: ``{port}`` is the stand-in's.
NOT_FOLLOWED = {
    "a_user_name": (
        "http://a@second.example:{port}/x",
        "second.example",
        unsent.TWO_WAYS,
    ),
    "a_password": (
        "http://user:hunter2@second.example:{port}/x",
        "second.example",
        unsent.TWO_WAYS,
    ),
    "a_port_with_a_sign": (
        "http://second.example:+80/x",
        "second.example",
        unsent.NO_HOST,
    ),
    "a_port_above_the_last": (
        "http://second.example:65536/x",
        "second.example",
        unsent.NO_HOST,
    ),
    "a_host_written_as_a_number": ("http://16843009/x", "16843009", unsent.AS_NUMBERS),
}


def _redirected(any_port, form: str) -> tuple[str, str, str]:
    """Point the stand-in's ``/go`` at the form; the first URL, the host the
    rules read in the hop, and what its refusal says."""

    location, named, says = NOT_FOLLOWED[form]
    any_port.redirects["/go"] = location.format(port=any_port.port).encode("ascii")
    return f"http://first.example:{any_port.port}/go", named, says


def _approve_the_first_host(disp, frame: str) -> None:
    disp.store.set_permission_rule(
        scope="conversation",
        scope_id=frame,
        tool=CARD,
        pattern="first.example",
        decision="allow",
    )


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(NOT_FOLLOWED))
def test_no_card_is_raised_for_a_hop_no_request_is_made_for(
    host, any_port, form, method
):
    """Unattended, where a card is a refusal on record: none is on record
    for the host the rules read in the ``Location``."""

    url, named, says = _redirected(any_port, form)
    frame = f"frame-hop-{form}-{method}"
    host.frame_id = frame
    _approve_the_first_host(host, frame)
    if method == "web_download":
        host.store.set_permission_rule(
            scope="conversation",
            scope_id=frame,
            tool="web_download",
            pattern="*",
            decision="allow",
        )

    result = host(method, [unsent._arguments(method, url)])

    assert says in result["error"]
    assert "hunter2" not in result["error"]
    assert [row for row in card._cards(host, frame) if row[1] == named] == []
    assert card._names(any_port) == {"first.example"}
    assert [hit[1] for hit in any_port.hits] == ["/go"]


@pytest.mark.parametrize("form", list(NOT_FOLLOWED))
def test_a_user_at_the_page_is_asked_about_the_first_host_alone(host, any_port, form):
    url, _named, says = _redirected(any_port, form)
    frame = f"frame-hop-card-{form}"
    host.frame_id = frame

    cards, result = unsent._with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": url}])
    )

    assert cards == [(CARD, "first.example")]
    assert says in result["error"]
    assert card._names(any_port) == {"first.example"}


def test_a_hop_a_request_is_made_for_is_asked_about_as_before(host, any_port):
    any_port.redirects["/go"] = f"http://second.example:{any_port.port}/x".encode()
    frame = "frame-hop-sent"
    host.frame_id = frame
    url = f"http://first.example:{any_port.port}/go"

    cards, result = unsent._with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": url}])
    )

    assert cards == [(CARD, "first.example"), (CARD, "second.example")]
    assert "error" not in result
    assert card._names(any_port) == {"first.example", "second.example"}


# -- the tools themselves --------------------------------------------------------


@pytest.mark.parametrize("form", list(NOT_FOLLOWED))
def test_the_rules_are_not_asked_about_such_a_hop(any_port, monkeypatch, form):
    """With whoever decides a hop bound, as the Host binds its card."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    egress.grant_domain("first.example")
    url, _named, says = _redirected(any_port, form)
    asked: list[str] = []

    with egress.redirect_hops_decided_by(asked.append):
        with pytest.raises((webtools.SSRFBlocked, webtools.UnsupportedURL)) as refusal:
            webtools.web_fetch(url, timeout=5)

    assert says in str(refusal.value)
    assert asked == []
    assert card._names(any_port) == {"first.example"}


@pytest.mark.parametrize("form", list(NOT_FOLLOWED))
def test_under_the_allowlist_the_answer_is_about_the_writing(
    any_port, monkeypatch, form
):
    """Not the list's refusal for a host no request would go to, which says
    to ask the user to approve that host."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    egress.grant_domain("first.example")
    url, named, says = _redirected(any_port, form)
    location = any_port.redirects["/go"].decode("ascii")

    for asked_for in (url, location):
        del any_port.asked[:]
        with pytest.raises((webtools.SSRFBlocked, webtools.UnsupportedURL)) as refusal:
            webtools.web_fetch(asked_for, timeout=5)
        assert says in str(refusal.value), asked_for
        assert named not in card._names(any_port)


def test_under_the_allowlist_a_hop_a_request_is_made_for_is_the_lists(
    any_port, monkeypatch
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    egress.grant_domain("first.example")
    any_port.redirects["/go"] = f"http://second.example:{any_port.port}/x".encode()

    with pytest.raises(egress.EgressBlocked) as refusal:
        webtools.web_fetch(f"http://first.example:{any_port.port}/go", timeout=5)

    assert "'second.example'" in str(refusal.value)
    assert card._names(any_port) == {"first.example"}


@pytest.mark.parametrize("tool", ["fetch", "probe", "download"])
def test_the_rules_are_asked_about_no_url_refused_as_written(
    any_port, monkeypatch, tmp_path, tool
):
    """Over the sweep of R9-CARD-1, as a first URL: the rules are asked
    about a URL exactly where it is not refused for the way it is written."""

    asked_of_the_rules: list[str] = []
    check_url = egress.check_url

    def asked(url: str) -> None:
        asked_of_the_rules.append(url)
        check_url(url)

    monkeypatch.setattr(egress, "check_url", asked)
    kept = tmp_path / "kept.bin"
    differ: list[str] = []
    for url in card._swept(any_port.port):
        del asked_of_the_rules[:]
        said = unsent._said(url)
        try:
            if tool == "fetch":
                webtools.web_fetch(url, timeout=5)
            elif tool == "probe":
                webtools.web_fetch(url, timeout=5, method="HEAD")
            else:
                webtools.web_download(url, kept, timeout=5)
        except Exception:  # noqa: BLE001 - how it ends is not what is asked here
            pass
        if bool(asked_of_the_rules) != (said is None):
            differ.append(f"{url!a}: {said!a} / {asked_of_the_rules!a}")

    assert differ == []
