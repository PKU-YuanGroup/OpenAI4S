"""R7-REV-4: the ASCII spelling of an international name is taken where it is a host.

``egress._norm`` asks the IDNA codec for the name a client dials. The codec
folds compatibility forms first, and some of those are ASCII punctuation: a
full-width bracket is a bracket to it. So ``https://<full-width [>x/`` was
checked as the host ``[x``.

``rule_matches_nothing`` counts on a request never naming such a host: one
that holds a ``/``, a ``]``, an ``@``, a ``#``, a ``?`` or a bracket. It
calls the rule ``[*`` one no request can match and leaves it out of
Settings -> Network, and that rule answered the request above.

Now the codec's answer is taken only where it holds none of those
characters. Otherwise the name is kept as it was written, like a name the
codec refuses: nothing resolves it, and no rule is stored with the
characters it is written in.
"""

from __future__ import annotations

import fnmatch
import unicodedata

import pytest

from openai4s import egress

#: What no host a request names is written with (``rule_matches_nothing``).
NO_HOST_HAS = "/]@#?["


def _forms_that_fold_to(characters: str) -> list[str]:
    """Every character this Python's tables fold to text holding one of them.

    Planes 0 to 3: every plane with a character in it but the two of tags
    and private use, which fold to nothing.
    """

    return [
        chr(code)
        for code in range(0x80, 0x40000)
        if any(ch in unicodedata.normalize("NFKC", chr(code)) for ch in characters)
    ]


FOLDED = _forms_that_fold_to(NO_HOST_HAS)


def test_there_are_such_forms_and_the_brackets_are_among_them():
    assert chr(0xFF3B) in FOLDED and chr(0xFF3D) in FOLDED
    assert len(FOLDED) > 10


@pytest.mark.parametrize("form", FOLDED, ids=[f"U+{ord(ch):04X}" for ch in FOLDED])
def test_no_request_is_read_as_a_host_with_one_of_those_characters(form):
    for text in (form + "x", "x" + form, "a" + form + "b.example", form):
        for target in (text, "https://" + text + "/", "http://" + text + ":80/p"):
            read = egress.domain_of(target)
            assert not any(ch in read for ch in NO_HOST_HAS), (ascii(target), read)
        checked = egress._checked_as(text)
        assert not any(ch in checked for ch in NO_HOST_HAS), (ascii(text), checked)


def test_the_rule_the_network_page_leaves_out_answers_no_request():
    """``[*`` was listed as matching nothing, and matched this."""

    assert egress.rule_matches_nothing("[*") is True
    for bracket in (chr(0xFF3B), chr(0xFE47)):
        read = egress.domain_of("https://" + bracket + "x/")
        assert read, ascii(bracket)
        assert not fnmatch.fnmatchcase(read, "[*"), (ascii(bracket), read)


def test_a_name_kept_as_written_is_the_same_name_to_both_readers():
    """The rules and the client's host are still read as one (``reads_as``)."""

    written = chr(0xFF3B) + "x"

    assert egress.domain_of("https://" + written + "/") == written
    assert egress.reads_as("https://" + written + "/", written) is True


@pytest.mark.parametrize(
    "written, host",
    [
        ("b" + chr(0xFC) + "cher.example", "xn--bcher-kva.example"),
        ("B" + chr(0xDC) + "CHER.Example", "xn--bcher-kva.example"),
        ("stra" + chr(0xDF) + "e.example", "strasse.example"),
        # Full-width letters and digits are the letters and digits.
        ("".join(chr(0xFEE0 + ord(c)) for c in "example") + ".org", "example.org"),
        ("".join(chr(0xFEE0 + ord(c)) for c in "93") + ".184.216.34", "93.184.216.34"),
        # An input method's stop is the dot between two labels.
        ("example" + chr(0x3002) + "org", "example.org"),
        ("b" + chr(0xFC) + "cher.example" + chr(0x3002), "xn--bcher-kva.example"),
        ("_dmarc.b" + chr(0xFC) + "cher.example", "_dmarc.xn--bcher-kva.example"),
        # Other folded punctuation is read as before: no rule counts on it.
        ("a" + chr(0xFE61) + "b.example", "a*b.example"),
    ],
)
def test_a_name_the_codec_spells_as_a_host_is_read_as_before(written, host):
    assert egress.domain_of(written) == host
    assert egress.domain_of("https://" + written + "/x") == host
