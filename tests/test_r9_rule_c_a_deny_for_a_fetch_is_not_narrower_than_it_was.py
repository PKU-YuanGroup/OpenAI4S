"""R9-RULE-3: a deny or an ask for a fetch is not narrower than it was.

R9-RULE-1 made the text a rule for ``web_fetch`` or ``web_download`` is asked
about the host the request goes to, and asked a deny or an ask about that
text alone. Two kinds of rule then stopped answering.

One whose pattern needs the ``www.`` the request names. The text holds no
``www.``, so a deny of ``*.plain.example`` let ``http://WWW.plain.example/``
through, which it denied before, and a redirect to ``www.plain.example``.
It never denied ``https://www.plain.example/``: the text of that URL has
held no ``www.`` since the first release.

And one kept under the text an earlier build asked by. A card that is
answered "deny" and remembered stores the text on it, and that text was cut
out of the URL as typed: ``pl%61in.example``, ``plain.example?x``, ``HTTP:``.
None of those is the host's name in any spelling, and each stopped denying
the URL it was stored for. So did a deny with a pattern in its port
(``plain.example:4*``) for a URL typed with ``:443``.

Now a deny or an ask is asked about three texts: the host the request goes
to, that host with the ``www.`` the request names, and the text the rule was
asked by before (``webtools.also_asked``). An allow is asked about the first
alone: it answers for the text it holds.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``: every name is
answered with one address, and a socket connects only to the stand-in.
"""

from __future__ import annotations

import re

import pytest

from openai4s import webtools
from openai4s.storage.permissions import _target_matches, perm_match
from openai4s.store import Store
from openai4s.tools.registry import get_tool
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card
from tests import test_r9_rule_a_fetch_rule_is_asked_about_the_host_requested as rule1

scene = card.scene
any_port = card.any_port
host = card.host

TOOLS = ("web_fetch", "web_download")


def _as_typed(url: str) -> str:
    """The text a rule was asked about in every release: the URL as typed,
    after a lower-case scheme and ``www.``, cut at a slash."""

    return re.sub(r"^https?://(www\.)?", "", url).split("/")[0]


@pytest.fixture
def store(tmp_path):
    kept = Store(tmp_path / "rules.db")
    try:
        yield kept
    finally:
        kept.close()


def _rule(kept, tool: str, pattern: str, decision: str) -> str:
    return kept.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern=pattern, decision=decision
    )


def _answer(kept, tool: str, url: str) -> str:
    """What the rules answer for a call with ``url``, asked as the Host asks."""

    return kept.resolve_permission(
        root_frame_id="root-rule3",
        project_id="default",
        tool=tool,
        pattern_input=get_tool(tool).permission_target({"url": url, "path": "a.bin"}),
        also_asked=webtools.also_asked(url),
    )


# -- the texts ------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, target, others",
    [
        ("https://plain.example/x", "plain.example", ()),
        ("plain.example/x", "plain.example", ()),
        # The ``www.`` a request names; the text as typed held none.
        ("https://www.plain.example/x", "plain.example", ("www.plain.example",)),
        ("www.plain.example/x", "plain.example", ("www.plain.example",)),
        (
            "http://WWW.Plain.Example/x",
            "plain.example",
            ("www.plain.example", "WWW.Plain.Example"),
        ),
        (
            "https://www.plain.example:8443/x",
            "plain.example:8443",
            ("www.plain.example:8443",),
        ),
        # The text as typed, where that is not the host.
        ("HTTPS://plain.example/x", "plain.example", ("HTTPS:",)),
        ("http://pl%61in.example/x", "plain.example", ("pl%61in.example",)),
        ("http://plain%2Eexample/x", "plain.example", ("plain%2Eexample",)),
        ("http://plain.example?x", "plain.example", ("plain.example?x",)),
        # Both, where the text as typed stood after a ``www.``.
        (
            "http://www.pl%61in.example/x",
            "plain.example",
            ("www.plain.example", "pl%61in.example"),
        ),
        ("https://plain.example:443/x", "plain.example", ("plain.example:443",)),
        ("https://PLAIN.example:8443/x", "plain.example:8443", ("PLAIN.example:8443",)),
        ("http://[::1]/x", "::1", ("[::1]",)),
        ("http://[::1]:8080/x", "[::1]:8080", ()),
        # A text with nothing in it is none to ask about.
        ("http://www./x", "www", ()),
        # No request is made for these: the one text, as it was.
        ("https://a@plain.example/x", "a@plain.example", ()),
        ("https://plain.example:+80/x", "plain.example:+80", ()),
        ("https://", "", ()),
        ("", "", ()),
    ],
)
def test_what_a_deny_or_an_ask_is_asked_about(url, target, others):
    assert webtools.rule_target(url) == target
    assert webtools.also_asked(url) == others


