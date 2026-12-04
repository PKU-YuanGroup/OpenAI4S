"""R9-CARD-2: no approval card for a URL no request is made for.

A fetch refuses some URLs for the way they are written, whatever the rules
and the address: an authority that is not ASCII and cannot be rewritten
(R9-IDN-3), a ``user@`` or an escape the client and the rules read two ways
(R7-REV-1), a port that is not written as one (R9-PORT-1), a host written as
numbers that is no dotted address (R7-LEAD-6). R9-IDN-3 said of the first
kind that it is refused before the network rules are asked, "so no approval
card comes up for it".

That holds for the rules the fetch asks, and not for the card. Under egress
mode ``ask`` the Host raises the domain card for a ``web_fetch`` or a
``web_download`` before the tool runs, and the tool is where the refusal
was. So a user was asked to approve a request that was then refused. The
card named what the rules read in the text: ``b\\ufffdcher.example`` for
``https://b%FCcher.example/``, and ``xn--bcher-kva.example``, a real and
other host, for the same name with a no-break space after it. Approved for
the session or for good, that host was granted for a URL nobody requested.
A download raised its own card the same way, under every mode.

Now such a call is refused before anyone is asked, with the refusal the
tool gives. It is refused there and not passed on without a card: the fetch
may go by another route (the Ollama web tools), which reads a URL its own
way, and a call let through unasked would be a request nobody approved.

Found by the review of R9-IDN-3.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``.
"""

from __future__ import annotations

import threading

import pytest

from openai4s import egress, webtools
from openai4s.tools.registry import get_tool_by_host_method
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card

scene = card.scene
any_port = card.any_port
host = card.host

CARD = card.CARD
U_UMLAUT = chr(0xFC)
NO_BREAK_SPACE = chr(0xA0)
FULL_WIDTH_80 = chr(0xFF18) + chr(0xFF10)
LONE_SURROGATE = chr(0xD800)

NOT_IN_ASCII = "not written in ASCII"
NO_HOST = "names no host and port"
TWO_WAYS = "reads two ways"
AS_NUMBERS = "written as numbers"
NO_SUCH_CHARACTER = "surrogates not allowed"

#: ``the URL, the host the card named for it, what the refusal says``.
NOT_REQUESTED = {
    "a_name_with_an_escaped_letter": (
        f"https://b{U_UMLAUT}cher%65.example/",
        "xn--bchere-3ya.example",
        NOT_IN_ASCII,
    ),
    "an_escape_that_is_no_utf_8": (
        "https://b%FCcher.example/",
        "b" + chr(0xFFFD) + "cher.example",
        NOT_IN_ASCII,
    ),
    "a_no_break_space_after_the_name": (
        f"https://b{U_UMLAUT}cher.example{NO_BREAK_SPACE}/",
        "xn--bcher-kva.example",
        NOT_IN_ASCII,
    ),
    "a_port_in_full_width_digits": (
        f"https://plain.example:{FULL_WIDTH_80}/",
        "plain.example",
        NOT_IN_ASCII,
    ),
    "a_user_name": ("http://a@plain.example/", "plain.example", TWO_WAYS),
    "a_port_with_a_sign": ("http://plain.example:+80/", "plain.example", NO_HOST),
    "a_port_above_the_last": ("http://plain.example:65536/", "plain.example", NO_HOST),
    "a_host_written_as_a_number": ("http://16843009/", "16843009", AS_NUMBERS),
    "a_path_no_codec_writes": (
        "https://plain.example/" + LONE_SURROGATE,
        "plain.example",
        NO_SUCH_CHARACTER,
    ),
}


def _arguments(method: str, url: str) -> dict:
    return {"url": url, "path": "got.bin"} if method == "web_download" else {"url": url}


def test_the_card_would_have_named_these_hosts(host):
    """What the rules read in each: the host a card was raised for."""

    for url, named, _says in NOT_REQUESTED.values():
        assert egress.ask_host_for_call("web_fetch", [{"url": url}]) == named, url


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(NOT_REQUESTED))
def test_no_card_is_raised_for_a_url_no_request_is_made_for(
    host, any_port, form, method
):
    """Unattended, where a card is a refusal on record: none is on record."""

    url, _named, says = NOT_REQUESTED[form]
    frame = f"frame-unsent-{form}-{method}"
    host.frame_id = frame

    result = host(method, [_arguments(method, url)])

    assert says in result["error"]
    assert "Permission denied" not in result["error"]
    assert card._cards(host, frame) == []
    assert any_port.asked == []
    assert any_port.dialled == []


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(NOT_REQUESTED))
def test_the_refusal_is_the_tools_own(host, any_port, form, method):
    """Word for word what the tool answers when it is the one to refuse."""

    url, _named, _says = NOT_REQUESTED[form]
    host.frame_id = f"frame-unsent-words-{form}-{method}"
    arguments = _arguments(method, url)

    own = get_tool_by_host_method(method).execute(host._tool_context, arguments)

    assert host(method, [arguments]) == own
    assert set(own) == {"error"}


