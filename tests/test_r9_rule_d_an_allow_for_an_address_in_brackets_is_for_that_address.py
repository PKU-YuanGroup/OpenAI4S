"""R9-RULE-4: an allow for an address in brackets answers for that address.

The text a rule for ``web_fetch`` or ``web_download`` is asked about holds an
IPv6 address in brackets where the URL names a port: ``[2001:db8::1]:8443``.
That is the target on the approval card, and what "always allow" stores. A
rule's text is a pattern, and brackets in a pattern hold a set of
characters: the allow answered for any one character of the address before
``:8443``. ``d`` and ``b`` are in ``2001:db8::1``, so ``http://d:8443/`` and
``http://b:8443/`` were requested unasked. Every release stores the same
text from the same card (``web_download`` since 0.2.0).

It answered for the address as well, since a rule matches its own text.
Now an allow for one of the two tools whose text begins with an address in
brackets must match read that way too, the brackets as text: it is never
wider than the pattern typed, and answers for no host of one character. A
deny or an ask is read as it was.

Offline, on the stand-in of
``tests/test_r9_rule_a_fetch_rule_is_asked_about_the_host_requested.py``:
every name is answered with one address, and a socket connects only to the
stand-in.
"""

from __future__ import annotations

import ipaddress

import pytest

from openai4s import webtools
from openai4s.permissions import suggest_patterns
from openai4s.storage.permissions import _target_matches, perm_match
from tests import test_r9_rule_a_fetch_rule_is_asked_about_the_host_requested as rule1
from tests import test_r9_rule_c_a_deny_for_a_fetch_is_not_narrower_than_it_was as rule3

scene = rule1.scene
any_port = rule1.any_port
host = rule1.host
store = rule3.store

TOOLS = rule3.TOOLS

#: ``an address in a URL with a port -> hosts one character of it names``.
ADDRESSES = {
    "http://[2001:db8::1]:8443/x": ("d", "b"),
    "http://[fe80::abcd]:8443/x": ("a", "b", "c", "d", "e", "f"),
    "https://[2001:db8::face]:8443/x": ("a", "b", "c", "d", "e", "f"),
}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("url", list(ADDRESSES))
def test_an_always_allow_of_an_address_opens_no_host_of_one_letter(store, tool, url):
    target = webtools.rule_target(url)
    offered = suggest_patterns(tool, target)[0]
    assert offered == target and target.startswith("[") and target.endswith("]:8443")
    rule3._rule(store, tool, "*", "ask")
    rule3._rule(store, tool, offered, "allow")

    assert rule3._answer(store, tool, url) == "allow"
    for letter in ADDRESSES[url]:
        assert rule3._answer(store, tool, f"http://{letter}:8443/x") == "ask", letter
        assert rule3._answer(store, tool, f"https://{letter}:8443/x") == "ask", letter
    assert rule3._answer(store, tool, "http://other.example:8443/x") == "ask"
    assert rule3._answer(store, tool, url.replace(":8443", ":9000")) == "ask"


@pytest.mark.parametrize(
    "pattern, text, matched",
    [
        # The address, and the address alone.
        ("[2001:db8::1]:8443", "[2001:db8::1]:8443", True),
        ("[2001:db8::1]:8443", "d:8443", False),
        ("[2001:db8::1]:8443", "b:8443", False),
        ("[2001:db8::1]:8443", "::8443", False),
        ("[2001:db8::1]:8443", "[2001:db8::2]:8443", False),
        ("[::1]:8080", "[::1]:8080", True),
        ("[::1]:8080", "1:8080", False),
        ("[::1]:8080", "::8080", False),
        # Never wider than the pattern typed: with a pattern after the address
        # it answered for no address, and answers for none.
        ("[::1]:*", "[::1]:*", True),
        ("[::1]:*", "[::1]:8080", False),
        ("[::1]:*", "1:8080", False),
        ("[2001:db8::1]:8???", "[2001:db8::1]:8443", False),
        ("[2001:db8::1]:8???", "d:8443", False),
        ("[2001:db8::1]*", "d.example", False),
        ("[2001:db8::1]*", "[2001:db8::1]:8443", False),
        # The address ends at the first closing bracket.
        ("[::1]:808[01]", "1:8080", False),
        ("[::1]:808[01]", "[::1]:8080", False),
        # Typed with the bracket as text, it is the address on every port.
        ("[[]::1]:*", "[::1]:8080", True),
        ("[[]::1]:*", "1:8080", False),
        # Brackets that hold no address are a set of characters, as typed.
        ("[ab].example", "a.example", True),
        ("[ab].example", "c.example", False),
        ("[a-f]:8443", "d:8443", True),
        ("[!a-f]x.example", "gx.example", True),
        ("[0-9]*.example", "1x.example", True),
        ("[zone%25eth0]:1", "z:1", True),
        ("[1.2.3.4]:80", "3:80", True),
        ("[]:1", "[]:1", True),
        # A bracket never closed is text to the pattern, as it was.
        ("[::1", "[::1", True),
        ("[::1:8080", "[::1:8080", True),
        ("[::1:8080", "1:8080", False),
        # And an address that is not at the head is not looked for.
        ("x[::1]:8080", "x1:8080", True),
    ],
)
def test_how_an_allow_reads_brackets(pattern, text, matched):
    for tool in TOOLS:
        assert _target_matches(tool, "allow", text, pattern) is matched, tool


