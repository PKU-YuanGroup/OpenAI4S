"""A host reads the same the second time, and a grant is taken back by the
host it is listed under.

``egress.domain_of`` strips the spaces around a text first and the dots at
its end later. A space that stood before such a dot (``org .``, or ``\\u2028``
before a full stop the IDNA step reads as a dot) was left at the end of the
answer (``org ``), and the next reading stripped it (``org``). A runtime
grant is stored under one reading and revoked under another: Settings ->
Network listed ``\\xadborg\\u2028`` and revoking that host found nothing, so
the grant stayed until a restart.

Now a request's host is read again until it reads the same, which is what
the next reading gave before; and a grant is stored, listed and revoked
under the reading that reads the same again. Only text that left a space at
an end reads differently; a rule's pattern is read as before; and what now
reads as no host is spaces, dots and stops with no letter or digit, which no
client dials.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress

#: One piece of every kind the readings treat apart: letters (upper case and
#: not ASCII), digits, dots and the stops read as dots, spaces (ASCII,
#: U+2028, U+0085), a soft hyphen, and what ends or splits an authority.
_PIECES = (
    "a",
    "B",
    "8",
    "ü",
    ".",
    "。",
    "․",
    " ",
    " ",
    "\x85",
    "\xad",
    ":",
    "[",
    "]",
    "@",
    "%",
)


def _texts(longest):
    for length in range(1, longest + 1):
        for parts in itertools.product(_PIECES, repeat=length):
            yield "".join(parts)


@pytest.fixture(autouse=True)
def _no_grants():
    egress.reset_grants()
    yield
    egress.reset_grants()


@pytest.mark.parametrize(
    "text",
    [
        "\xadBorg .\x85",
        "org ․﹒",
        "org .",
        "a .:80",
        "8 。　",
        "a" + " ." * 12,
        "http://a%41 ./x",
        "http://org . ./x",
    ],
)
def test_a_reading_reads_the_same_again(text):
    once = egress.domain_of(text)
    assert once == once.strip(), repr(once)
    assert egress.domain_of(once) == once


@pytest.mark.parametrize(
    "text",
    [
        "\xadBorg\u2028.\x85",
        "org \u2024\ufe52",
        "org .",
        "[@org]",
        "[ a ]",
        "@" + " ." * 8,
        "[\xa0\uff61\t:\u1680-",
    ],
)
def test_a_grant_is_revoked_by_the_host_it_is_listed_under(text):
    granted = egress.grant_domain(text)
    listed = [record["host"] for record in egress.grant_records()]
    assert listed == [granted]
    assert egress.revoke_domain(listed[0]) is True
    assert egress.grant_records() == []


def test_what_now_reads_as_no_host_has_no_letter_or_digit():
    """P (exhaustive over ``_PIECES``, one to four pieces): where reading a
    host again leaves nothing, the first reading (``_norm`` once, what
    ``domain_of`` answered before) had no letter and no digit."""

    emptied = 0
    for text in _texts(4):
        first = egress._norm(text)
        if first and not egress._as_read(text):
            assert not any(ch.isalnum() for ch in first), (text, first)
            emptied += 1
    assert emptied > 100


def test_names_and_addresses_read_as_before():
    for text, host in (
        ("https://Example.ORG./x", "example.org"),
        ("example.org.", "example.org"),
        ("bücher.example。", "xn--bcher-kva.example"),
        ("http://[::1]:8080/", "::1"),
        ("192.0.2.1:443", "192.0.2.1"),
        ("  pypi.org  ", "pypi.org"),
    ):
        assert egress.domain_of(text) == host


def test_every_short_text_reads_the_same_again():
    """P (exhaustive): every text of one to four pieces from ``_PIECES``
    (69,904 texts). The reading has no space at either end and reads the
    same again."""

    checked = 0
    for text in _texts(4):
        once = egress.domain_of(text)
        assert once == once.strip(), (text, once)
        assert egress.domain_of(once) == once, (text, once)
        checked += 1
    assert checked == 69_904


def test_every_short_grant_is_revoked_by_its_listed_host():
    """P (exhaustive): every text of one to three pieces from ``_PIECES``
    (4,368 texts), granted and then revoked by the host Settings -> Network
    lists for it."""

    checked = 0
    for text in _texts(3):
        granted = egress.grant_domain(text)
        listed = [record["host"] for record in egress.grant_records()]
        if not granted:
            assert listed == [], text
            continue
        assert listed == [granted], (text, listed)
        assert egress.revoke_domain(granted) is True, (text, granted)
        assert egress.grant_records() == [], text
        checked += 1
    assert checked > 3_000