def test_the_host_asks_those_texts_for_a_fetch_and_for_no_other_call():
    from openai4s.host_dispatch import _also_asked

    url = "HTTPS://www.plain.example/x"
    for tool in TOOLS:
        assert _also_asked(tool, [{"url": url, "path": "a.bin"}]) == (
            "www.plain.example",
            "HTTPS:",
        )
        assert _also_asked(tool, []) == ()
        assert _also_asked(tool, ["not a mapping"]) == ()
    for other in ("request_network_access", "mcp_call", "bash", "web_search"):
        assert _also_asked(other, [{"url": url, "domain": url}]) == ()


# -- a rule that needs the www. of the request ---------------------------------------

WITH_WWW = [
    "https://www.plain.example/x",
    "http://WWW.plain.example/x",
    "www.plain.example/x",
    "HTTPS://Www.Plain.Example./x",
]


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize(
    "pattern",
    [
        "*.plain.example",
        "*.Plain.Example",
        "www.*",
        "www.plain.*",
        "w*.plain.example",
        "[w]ww.plain.example",
        "???.plain.example",
    ],
)
def test_a_pattern_that_needs_the_www_answers_for_a_request_that_names_it(
    store, tool, decision, pattern
):
    _rule(store, tool, "*", "allow")
    _rule(store, tool, pattern, decision)

    for url in WITH_WWW:
        assert _answer(store, tool, url) == decision, url
    # The host without it is another name to such a pattern, as it was.
    assert _answer(store, tool, "https://plain.example/x") == "allow"
    assert _answer(store, tool, "https://www.other.test/x") == (
        decision if pattern == "www.*" else "allow"
    )


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize(
    ("pattern", "url"),
    [
        # The class as typed, the text around it in lower case.
        ("[!A-Z]*.Example.ORG", "https://x.example.org/a"),
        # The class in lower case: a host is asked about in lower case.
        ("[0-Z]*.example.org", "https://x.example.org/a"),
        # A class that begins a text read as an address in brackets.
        ("[!:]*.Example.ORG", "https://x.example.org/a"),
        ("[!:]*.Example.ORG:8443", "https://x.example.org:8443/a"),
    ],
)
def test_a_deny_typed_with_a_class_answers_for_the_host_its_class_names(
    store, tool, decision, pattern, url
):
    """R7-REV-6, R9-REV-5: a deny typed with a character class is kept as
    typed and read each way a class may be meant. No test here typed one,
    and with any of those readings gone each of these denied nothing."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, pattern, decision)

    assert _answer(store, tool, url) == decision
    assert _answer(store, tool, "https://x.other.test/a") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_with_a_port_answers_for_the_www_of_that_port(store, tool):
    _rule(store, tool, "*", "allow")
    _rule(store, tool, "*.plain.example:8443", "deny")

    assert _answer(store, tool, "https://www.plain.example:8443/x") == "deny"
    assert _answer(store, tool, "https://www.plain.example:9000/x") == "allow"
    assert _answer(store, tool, "https://www.plain.example/x") == "allow"


# -- a rule kept under the text it was asked by ----------------------------------------

#: ``the text a card held -> the URL it was the card of``. Each was denied
#: by a deny of that text in every release.
KEPT = {
    "with_an_escaped_letter": ("pl%61in.example", "http://pl%61in.example/x"),
    "with_an_escaped_letter_after_www": (
        "pl%61in.example",
        "http://www.pl%61in.example/x",
    ),
    "with_an_escaped_letter_in_capitals": (
        "PL%41IN.example",
        "http://PL%41IN.example/x",
    ),
    "with_an_escaped_dot": ("plain%2Eexample", "http://plain%2Eexample/x"),
    "with_an_escaped_dot_after_it": ("plain.example%2E", "http://plain.example%2E/x"),
    "with_an_escaped_port": ("%70lain.example:8443", "http://%70lain.example:8443/x"),
    "with_a_query_and_no_slash": ("plain.example?x", "http://plain.example?x"),
    "with_a_fragment_and_no_slash": ("plain.example#x", "http://plain.example#x"),
    "after_http_in_capitals": ("HTTP:", "HTTP://plain.example/x"),
    "after_https_in_capitals": ("HTTPS:", "HTTPS://plain.example/x"),
    "after_https_in_mixed_case": ("Https:", "Https://plain.example/x"),
    "with_www_in_capitals": ("WWW.plain.example", "http://WWW.plain.example/x"),
    "in_escaped_utf8": ("b%C3%BCcher.example", "http://b%C3%BCcher.example/x"),
    "a_pattern_in_the_port": ("plain.example:4*", "https://plain.example:443/x"),
    "a_pattern_for_the_port": ("plain.example:*", "http://plain.example:80/x"),
    "a_class_in_the_port": ("plain.example:[48]0", "http://plain.example:80/x"),
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize("form", list(KEPT))
def test_a_rule_kept_under_the_text_it_was_asked_by_still_answers(
    store, tool, decision, form
):
    kept, url = KEPT[form]
    assert perm_match(_as_typed(url), kept), "it answered for this URL before"
    _rule(store, tool, "*", "allow")
    _rule(store, tool, kept, decision)

    assert _answer(store, tool, url) == decision
    assert _answer(store, tool, "https://other.test/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize(
    "pattern", [" *", "* ", " plain.example", "plain.example ", "\tplain.example"]
)
def test_a_deny_or_an_ask_is_read_without_a_blank_around_it(
    store, tool, decision, pattern
):
    """Since R9-RULE-1, which did not say so: such a rule matched no call in
    any release, and is read as the network rules read a name. An allow is
    not."""

    assert not perm_match("plain.example", pattern), "as typed, it matches no host"
    _rule(store, tool, "*", "allow")
    blank = _rule(store, tool, pattern, decision)

    assert _answer(store, tool, "https://plain.example/x") == decision

    store.delete_permission_rule(blank)
    _rule(store, tool, "*", "ask")
    _rule(store, tool, pattern, "allow")

    assert _answer(store, tool, "https://plain.example/x") == "ask"


# -- an allow is asked about its one text ------------------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    "kept, url",
    [
        ("*.plain.example", "https://www.plain.example/x"),
        ("*.plain.example", "http://WWW.plain.example/x"),
        ("www.*", "www.plain.example/x"),
        ("www.plain.example", "https://www.plain.example/x"),
        ("HTTPS:", "HTTPS://other.test/x"),
        ("HTTP:", "HTTP://plain.example/x"),
        ("pl%61in.example", "http://pl%61in.example/x"),
        ("plain.example?x", "http://plain.example?x"),
        ("plain.example:4*", "https://plain.example:443/x"),
    ],
)
def test_an_allow_answers_for_none_of_the_other_texts(store, tool, kept, url):
    """What a deny is asked about besides the target opens nothing."""

    _rule(store, tool, "*", "ask")
    _rule(store, tool, kept, "allow")

    assert _answer(store, tool, url) == "ask"


@pytest.mark.parametrize("tool", TOOLS)
def test_an_ask_for_the_www_is_asked_beside_an_allow_of_the_host(store, tool):
    """The allow answers for the host; the ask is the longer text, and the
    one that names the request as it was made."""

    _rule(store, tool, "plain.example", "allow")
    _rule(store, tool, "*.plain.example", "ask")

    assert _answer(store, tool, "https://www.plain.example/x") == "ask"
    assert _answer(store, tool, "https://plain.example/x") == "allow"


def test_a_call_asked_about_one_text_is_resolved_as_it_was(store):
    """``also_asked`` is for a fetch. Left out, a rule is asked about the
    target alone, as every other call's is."""

    _rule(store, "web_fetch", "*", "allow")
    _rule(store, "web_fetch", "*.plain.example", "deny")
    _rule(store, "bash", "ls *", "allow")
    _rule(store, "bash", "rm *", "deny")

    def answer(tool: str, target: str, **more) -> str:
        return store.resolve_permission(tool=tool, pattern_input=target, **more)

    assert answer("web_fetch", "plain.example") == "allow"
    assert answer("web_fetch", "plain.example", also_asked=()) == "allow"
    assert answer("web_fetch", "plain.example", also_asked=("", "")) == "allow"
    assert answer("bash", "ls -la") == "allow"
    assert answer("bash", "ls -la", also_asked=("rm -rf x",)) == "deny"