@pytest.mark.parametrize("tool", TOOLS)
def test_an_address_on_every_port_as_the_notes_say_to_write_it(store, tool):
    """``docs/upgrading.md``: the opening bracket as text, and the address
    without brackets on its scheme's own port."""

    rule3._rule(store, tool, "*", "ask")
    rule3._rule(store, tool, "[[]::1]:*", "allow")

    assert rule3._answer(store, tool, "http://[::1]:8080/x") == "allow"
    assert rule3._answer(store, tool, "https://[::1]:9/x") == "allow"
    assert rule3._answer(store, tool, "http://1:8080/x") == "ask"
    assert rule3._answer(store, tool, "http://[::2]:8080/x") == "ask"
    assert rule3._answer(store, tool, "http://[::1]/x") == "ask"
    rule3._rule(store, tool, "::1", "allow")
    assert rule3._answer(store, tool, "http://[::1]/x") == "allow"
    assert rule3._answer(store, tool, "https://[::1]:443/x") == "allow"


def _address_at_the_head(pattern: str) -> str | None:
    """``[address]`` where ``pattern`` begins with an IPv6 address in brackets."""

    inside, closed, _after = pattern[1:].partition("]")
    if not (pattern.startswith("[") and closed):
        return None
    try:
        ipaddress.IPv6Address(inside)
    except ValueError:
        return None
    return f"[{inside}]"


def test_no_allow_is_wider_and_only_such_an_allow_is_read_anew(any_port):
    """Every target of the R9-RULE-3 sweep, and the addresses here, against
    themselves as a kept allow and against a person's patterns. And no deny
    or ask is narrower: what the pattern matched as typed, it matches."""

    urls = rule3._urls(any_port.port) + list(ADDRESSES)
    urls += [f"http://{letter}:8443/x" for letter in "abcdef0128"]
    urls += ["http://[::1]:8080/x", "http://[2001:db8::1]:9000/x", "http://[::]:1/x"]
    urls += ["http://1:8080/x", "http://localhost:8080/x"]
    texts = list(dict.fromkeys(webtools.rule_target(url) for url in urls))
    patterns = [text for text in texts if text.startswith("[")] + rule3._PATTERNS
    patterns += ["[::1]:*", "[2001:db8::1]*", "[2001:db8::1]:8???", "[::]*", "[a-f]:*"]
    patterns = list(dict.fromkeys(patterns))
    narrower = set()
    for pattern in patterns:
        head = _address_at_the_head(pattern)
        for text in texts:
            was = perm_match(text, pattern)
            for tool in TOOLS:
                now = _target_matches(tool, "allow", text, pattern)
                assert was or not now, ascii((tool, pattern, text))
                if head is None or text.startswith(head):
                    assert now is was, ascii((tool, pattern, text))
                elif was and not now:
                    narrower.add((pattern, text))
                for decision in ("deny", "ask"):
                    kept = _target_matches(tool, decision, text, pattern)
                    assert kept or not was, ascii((tool, decision, pattern, text))
    assert len(texts) > 700 and len(patterns) > 25, (len(texts), len(patterns))
    assert len(narrower) > 20, len(narrower)
    # What it no longer answers for: a text that does not begin with the
    # address, which the brackets read as one of its characters.
    assert ("[2001:db8::1]:8443", "d:8443") in narrower
    assert ("[::1]:8080", "1:8080") in narrower
    assert all(text[0] in head[1:-1] for head, text in _heads(narrower))


def _heads(pairs) -> list[tuple[str, str]]:
    return [(_address_at_the_head(pattern), text) for pattern, text in pairs]


@pytest.mark.parametrize("decision", ["deny", "ask"])
@pytest.mark.parametrize("tool", TOOLS)
def test_a_deny_or_an_ask_reads_brackets_as_it_did(store, tool, decision):
    """Never narrower: the address by its own text, and the set of
    characters the pattern always was."""

    rule3._rule(store, tool, "*", "allow")
    rule3._rule(store, tool, "[2001:db8::1]:8443", decision)

    assert rule3._answer(store, tool, "http://[2001:db8::1]:8443/x") == decision
    assert rule3._answer(store, tool, "http://d:8443/x") == decision
    assert rule3._answer(store, tool, "http://other.example:8443/x") == "allow"


def test_a_rule_for_another_tool_reads_brackets_as_it_did():
    assert _target_matches("read_file", "allow", "d:8443", "[2001:db8::1]:8443")
    assert _target_matches("bash", "allow", "1", "[::1]")
    assert _target_matches("mcp_call", "allow", "a/tool", "[ab]/tool")
    assert _target_matches("request_network_access", "deny", "d:8443", "[a-f]:8443")


# -- through the Host -----------------------------------------------------------


@pytest.mark.parametrize("tool", TOOLS)
def test_a_host_of_one_letter_is_asked_about_under_such_an_allow(
    host, any_port, monkeypatch, tool
):
    """With the network rules off, where the tool's rule is all there is."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for kept, decision in (("*", "ask"), ("[2001:db8::1]:8443", "allow")):
        host.store.set_permission_rule(
            scope="global", scope_id="", tool=tool, pattern=kept, decision=decision
        )
    frame = f"frame-rule4-{tool}"
    host.frame_id = frame

    cards, result = rule1._decided(
        host,
        frame,
        lambda: host(tool, [{"url": "http://d:8443/b", "path": "a.bin"}]),
        allow=False,
    )

    assert cards == [(tool, "d:8443")]
    assert "error" in result, result
    assert rule1._names(any_port) == set()
    assert any_port.hits == []
