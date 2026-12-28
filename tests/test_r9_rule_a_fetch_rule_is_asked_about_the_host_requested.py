"""R9-RULE-1: a rule for a fetch or a download is asked about the host requested.

A permission rule written for ``web_fetch`` or ``web_download`` is matched
against a text cut out of the call's URL: what follows a lower-case
``http://`` or ``https://`` (and a ``www.``), up to the first slash. That is
the URL as it was typed, and the request reads it another way.

So a rule answered for the writing and not for the host. A deny of
``plain.example`` denied ``https://plain.example/x``, and let the same host
through written with ``:443``, in capitals, with a dot after it, with ``?x``
or ``#x`` and no slash, with an escaped letter, in full-width letters, or
after ``HTTPS://``. And for a URL after ``HTTPS://`` the text was ``HTTPS:``.
That was the target on the approval card; an "always allow" stored it, and
the rule then allowed every URL written that way, whatever its host.

Now the text is the host the request goes to, as the network rules read it
(``webtools.rule_target``): in lower case and in ASCII, without ``www.``, and
with its port where that is not the scheme's own. A deny or an ask is read as
one for the network card is, against that host: in whatever spelling it was
typed or stored, short of percent-escapes in a rule typed without a scheme
and of numbers that are not an address in dotted form, for every port where
it names none and for its own where it names one. An allow answers for the
text it holds, as before.

Offline, on the stand-in of
``tests/test_r9_idn_a_fetch_dials_the_name_the_rules_read.py``: every name is
answered with one address, and a socket connects only to the stand-in.
"""

from __future__ import annotations

import re
import threading

import pytest

from openai4s import egress, webtools
from openai4s.host_dispatch import _gate_target, _step_begin
from openai4s.permissions import broker
from openai4s.storage.permissions import _target_matches
from openai4s.store import Store
from openai4s.tools.registry import get_tool
from tests import test_r9_card_the_card_names_the_host_a_fetch_goes_to as card
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look

scene = card.scene
any_port = card.any_port
host = card.host

TOOLS = ("web_fetch", "web_download")

_FULL_WIDTH = "".join(chr(0xFEE0 + ord(letter)) for letter in "plain")

#: One host, written the ways a URL can write it. Asked for over https on
#: its own port, so the text a rule is asked about is the host alone.
SPELLINGS = {
    "as_a_rule_names_it": "https://plain.example/x",
    "with_www": "https://www.plain.example/x",
    "with_no_scheme": "plain.example/x",
    "with_its_own_port": "https://plain.example:443/x",
    "over_http_with_its_own_port": "http://plain.example:80/x",
    "with_the_port_in_zeros": "https://plain.example:0443/x",
    "with_an_empty_port": "https://plain.example:/x",
    "in_capitals": "https://PLAIN.example/x",
    "with_a_dot_after_it": "https://plain.example./x",
    "with_a_query_and_no_slash": "https://plain.example?x",
    "with_a_fragment_and_no_slash": "https://plain.example#x",
    "after_a_scheme_in_capitals": "HTTPS://plain.example/x",
    "after_a_scheme_in_mixed_case": "Https://plain.example/x",
    "with_www_in_capitals": "https://WWW.plain.example/x",
    "with_an_escaped_dot": "https://plain%2Eexample/x",
    "with_an_escaped_letter": "https://pl%61in.example/x",
    "in_full_width_letters": f"https://{_FULL_WIDTH}.example/x",
    "with_an_ideographic_stop": f"https://plain.example{chr(0x3002)}/x",
    "with_a_user_sign_in_the_fragment": "https://plain.example#@other.example/x",
}


def _as_typed(url: str) -> str:
    """The text a rule was asked about: the URL as typed, cut at a slash."""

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


def _text(url: str, tool: str = "web_fetch") -> str:
    """The text a rule for ``tool`` is asked about for a call with ``url``."""

    return get_tool(tool).permission_target({"url": url, "path": "a.bin"})


def _answer(kept, tool: str, url: str) -> str:
    return kept.resolve_permission(
        root_frame_id="root-rule1",
        project_id="default",
        tool=tool,
        pattern_input=_text(url, tool),
    )