def _with_a_user_who_approves(disp, frame: str, call):
    """Run ``call`` with a user at the page who approves whatever comes up.

    Returns the cards that came up and the call's answer.
    """

    from openai4s.permissions import broker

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
                    scope="once",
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
    return [(event["tool"], event["target"]) for event in cards], out.get("result")


@pytest.mark.parametrize("method", ["web_fetch", "web_download"])
@pytest.mark.parametrize("form", list(NOT_REQUESTED))
def test_a_user_at_the_page_is_not_asked(host, any_port, form, method):
    url, _named, says = NOT_REQUESTED[form]
    frame = f"frame-unsent-card-{form}-{method}"
    host.frame_id = frame

    cards, result = _with_a_user_who_approves(
        host, frame, lambda: host(method, [_arguments(method, url)])
    )

    assert cards == []
    assert says in result["error"]
    assert not egress.granted_domains()
    assert any_port.asked == []
    assert any_port.dialled == []


class _Elsewhere:
    """A route that hands the URL to another service to fetch, as the Ollama
    web tools do when a key for them is saved."""

    def __init__(self) -> None:
        self.fetched: list[str] = []

    def configured(self) -> bool:
        return True

    def fetch(self, url: str, **_options) -> dict:
        self.fetched.append(url)
        return {"url": url, "content": "fetched elsewhere"}


def test_it_is_refused_and_not_passed_on_to_another_route(host, any_port):
    """With a user who would approve, and a route that does not make the
    request itself: nothing is asked and nothing is fetched."""

    url, _named, says = NOT_REQUESTED["a_no_break_space_after_the_name"]
    frame = "frame-unsent-elsewhere"
    host.frame_id = frame
    host._ollama_web_service = elsewhere = _Elsewhere()

    cards, result = _with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": url}])
    )

    assert cards == []
    assert says in result["error"]
    assert elsewhere.fetched == []


@pytest.mark.parametrize("mode", ["off", "allowlist"])
def test_nor_is_the_downloads_own_card_under_another_mode(
    host, any_port, monkeypatch, mode
):
    """A download asks by default, whatever the egress mode."""

    monkeypatch.setenv("OPENAI4S_EGRESS", mode)
    url, _named, says = NOT_REQUESTED["a_user_name"]
    frame = f"frame-unsent-download-{mode}"
    host.frame_id = frame

    result = host("web_download", [_arguments("web_download", url)])

    assert says in result["error"]
    assert card._cards(host, frame) == []
    assert any_port.asked == []