# -- every URL swept --------------------------------------------------------------------

#: Patterns a person types for a host, beside the text of each URL itself.
_PATTERNS = [
    "*.example",
    "*.plain.example",
    "www.*",
    "WWW.*",
    "*:443",
    "*:80",
    "*:8*",
    "plain.example:4*",
    "HTTP*",
    "Http*",
    "*%*",
    "*?*",
    "*#*",
    "*@*",
    "[A-Z]*",
    "*.",
    "evil*",
    "*pypi.org*",
    "unlisted.example*",
    "?*",
]


def _urls(port: int) -> list[str]:
    urls = card._swept(port) + list(rule1.SPELLINGS.values())
    urls += [url for _kept, url in KEPT.values()] + WITH_WWW
    return list(dict.fromkeys(urls))


def test_no_deny_or_ask_is_narrower_than_the_text_it_was_asked_by(any_port):
    """Every URL of the R9-CARD-1 sweep and of R9-RULE-1, against the text a
    card of that URL held and against a person's patterns: where a rule
    matched the text it was asked by in every release, it matches one of
    the texts it is asked by now."""

    urls = _urls(any_port.port)
    before = {url: _as_typed(url) for url in urls}
    now = {url: (webtools.rule_target(url), *webtools.also_asked(url)) for url in urls}
    checked = 0
    for url in urls:
        for pattern in (before[url], *_PATTERNS):
            if not pattern or not perm_match(before[url], pattern):
                continue
            for decision in ("deny", "ask"):
                assert any(
                    _target_matches("web_fetch", decision, text, pattern)
                    for text in now[url]
                ), ascii((url, pattern, now[url]))
            checked += 1
    assert len(urls) > 3000 and checked > 9000, (len(urls), checked)