# -- the text a rule is asked about --------------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", list(SPELLINGS))
def test_one_host_is_one_text_however_it_is_written(tool, form):
    assert _text(SPELLINGS[form], tool) == "plain.example"


@pytest.mark.parametrize(
    "url, text",
    [
        ("https://plain.example:8443/x", "plain.example:8443"),
        ("http://plain.example:8080/x", "plain.example:8080"),
        ("plain.example:8443/x", "plain.example:8443"),
        # The other scheme's port is not this one's own.
        ("http://plain.example:443/x", "plain.example:443"),
        ("https://plain.example:80/x", "plain.example:80"),
        ("https://PLAIN.example:08443/x", "plain.example:8443"),
        # The client decodes the authority before it looks for the port.
        ("https://plain.example:%38443/x", "plain.example:8443"),
        ("http://localhost:8000/x", "localhost:8000"),
        ("http://127.0.0.1:8000/x", "127.0.0.1:8000"),
        ("http://[::1]:8080/x", "[::1]:8080"),
        ("http://[::1]/x", "::1"),
        (f"https://b{chr(0xFC)}cher.example/x", "xn--bcher-kva.example"),
        ("https://b%C3%BCcher.example/x", "xn--bcher-kva.example"),
    ],
)
def test_a_port_that_is_not_the_schemes_own_is_part_of_the_text(url, text):
    assert _text(url) == text
    assert _text(url, "web_download") == text


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://",
        "https://a@plain.example/x",
        "HTTPS://a:b@plain.example/x",
        "https://plain.example:+80/x",
        "https://plain.example:65536/x",
        "https://16843009/x",
        "http://127.0.0.1:80\\@plain.example/x",
        f"https://plain.example{chr(0xA0)}/x",
    ],
)
def test_a_url_no_request_is_made_for_is_asked_about_as_it_was(url):
    """Refused for the way it is written, before a rule is asked: the text
    is the one it was, and names no host a request goes to."""

    with pytest.raises((ValueError, webtools.SSRFBlocked)):
        webtools.refuse_as_written(url)
    assert _text(url) == _as_typed(url)
    assert _text(url, "web_download") == _as_typed(url)


@pytest.mark.parametrize("tool", TOOLS)
def test_the_tool_the_gate_and_the_step_read_the_one_text(tool):
    url = "HTTPS://WWW.Plain.Example:443/x?y"
    arguments = {"url": url, "path": "a.bin"}

    assert get_tool(tool).permission_target(arguments) == "plain.example"
    assert _gate_target(tool, [arguments]) == "plain.example"
    assert webtools.rule_target(url) == "plain.example"
    _kind, title, _shown = _step_begin(tool, [arguments])
    assert title.endswith(" plain.example")


def test_two_writings_of_a_host_are_one_resource_to_a_fetch():
    """A fetch's resource key is made of its target; a download's is its URL."""

    fetch = get_tool("web_fetch")
    assert fetch.resource_keys({"url": "HTTPS://WWW.Plain.Example:443/x"}) == (
        fetch.resource_keys({"url": "https://plain.example/z"})
    )


def test_a_batch_names_the_host_of_each_url_as_a_fetch_of_it_does():
    """``web_fetch_many`` hands each URL to ``web_fetch``; the hosts among its
    own resource keys are named the same way."""

    fetch, many = get_tool("web_fetch"), get_tool("web_fetch_many")
    urls = [
        "HTTPS://WWW.Plain.Example:443/x",
        "https://plain.example/z",
        "http://Other.Example:8443/",
        "http://pl%61in.example?x",
    ]
    fixed = many.resource_keys({})

    keys = many.resource_keys({"urls": urls})

    assert keys[: len(fixed)] == fixed
    assert keys[len(fixed) :] == (
        fetch.resource_keys({"url": "https://plain.example/"})[0],
        fetch.resource_keys({"url": "http://other.example:8443/"})[0],
    )


# -- a deny, however the URL is written ---------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", list(SPELLINGS))
def test_a_deny_of_a_host_denies_every_writing_of_it(store, tool, form):
    _rule(store, tool, "*", "allow")
    _rule(store, tool, "plain.example", "deny")

    assert _answer(store, tool, SPELLINGS[form]) == "deny"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize(
    "url",
    [
        "https://plain.example:8443/x",
        "http://plain.example:8080/x",
        "http://plain.example:443/x",
        "plain.example:1/x",
    ],
)
def test_a_deny_or_an_ask_that_names_no_port_is_one_for_every_port(
    store, tool, decision, url
):
    _rule(store, tool, "*", "allow")
    _rule(store, tool, "plain.example", decision)

    assert _answer(store, tool, url) == decision


