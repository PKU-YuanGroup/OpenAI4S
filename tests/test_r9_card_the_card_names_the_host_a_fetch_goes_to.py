"""R9-CARD-1: the approval card is asked about the host the request goes to.

Under egress mode ``ask`` (G-87) a ``web_fetch`` or a ``web_download`` of a
host outside the categories switched on raises the domain card first. Which
host that is, the Host worked out with a reading of its own
(``egress.ask_host_for_call``): text that began like any scheme, ``word://``,
was a URL to it. The tools read only ``http://`` and ``https://`` that way,
and take anything else for a host's name, asked for over https.

So ``evil.example://pypi.org/x`` was ``pypi.org`` to the card, a host in a
category that is on by default, and ``https://evil.example//pypi.org/x`` to
the fetch. It was requested with no card, under the rule ``web_fetch`` has
by default, and so was any host written before ``://`` and a listed one.
Egress mode ``allowlist`` refused it, where every hop is asked about as the
fetch reads it; ``ask`` is the default.

Now the card reads a call's URL as the fetch does (``webtools.first_request``:
the scheme rule the three tools apply, and the rewrite every first hop gets),
so it names the host that is resolved and dialled.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``: every name is
answered with one address, and a socket connects only to the stand-in.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import egress, webtools
from openai4s.config import Config
from tests import test_r9_idn_a_fetch_dials_the_name_the_rules_read as idn
from tests import test_r9_idn_a_host_left_out_of_ascii_is_not_requested as idn3

scene = idn.scene
any_port = idn3.any_port

CARD = "request_network_access"

#: ``the URL as a cell writes it -> the host it is asked for``. Each is a
#: listed host to a reader that takes the text before ``://`` for a scheme.
WRITTEN_AS_A_SCHEME = {
    "a_name": ("evil.example://pypi.org/x", "evil.example"),
    "a_name_and_a_port_after_it": ("evil.example://pypi.org:443/x", "evil.example"),
    "in_capitals": ("Evil.Example://pypi.org/x", "evil.example"),
    "with_a_hyphen": ("evil-host.example://github.com/", "evil-host.example"),
    "one_label": ("internal://pypi.org/x", "internal"),
    "another_scheme": ("ftp://pypi.org/x", "ftp"),
    "a_file_url": ("file:///etc/hosts", "file"),
}


@pytest.fixture
def host(any_port, tmp_path, monkeypatch):
    """Ask mode and a real dispatcher over the stand-in."""

    from openai4s.host_dispatch import build_dispatcher

    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    disp = build_dispatcher(Config(data_dir=tmp_path / "data"))
    egress.attach_settings_store(disp.store)
    egress.reset_grants()
    assert egress.egress_mode() == "ask"
    try:
        yield disp
    finally:
        egress.attach_settings_store(None)
        egress.reset_grants()
        disp.store.close()


def _cards(disp, frame: str) -> list[tuple[str, str, str]]:
    asked = disp.store.list_permission_requests(root_frame_id=frame)
    return [(row["tool"], row["target"], row["state"]) for row in asked]


def _names(seen) -> set[str]:
    return {name.lower().rstrip(".") for name in seen.names_asked()}


def _decided(disp, frame: str, call, *, allow: bool):
    """Run ``call`` with a user at the card, who answers it once."""

    from openai4s.permissions import broker

    events: list[dict] = []
    broker().register_channel(frame, events.append)
    out: dict = {}
    try:
        worker = threading.Thread(target=lambda: out.setdefault("result", call()))
        worker.start()
        for _ in range(500):
            if any(event.get("type") == "await_permission" for event in events):
                break
            time.sleep(0.01)
        cards = [event for event in events if event.get("type") == "await_permission"]
        for card in cards[:1]:
            decided = broker().resolve_result(
                card["decision_id"],
                allow=allow,
                scope="once",
                store=disp.store,
                root_frame_id=frame,
            )
            assert decided["ok"] is True
        worker.join(timeout=15)
    finally:
        broker().unregister_channel(frame)
    return [(card["tool"], card["target"]) for card in cards], out.get("result")


@pytest.mark.parametrize("form", list(WRITTEN_AS_A_SCHEME))
def test_a_host_written_as_a_scheme_is_asked_about(host, any_port, form):
    url, named = WRITTEN_AS_A_SCHEME[form]
    frame = f"frame-scheme-{form}"
    host.frame_id = frame

    result = host("web_fetch", [{"url": url}])

    # Nobody is at the card: the request is not made.
    assert _cards(host, frame) == [(CARD, named, "denied")]
    assert f"{named!r} was not approved" in result["error"]
    assert any_port.asked == []
    assert any_port.dialled == []


@pytest.mark.parametrize("form", ["a_name", "in_capitals", "one_label"])
def test_the_host_on_the_card_is_the_one_that_is_dialled(host, any_port, form):
    url, named = WRITTEN_AS_A_SCHEME[form]
    frame = f"frame-scheme-card-{form}"
    host.frame_id = frame

    cards, _result = _decided(
        host, frame, lambda: host("web_fetch", [{"url": url}]), allow=True
    )

    assert cards == [(CARD, named)]
    # Approved, it is asked for over https, of that host and no other.
    assert _names(any_port) == {named}
    assert {port for _address, port in any_port.dialled} == {443}


def test_a_card_that_is_refused_leaves_the_host_alone(host, any_port):
    frame = "frame-scheme-refused"
    host.frame_id = frame

    cards, result = _decided(
        host,
        frame,
        lambda: host("web_fetch", [{"url": "evil.example://pypi.org/x"}]),
        allow=False,
    )

    assert cards == [(CARD, "evil.example")]
    assert "'evil.example' was not approved" in result["error"]
    assert any_port.asked == []
    assert any_port.dialled == []


def test_a_download_is_asked_about_the_same_host(host, any_port):
    frame = "frame-scheme-download"
    host.frame_id = frame
    # The download itself is allowed by a standing rule; the host is asked.
    host.store.set_permission_rule(
        scope="conversation",
        scope_id=frame,
        tool="web_download",
        pattern="*",
        decision="allow",
    )

    result = host(
        "web_download", [{"url": "evil.example://pypi.org/x", "path": "got.bin"}]
    )

    assert _cards(host, frame) == [(CARD, "evil.example", "denied")]
    assert "'evil.example' was not approved" in result["error"]
    assert any_port.asked == []
    assert any_port.dialled == []


def test_the_fixed_host_fetch_refuses_it_too(host, any_port):
    """``verify_dois`` and ``web_fetch_many`` ask nobody: a URL the card
    would be raised for is refused."""

    from openai4s.tools.literature import _fixed_host_fetch

    class Runtime:
        def fetch_web(self, url, **options):
            return webtools.web_fetch(url, **options)

    result = _fixed_host_fetch(Runtime())("evil.example://pypi.org/x")

    assert "evil.example" in result["error"]
    assert any_port.asked == []


# -- a URL is read as it was ---------------------------------------------------

READ_AS_BEFORE = {
    "https": ("https://unlisted.example/x", "unlisted.example"),
    "http": ("http://unlisted.example/x", "unlisted.example"),
    "the_scheme_in_capitals": ("HTTPS://unlisted.example/x", "unlisted.example"),
    "a_host_alone": ("unlisted.example", "unlisted.example"),
    "a_host_and_a_path": ("unlisted.example/a/b", "unlisted.example"),
    "a_host_and_a_port": ("unlisted.example:8443/x", "unlisted.example"),
    "a_listed_host": ("https://pypi.org/simple/", None),
    "a_listed_host_alone": ("pypi.org/simple/", None),
    "loopback": ("http://127.0.0.1:8760/x", None),
    "no_url": ("   ", None),
}


@pytest.mark.parametrize("form", list(READ_AS_BEFORE))
def test_what_the_card_is_asked_about_is_otherwise_as_it_was(host, form):
    url, named = READ_AS_BEFORE[form]

    for method in ("web_fetch", "web_download"):
        assert egress.ask_host_for_call(method, [{"url": url}]) == named
        assert egress.ask_host_for_call(method, [url]) == named


def test_a_url_no_request_is_made_for_is_asked_about_as_it_was(host):
    """A lone surrogate in a path ends the fetch before any request, in a
    bare ``UnicodeEncodeError``; the card is asked about the host as before."""

    url = "https://unlisted.example/" + chr(0xD800)

    assert webtools.first_request(url) == url
    assert egress.ask_host_for_call("web_fetch", [{"url": url}]) == "unlisted.example"


def test_no_other_call_is_asked_about(host):
    assert egress.ask_host_for_call("web_search", [{"url": "unlisted.example"}]) is None
    assert egress.ask_host_for_call("web_fetch", [{"url": 5}]) is None
    assert egress.ask_host_for_call("web_fetch", [{}]) is None
    assert egress.ask_host_for_call("web_fetch", []) is None


def test_the_tools_read_a_url_through_one_reading():
    read = webtools.first_request

    assert read("unlisted.example/x") == "https://unlisted.example/x"
    assert read("http://unlisted.example/x") == "http://unlisted.example/x"
    assert read("HTTP://unlisted.example/x") == "HTTP://unlisted.example/x"
    assert read("evil.example://pypi.org/x") == "https://evil.example://pypi.org/x"
    assert read("file:///etc/hosts") == "https://file:///etc/hosts"
    # A host that is not ASCII is written as the rules read it (R9-IDN-1).
    assert read(f"b{chr(0xFC)}cher.example/x") == "https://xn--bcher-kva.example/x"


# -- every URL swept ------------------------------------------------------------

#: Text a reader of schemes takes for one, before a host that is listed.
_BEFORE = [
    "evil.example",
    "Evil.Example",
    "evil.example.",
    "evil-host.example",
    "x+y.example",
    "evil.example:8443",
    "a.b.c.example",
    "internal",
    "file",
    "ftp",
    "javascript",
    f"b{chr(0xFC)}cher.example",
]
_AFTER = ["://pypi.org/x", "://pypi.org", "://github.com:443/", ":///etc/hosts"]


def _swept(port: int) -> list[str]:
    urls = [before + after for before in _BEFORE for after in _AFTER]
    urls += [url for url, _named in WRITTEN_AS_A_SCHEME.values()]
    urls += [
        f"http://unlisted.example:{port}/x",
        f"unlisted.example:{port}/x",
        f"HTTP://Unlisted.Example:{port}/x",
        f"http://unlisted.example.:{port}/x",
        f"http://b{chr(0xFC)}cher.example:{port}/x",
        f"http://b%C3%BCcher.example:{port}/x",
        f"http://pypi.org@unlisted.example:{port}/x",
        f"http://pypi.org%2F@unlisted.example:{port}/x",
        f"http://unlisted.example:{port}\\@pypi.org/x",
        f"http://pypi.org\\@unlisted.example:{port}/x",
        f"http://unlisted.example:{port}#@pypi.org/x",
        f"http://unlisted.example:{port}?@pypi.org/x",
        f"pypi.org@unlisted.example:{port}/x",
        f"//unlisted.example:{port}/x",
        f"https:unlisted.example:{port}/x",
        f"https:/unlisted.example:{port}/x",
    ]
    return urls + idn3._swept(port)


def _ask(tool: str, url: str, kept) -> str | None:
    """Make the request the tool makes, and say what its card is asked."""

    method = "web_download" if tool == "download" else "web_fetch"
    named = egress.ask_host_for_call(method, [{"url": url}])
    try:
        if tool == "fetch":
            webtools.web_fetch(url, timeout=5)
        elif tool == "probe":
            webtools.web_fetch(url, timeout=5, method="HEAD")
        else:
            webtools.web_download(url, kept, timeout=5)
    except Exception:  # noqa: BLE001 - how it ends is not what is asked here
        pass
    return named


@pytest.mark.parametrize("tool", ["fetch", "probe", "download"])
def test_no_name_is_resolved_that_the_card_was_not_asked_about(
    host, any_port, tmp_path, tool
):
    """Whatever a request for a swept URL asks a resolver for, the card was
    asked about that host. Every host here but pypi.org and github.com is
    outside the categories, so a name resolved with no card to its name is
    a request nobody approved."""

    listed = {"pypi.org", "github.com"}
    unasked: list[str] = []
    resolved = 0
    for url in _swept(any_port.port):
        for seen in (any_port.asked, any_port.dialled, any_port.hits):
            del seen[:]
        named = _ask(tool, url, tmp_path / "kept.bin")
        names = _names(any_port)
        resolved += bool(names)
        if names - listed - {named}:
            unasked.append(f"{url!a}: card {named!a}, resolved {sorted(names)!a}")

    assert unasked == []
    # The sweep does reach a resolver: measured, 719 of the 3,027 URLs.
    assert resolved > 700


@pytest.mark.parametrize("tool", ["fetch", "probe", "download"])
def test_each_tool_asks_for_a_host_alone_over_https(any_port, tmp_path, tool):
    """The scheme rule is one function, and each of the three applies it."""

    named = _ask(tool, "unlisted.example/x", tmp_path / "kept.bin")

    # ``scene`` runs with egress mode off: the card is asked about nothing.
    assert named is None
    assert _names(any_port) == {"unlisted.example"}
    assert {port for _address, port in any_port.dialled} == {443}


def test_a_probe_asked_for_directly_applies_the_rule_too(any_port):
    """``openai4s doctor`` calls the probe itself, not through a fetch."""

    try:
        webtools.web_probe("unlisted.example/x", timeout=5)
    except Exception:  # noqa: BLE001 - how it ends is not what is asked here
        pass

    assert _names(any_port) == {"unlisted.example"}
    assert {port for _address, port in any_port.dialled} == {443}


def test_the_allowlist_refused_such_a_url_already(any_port, monkeypatch):
    """Under ``allowlist`` every hop is asked about as the fetch reads it."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")

    with pytest.raises(egress.EgressBlocked) as refusal:
        webtools.web_fetch("evil.example://pypi.org/x", timeout=5)

    assert "'evil.example'" in str(refusal.value)
    assert any_port.asked == []