def test_a_sample_of_kept_texts_against_every_url(any_port):
    """One text in twenty of the sweep, as a kept deny, against every URL."""

    urls = _urls(any_port.port)
    before = {url: _as_typed(url) for url in urls}
    now = {url: (webtools.rule_target(url), *webtools.also_asked(url)) for url in urls}
    kept = sorted({text for text in before.values() if text})[::20]
    matched = 0
    for pattern in kept:
        for url in urls:
            if not perm_match(before[url], pattern):
                continue
            matched += 1
            assert any(
                _target_matches("web_download", "deny", text, pattern)
                for text in now[url]
            ), ascii((url, pattern, now[url]))
    assert len(kept) > 100 and matched >= len(kept), (len(kept), matched)


# -- through the Host ----------------------------------------------------------------------

#: ``a deny -> a URL over http it denied, or never denied and names``.
THROUGH_THE_HOST = {
    "a_pattern_before_the_host_and_www_in_capitals": (
        "*.plain.example",
        "http://WWW.plain.example/b",
    ),
    "a_pattern_before_the_host_and_www": (
        "*.plain.example",
        "http://www.plain.example/b",
    ),
    "www_and_a_pattern": ("www.*", "http://www.plain.example/b"),
    "kept_with_an_escaped_letter": KEPT["with_an_escaped_letter"],
    "kept_with_an_escaped_dot": KEPT["with_an_escaped_dot"],
    "kept_with_a_query": KEPT["with_a_query_and_no_slash"],
    "kept_after_a_scheme_in_capitals": KEPT["after_http_in_capitals"],
    "kept_with_a_pattern_in_the_port": KEPT["a_pattern_in_the_port"],
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", list(THROUGH_THE_HOST))
def test_no_request_is_made_where_such_a_deny_answers(
    host, any_port, monkeypatch, tool, form
):
    """With the network rules off, where the tool's rule is all there is."""

    pattern, url = THROUGH_THE_HOST[form]
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for kept, decision in (("*", "allow"), (pattern, "deny")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    host.frame_id = f"frame-rule3-{tool}-{form}"

    result = host(tool, [{"url": url, "path": "a.bin"}])

    assert "standing 'deny' permission rule" in result["error"], result
    assert card._names(any_port) == set()
    assert any_port.hits == []


@pytest.mark.parametrize("tool", TOOLS)
def test_the_host_without_www_is_requested_as_before(host, any_port, monkeypatch, tool):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for kept, decision in (("*", "allow"), ("*.plain.example", "deny")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    host.frame_id = f"frame-rule3-apex-{tool}"

    result = host(tool, [{"url": "http://plain.example/b", "path": "a.bin"}])

    assert "error" not in result, result
    assert [(path, named) for _method, path, named in any_port.hits] == [
        ("/b", "plain.example")
    ]


@pytest.mark.parametrize("tool", TOOLS)
def test_an_ask_for_the_www_raises_the_card_of_the_host(
    host, any_port, monkeypatch, tool
):
    """The card, and a rule remembered from it, are for the target."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for kept, decision in (("*", "allow"), ("*.plain.example", "ask")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    frame = f"frame-rule3-ask-{tool}"
    host.frame_id = frame

    cards, result = card._decided(
        host,
        frame,
        lambda: host(tool, [{"url": "http://www.plain.example/b", "path": "a.bin"}]),
        allow=True,
    )

    assert cards == [(tool, "plain.example")]
    assert "error" not in result, result
    assert [named for _method, _path, named in any_port.hits] == ["www.plain.example"]


#: A ``Location`` and whether a deny of ``*.plain.example`` stops the hop.
HOPS = {
    "to_the_www": ("http://www.plain.example:{port}/x", True),
    "to_the_www_in_capitals": ("HTTP://WWW.Plain.Example:{port}/x", True),
    "to_a_name_under_it": ("http://sub.plain.example:{port}/x", True),
    "to_the_host_without_www": ("http://plain.example:{port}/x", False),
    "to_another_host": ("http://www.second.example:{port}/x", False),
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", list(HOPS))
def test_a_hop_is_asked_about_the_www_it_names(host, any_port, monkeypatch, tool, form):
    """R9-RULE-2 asks the tool's deny of every hop, as the first URL is
    asked: about the same texts."""

    location, stopped = HOPS[form]
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for kept, decision in (("*", "allow"), ("*.plain.example", "deny")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    host.frame_id = f"frame-rule3-hop-{tool}-{form}"
    port = any_port.port
    any_port.redirects["/go"] = location.format(port=port).encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    paths = [path for _method, path, _named in any_port.hits]
    if stopped:
        assert "redirected" in result["error"], result
        assert "standing 'deny' permission rule" in result["error"], result
        assert paths == ["/go"]
    else:
        assert "error" not in result, result
        assert paths == ["/go", "/x"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_hop_is_asked_about_the_text_a_kept_deny_holds(
    host, any_port, monkeypatch, tool
):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    port = any_port.port
    for kept, decision in (("*", "allow"), (f"pl%61in.example:{port}", "deny")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    host.frame_id = f"frame-rule3-kept-hop-{tool}"
    any_port.redirects["/go"] = f"http://pl%61in.example:{port}/x".encode()

    result = host(tool, [{"url": f"http://first.example:{port}/go", "path": "a.bin"}])

    assert "redirected" in result["error"], result
    assert [path for _method, path, _named in any_port.hits] == ["/go"]