#: A deny as a person types a host, or as an earlier build stored one from
#: the card of a URL written that way.
TYPED_OR_KEPT = {
    "in_capitals": "Plain.Example",
    "with_a_dot_after_it": "plain.example.",
    "as_a_url": "https://plain.example/",
    "with_www": "www.plain.example",
    "with_www_in_capitals": "WWW.Plain.Example",
    "with_the_port_https_asks_on": "plain.example:443",
    "with_the_port_http_asks_on": "plain.example:80",
    "under_a_glob": "*.example",
    "in_full_width_letters": f"{_FULL_WIDTH}.example",
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize("typed", list(TYPED_OR_KEPT))
def test_a_deny_or_an_ask_is_read_in_whatever_spelling_it_holds(
    store, tool, decision, typed
):
    _rule(store, tool, "*", "allow")
    _rule(store, tool, TYPED_OR_KEPT[typed], decision)

    assert _answer(store, tool, "https://plain.example/x") == decision
    assert _answer(store, tool, "https://www.plain.example/x") == decision
    assert _answer(store, tool, "https://other.test/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_that_names_a_port_is_one_for_that_port(store, tool):
    """Another port of the host is another service: not closed with it."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, "Plain.Example:8443", "deny")

    assert _answer(store, tool, "https://plain.example:8443/x") == "deny"
    assert _answer(store, tool, "http://PLAIN.example:08443/x") == "deny"
    assert _answer(store, tool, "https://plain.example/x") == "allow"
    assert _answer(store, tool, "https://plain.example:9000/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_with_a_schemes_own_port_is_not_one_for_another(store, tool):
    """The text of a URL on its scheme's own port holds no port, so a deny
    typed with 443 is one for the host wherever the URL names none."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, "plain.example:443", "deny")

    assert _answer(store, tool, "https://plain.example/x") == "deny"
    assert _answer(store, tool, "http://plain.example:443/x") == "deny"
    assert _answer(store, tool, "https://plain.example:8443/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_kept_for_an_address_in_brackets_is_one_for_that_address(store, tool):
    """The text of ``http://[::1]/x`` was ``[::1]``; it is the address now,
    and in brackets before a port."""

    _rule(store, tool, "*", "allow")
    kept = _rule(store, tool, "[::1]", "deny")

    assert _answer(store, tool, "http://[::1]/x") == "deny"
    assert _answer(store, tool, "http://[::1]:8080/x") == "deny"
    assert _answer(store, tool, "http://[::2]/x") == "allow"

    store.delete_permission_rule(kept)
    _rule(store, tool, "[::1]:8080", "deny")

    assert _answer(store, tool, "http://[::1]:8080/x") == "deny"
    assert _answer(store, tool, "http://[::1]:9090/x") == "allow"
    assert _answer(store, tool, "http://[::1]/x") == "allow"


def _wide(text: str) -> str:
    """``text`` as an input method left in full-width mode types it."""

    return "".join(chr(0xFEE0 + ord(letter)) for letter in text)


#: One address typed without brackets, in full width as far as it says.
ADDRESS_TYPED = {
    "in_half_width": "::100:0",
    "in_full_width": _wide("::100:0"),
    "in_full_width_but_the_last_group": _wide("::100:") + "0",
    "in_full_width_but_the_last_colon": _wide("::100") + ":0",
    "with_its_first_colons_in_full_width": _wide("::") + "100:0",
    "with_a_space_before_it": " " + _wide("::100") + ":0",
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize("typed", list(ADDRESS_TYPED))
def test_an_address_typed_without_brackets_names_no_port(store, tool, decision, typed):
    """What stands behind its last colon is its last group. With only that
    colon in half width it was read as a port, and the rule answered for no
    request."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, ADDRESS_TYPED[typed], decision)

    assert _answer(store, tool, "http://[::100:0]/x") == decision
    assert _answer(store, tool, "http://[::100:0]:8443/x") == decision
    assert _answer(store, tool, "http://[::100]/x") == "allow"
    assert _answer(store, tool, "http://[::101:0]/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_last_group_that_was_read_as_a_port_is_still_read_so(store, tool):
    """A deny is not made narrower: this one denied ``[::1]:8443`` before."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, _wide("::1") + ":8443", "deny")

    assert _answer(store, tool, "http://[::1:8443]/x") == "deny"
    assert _answer(store, tool, "http://[::1]:8443/x") == "deny"
    assert _answer(store, tool, "http://[::1]/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    "typed",
    [
        "http\uff1a//ports.example:8443",
        _wide("http://ports.example") + ":8443",
        "user\uff1apw@ports.example:8443",
    ],
)
def test_a_port_typed_after_a_full_width_colon_elsewhere_still_counts(
    store, tool, typed
):
    """Only an address is read whole. These are none: the deny is one for the
    port it names, and other ports of the host stay open."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, typed, "deny")

    assert _answer(store, tool, "http://ports.example:8443/x") == "deny"
    assert _answer(store, tool, "http://ports.example:9000/x") == "allow"
    assert _answer(store, tool, "http://ports.example/x") == "allow"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_is_asked_about_the_name_idna_2008_spells_another_way(store, tool):
    """As a deny for the network card is (R9-REV-3): typed with a sharp s it
    is stored reading ``ss``, and a client that follows IDNA 2008 asks for
    the name under an ``xn--`` label."""

    _rule(store, tool, "*", "allow")
    _rule(store, tool, f"stra{chr(0xDF)}e.example", "deny")

    assert _answer(store, tool, "https://strasse.example/x") == "deny"
    assert _answer(store, tool, "https://xn--strae-oqa.example/x") == "deny"
    assert _answer(store, tool, "https://strase.example/x") == "allow"


# -- an allow answers for the text it holds --------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
def test_an_allow_answers_for_its_host_and_its_port_alone(store, tool):
    _rule(store, tool, "*", "ask")
    _rule(store, tool, "plain.example", "allow")

    for form in SPELLINGS:
        assert _answer(store, tool, SPELLINGS[form]) == "allow", form
    assert _answer(store, tool, "https://plain.example:8443/x") == "ask"
    assert _answer(store, tool, "https://other.test/x") == "ask"
    assert _answer(store, tool, "https://xplain.example/x") == "ask"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    "kept",
    ["HTTPS:", "HTTP:", "Plain.Example", "plain.example:443", "www.plain.example"],
)
def test_an_allow_kept_under_another_text_opens_nothing(store, tool, kept):
    """What an earlier build stored from the card of a URL written its own
    way. It answered for that writing; it is not read as a host's name, and
    the call is asked about again."""

    _rule(store, tool, "*", "ask")
    _rule(store, tool, kept, "allow")

    for url in (
        "HTTPS://plain.example/x",
        "HTTP://plain.example/x",
        "https://Plain.Example/x",
        "https://plain.example:443/x",
        "https://www.plain.example/x",
        "HTTPS://other.test/x",
    ):
        assert _answer(store, tool, url) == "ask", url


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("tail", ["?*", "#*", "?x=*", "#@*"])
def test_a_query_or_a_fragment_writes_no_pattern_into_a_rule(store, tool, tail):
    """The text of ``https://plain.example?*`` held the query. Remembered as
    an allow it was a pattern, and answered for ``plain.example.other.test``."""

    text = _text("https://plain.example" + tail, tool)
    assert text == "plain.example"
    _rule(store, tool, "*", "ask")
    _rule(store, tool, text, "allow")

    assert _answer(store, tool, "https://plain.example/x") == "allow"
    assert _answer(store, tool, "https://plain.example.other.test/x") == "ask"
    assert _answer(store, tool, "https://plain.examplex/x") == "ask"


def test_the_two_tools_are_the_ones_the_card_is_raised_for():
    from openai4s.storage.permissions import _FETCHES

    assert _FETCHES == egress.ASK_TOOLS == set(TOOLS)


def test_a_rule_for_another_tool_is_matched_as_it_was():
    assert (
        _target_matches("read_file", "deny", "plain.example", "Plain.Example") is False
    )
    assert (
        _target_matches("bash", "deny", "curl plain.example:8443", "plain.example")
        is False
    )
    assert _target_matches("mcp_call", "ask", "server/tool", "SERVER/tool") is False
    assert _target_matches("bash", "deny", "rm -rf x", "rm *") is True


# -- every URL swept ------------------------------------------------------------


def test_a_deny_of_the_host_a_request_goes_to_denies_the_call(store, any_port):
    """Every URL of the R9-CARD-1 sweep. Where a request is made for it, the
    text is the host the network rules read in it, and a deny typed with that
    host denies the call for both tools. Where none is made, the text is the
    one it was."""

    by_host: dict[str, list[str]] = {}
    as_it_was = 0
    for url in card._swept(any_port.port):
        try:
            webtools.refuse_as_written(url)
        except (ValueError, webtools.SSRFBlocked):
            assert _text(url) == _as_typed(url), ascii(url)
            as_it_was += 1
            continue
        read = egress.domain_of(webtools.first_request(url))
        assert read, ascii(url)
        text = _text(url)
        assert _text(url, "web_download") == text
        named = read[4:] if read.startswith("www.") else read
        assert text == named or re.fullmatch(
            re.escape(f"[{named}]" if ":" in named else named) + r":\d+", text
        ), ascii((url, text, read))
        by_host.setdefault(named, []).append(url)

    requested = sum(map(len, by_host.values()))
    assert as_it_was > 2000 and requested > 700, (as_it_was, requested)
    for tool in TOOLS:
        _rule(store, tool, "*", "allow")
    for named, urls in by_host.items():
        rules = [_rule(store, tool, named, "deny") for tool in TOOLS]
        for url in urls:
            for tool in TOOLS:
                assert _answer(store, tool, url) == "deny", ascii((tool, named, url))
        for rule_id in rules:
            store.delete_permission_rule(rule_id)


def test_no_text_of_a_rule_makes_the_match_raise(any_port):
    """A deny or an ask is read for every call of the two tools: every text
    of the R9-LOOK-2 sweep, and the ones above, against every text of this
    sweep, as it is now and as it was."""

    patterns = look.TYPED + [text for text, _denied, _allow in look.CLASSES]
    patterns += list(TYPED_OR_KEPT.values())
    patterns += [
        "",
        ":",
        ":443",
        "*:443",
        "[",
        "[]:1",
        "www.",
        "www.*",
        "x:" + "9" * 5000,
    ]
    targets = set()
    for url in card._swept(any_port.port):
        targets.update((_text(url), _as_typed(url)))

    matched = 0
    for pattern in patterns:
        for target in targets:
            for decision in ("deny", "ask"):
                answer = _target_matches("web_fetch", decision, target, pattern)
                assert answer in (True, False)
                matched += answer
    assert len(targets) > 1000 and matched > 1000, (len(targets), matched)


@pytest.mark.parametrize(
    "pattern", ["www.*", "www.", "WWW.", "www.:443", ":443", ":80", ":"]
)
@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_rule_that_names_no_host_is_not_one_for_every_host(store, pattern, decision):
    """``www.`` is read off a rule typed with a host's name, not off a
    pattern (``www.*`` would be ``*``), and not off a text that is nothing
    else: no name is left, and the matcher reads no pattern as every
    target. Nor is a port with nothing before it a rule for every host on
    that port."""

    _rule(store, "web_fetch", "*", "allow")
    _rule(store, "web_fetch", pattern, decision)

    assert _answer(store, "web_fetch", "https://plain.example/x") == "allow"
    assert _answer(store, "web_fetch", "http://plain.example/x") == "allow"
    assert _answer(store, "web_fetch", "https://plain.example:8443/x") == "allow"


@pytest.mark.parametrize("text", ["", ":", ".", "//"])
@pytest.mark.parametrize("decision", ["deny", "ask"])
def test_a_text_with_no_host_in_it_is_matched_as_typed(text, decision):
    """The text of no URL, or of one refused as written: no host is read in
    it, so a rule for every host on a port is none for it. It is matched as
    it was."""

    assert _target_matches("web_fetch", decision, text, "*:443") is False
    assert _target_matches("web_fetch", decision, text, text) is True


def test_a_port_in_a_rule_is_one_written_in_ascii_digits(store):
    """As in a URL (R9-PORT-1). Full-width digits after the colon are no
    port to this reading, and the text is read as the network rules read
    it: a deny of the host, on every port."""

    full_width = "".join(chr(0xFF10 + int(digit)) for digit in "443")
    _rule(store, "web_fetch", "*", "allow")
    _rule(store, "web_fetch", "plain.example:" + full_width, "deny")

    assert _answer(store, "web_fetch", "https://plain.example/x") == "deny"
    assert _answer(store, "web_fetch", "https://plain.example:8443/x") == "deny"


# -- through the Host -------------------------------------------------------------


def _reaches_the_stand_in(form: str) -> str:
    """The spelling over http, where the stand-in answers on any port."""

    return (
        SPELLINGS[form]
        .replace("https://", "http://")
        .replace("HTTPS://", "HTTP://")
        .replace("Https://", "Http://")
        .replace(":443", ":80")
        .replace(":0443", ":080")
    )


THROUGH_THE_HOST = [form for form in SPELLINGS if form != "with_no_scheme"]


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("form", THROUGH_THE_HOST + ["on_another_port"])
def test_no_request_is_made_for_a_host_the_tools_rule_denies(
    host, any_port, monkeypatch, tool, form
):
    """With the network rules off, where the tool's rule is all there is."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    host.store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern="plain.example", decision="deny"
    )
    host.frame_id = f"frame-rule1-{tool}-{form}"
    url = (
        "http://plain.example:8443/x"
        if form == "on_another_port"
        else _reaches_the_stand_in(form)
    )

    result = host(tool, [{"url": url, "path": "a.bin"}])

    assert "Permission denied" in result["error"], result
    assert card._names(any_port) == set()
    assert any_port.hits == []


def _user_remembers(disp, frame: str, call):
    """Run ``call`` with a user at the page, who answers each card "always
    allow" with the pattern the card offers first."""

    events: list[dict] = []
    broker().register_channel(frame, events.append)
    out: dict = {}
    cards: list[tuple[str, str, str]] = []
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
                offered = event["suggested_patterns"][0]
                cards.append((event["tool"], event["target"], offered))
                decided = broker().resolve_result(
                    event["decision_id"],
                    allow=True,
                    scope="global",
                    pattern=offered,
                    store=disp.store,
                    root_frame_id=frame,
                )
                assert decided["ok"] is True
            worker.join(timeout=0.01)
            if not worker.is_alive():
                break
        assert not worker.is_alive(), "the call did not end"
    finally:
        broker().unregister_channel(frame)
    return cards, out.get("result")


@pytest.mark.parametrize("tool", TOOLS)
def test_an_always_allow_is_for_the_host_on_the_card(host, any_port, monkeypatch, tool):
    """A URL after ``HTTP://``: the card named ``HTTP:``, an "always allow"
    stored that, and the next host written that way was requested unasked."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    store = host.store
    # A user who is asked about every fetch, as a download is by default.
    store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern="*", decision="ask"
    )
    frame = f"frame-rule1-card-{tool}"
    host.frame_id = frame

    cards, result = _user_remembers(
        host,
        frame,
        lambda: host(tool, [{"url": "HTTP://First.Example/f1", "path": "a.bin"}]),
    )

    assert cards == [(tool, "first.example", "first.example")]
    assert "error" not in result, result
    assert card._names(any_port) == {"first.example"}
    kept = {
        (rule["pattern"], rule["decision"])
        for rule in store.get_permission_rules(scope="global", scope_id="")
        if rule["tool"] == tool
    }
    assert kept == {("*", "ask"), ("first.example", "allow")}

    del any_port.asked[:]
    del any_port.hits[:]
    again = host(tool, [{"url": "HTTP://second.example/f2", "path": "b.bin"}])

    # Nobody is at the page now: the call is asked about, and not made.
    assert "Permission denied" in again["error"], again
    assert card._names(any_port) == set()
    assert any_port.hits == []
    asked = store.list_permission_requests(root_frame_id=frame)
    assert [(row["tool"], row["target"], row["state"]) for row in asked] == [
        (tool, "first.example", "allowed"),
        (tool, "second.example", "denied"),
    ]