@pytest.mark.parametrize(
    "form",
    [
        "a_user_name",
        "a_port_with_a_sign",
        "a_port_above_the_last",
        "a_host_written_as_a_number",
    ],
)
def test_under_the_allowlist_a_fetch_is_answered_about_the_writing(
    host, any_port, monkeypatch, form
):
    """It was answered with the list's refusal for the host the rules read,
    which says to ask the user to approve that host."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    url, _named, says = NOT_REQUESTED[form]
    host.frame_id = f"frame-unsent-allowlist-{form}"

    result = host("web_fetch", [{"url": url}])

    assert says in result["error"]
    assert "request_network_access" not in result["error"]


def test_a_url_that_is_blank_is_refused_the_same_way(host, any_port):
    frame = "frame-unsent-blank"
    host.frame_id = frame

    result = host("web_download", [_arguments("web_download", "  ")])

    assert NO_HOST in result["error"]
    assert card._cards(host, frame) == []


# -- what is asked about as before ---------------------------------------------


def test_a_url_a_request_is_made_for_is_asked_about_as_before(host, any_port):
    frame = "frame-sent"
    host.frame_id = frame

    result = host("web_fetch", [{"url": f"http://unlisted.example:{any_port.port}/x"}])

    assert card._cards(host, frame) == [(CARD, "unlisted.example", "denied")]
    assert "'unlisted.example' was not approved" in result["error"]
    assert any_port.asked == []


def test_and_is_made_where_the_user_approves(host, any_port):
    """The helper above does answer a card: one comes up, and the request
    goes to the host on it."""

    frame = "frame-sent-approved"
    host.frame_id = frame
    url = f"http://unlisted.example:{any_port.port}/x"

    cards, _result = _with_a_user_who_approves(
        host, frame, lambda: host("web_fetch", [{"url": url}])
    )

    assert cards == [(CARD, "unlisted.example")]
    assert card._names(any_port) == {"unlisted.example"}


def test_a_download_a_request_is_made_for_raises_its_own_card(
    host, any_port, monkeypatch
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    frame = "frame-sent-download"
    host.frame_id = frame
    url = f"http://unlisted.example:{any_port.port}/x"

    result = host("web_download", [_arguments("web_download", url)])

    assert [row[0] for row in card._cards(host, frame)] == ["web_download"]
    assert "Permission denied" in result["error"]


def test_a_call_with_no_url_in_it_is_left_to_the_tool(host):
    assert egress.unsent_for_call("web_fetch", [{"url": None}]) is None
    assert egress.unsent_for_call("web_fetch", [{}]) is None
    assert egress.unsent_for_call("web_fetch", []) is None
    assert (
        egress.unsent_for_call("web_search", [{"url": "http://a@b.example/"}]) is None
    )
    assert (
        egress.unsent_for_call("read_file", [{"path": "http://a@b.example/"}]) is None
    )


# -- the same refusals as the fetch's own ---------------------------------------


def _said(url: str) -> str | None:
    """What `refuse_as_written` raises for ``url``, kind and words."""

    try:
        webtools.refuse_as_written(url)
    except (webtools.SSRFBlocked, ValueError) as refusal:
        return f"{type(refusal).__name__}: {refusal}"
    return None


def test_what_is_refused_as_written():
    for url, _named, says in NOT_REQUESTED.values():
        assert says in (_said(url) or ""), url
    assert _said("https://unlisted.example/x") is None
    assert _said("unlisted.example/x") is None
    assert _said(f"https://b{U_UMLAUT}cher.example/x") is None
    assert _said("http://127.0.0.1:8760/x") is None
    # The client takes the escape for the colon it stands for, and so do the
    # rules: a request goes to plain.example on port 8080.
    assert _said("http://plain.example%3A8080/") is None
    # A scheme the tools do not know is a host's name to them (R9-CARD-1).
    assert _said("evil.example://pypi.org/x") is None


def test_no_message_repeats_what_stands_before_an_at_sign():
    for url in (
        "http://user:hunter2@plain.example/",
        f"http://user:hunter2@b{U_UMLAUT}cher%65.example/",
    ):
        assert "hunter2" not in _said(url)
        assert "hunter2" not in egress.unsent_for_call("web_fetch", [{"url": url}])


@pytest.mark.parametrize("tool", ["fetch", "probe", "download"])
def test_a_request_is_refused_as_written_where_this_says_so(any_port, tmp_path, tool):
    """Over the sweep of R9-CARD-1: a URL is refused as written exactly
    where the tool refuses it with no resolver asked, and it is the same
    refusal. One a resolver was asked for is a refusal for an address."""

    kept = tmp_path / "kept.bin"
    differ: list[str] = []
    refused_as_written = 0
    for url in card._swept(any_port.port):
        for seen in (any_port.asked, any_port.dialled, any_port.hits):
            del seen[:]
        said = _said(url)
        refused_as_written += said is not None
        refusal = None
        try:
            if tool == "fetch":
                webtools.web_fetch(url, timeout=5)
            elif tool == "probe":
                webtools.web_fetch(url, timeout=5, method="HEAD")
            else:
                webtools.web_download(url, kept, timeout=5)
        except (webtools.SSRFBlocked, ValueError) as exc:
            if not any_port.asked:
                refusal = f"{type(exc).__name__}: {exc}"
        except Exception:  # noqa: BLE001 - any other ending is no refusal
            pass
        if refusal != said:
            differ.append(f"{url!a}: {said!a} / {refusal!a}")

    assert differ == []
    # 2,308 of the 3,027 when this was written: 1,457 not in ASCII, 643 that
    # name no host and port, 208 that read two ways. The other 719 are the
    # ones a resolver is asked for.
    assert refused_as_written > 2300
