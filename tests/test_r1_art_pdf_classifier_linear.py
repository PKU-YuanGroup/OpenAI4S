"""R1-ART-2: telling a PDF figure from a PDF document must take linear time.

H-28 files a one-page PDF as a figure or a document by reading up to 4 MB of
it with three regular expressions. Each one (`stream ... endstream`,
`BT ... Tj`, `/Producer ( ... matplotlib`) used an unbounded lazy `.*?`, so
a page with many openings and no closing rescanned to the end from every
opening: quadratic. A 220 KB file took 75 s, a 4 MB one would take hours,
and the regex engine holds the GIL, so the whole daemon -- every route, the
WebSocket, kernel I/O -- stood still. The classifier runs on every session
file listing and on every turn's completion rows, for any PDF the agent
downloaded or wrote. A page of a thousand small Flate streams that each
inflate to 4 MB cost 15 s of text searching too; the bodies searched are now
bounded in total.
"""

from __future__ import annotations

import time
import zlib

import pytest

from openai4s.storage.artifacts import pdf_is_figure

_PAGE = b"%PDF-1.4\n1 0 obj << /Type /Page >>\n"
_BOMB = b"stream\n" + zlib.compress(b"\x00" * (4 << 20), 9) + b"\nendstream\n"
#: At 29715e10 each of these took 9-15 s on an M-series laptop.
_HOSTILE = {
    "flate_streams_that_inflate_far": _PAGE + _BOMB * 900,
    "streams_without_end": _PAGE + b"stream\n" * 20_000,
    "text_begins_without_show": _PAGE
    + b"stream\n"
    + b"BT\n" * 30_000
    + b"\nendstream\n",
    "producer_never_closed": _PAGE + b"/Producer (" * 8_000,
}
#: Generous for a slow runner: the linear scan takes milliseconds.
_BUDGET_SECONDS = 2.0


@pytest.mark.parametrize("case", sorted(_HOSTILE))
def test_a_hostile_one_page_pdf_is_classified_quickly(tmp_path, case):
    target = tmp_path / "hostile.pdf"
    target.write_bytes(_HOSTILE[case])

    started = time.monotonic()
    verdict = pdf_is_figure(target)
    elapsed = time.monotonic() - started

    assert elapsed < _BUDGET_SECONDS, f"{case}: {elapsed:.1f}s"
    assert verdict is True  # one page, no text shown: a figure, as before


def _stream(body: bytes) -> bytes:
    return b"4 0 obj << >>\nstream\r\n" + body + b"\r\nendstream\nendobj\n"


def test_the_verdicts_are_unchanged(tmp_path):
    cases = {
        # a text layer in a plain stream: a document
        "text.pdf": (_PAGE + _stream(b"BT /F1 12 Tf (Hello) Tj ET"), False),
        # a text layer in a Flate stream: a document
        "flate.pdf": (
            _PAGE + _stream(zlib.compress(b"BT /F1 9 Tf [(a) 2 (b)] TJ ET")),
            False,
        ),
        # only paths, no text: a figure
        "paths.pdf": (_PAGE + _stream(b"0 0 m 10 10 l S"), True),
        # text, but a plotting library wrote it: a figure (axis labels)
        "plot.pdf": (
            _PAGE
            + b"<< /Producer (Matplotlib pdf backend v3.9) >>\n"
            + _stream(b"BT (x) Tj ET"),
            True,
        ),
        # an empty stream between two others still ends where it should
        "two.pdf": (
            _PAGE + _stream(b"") + _stream(b"BT (late) ' ET"),
            False,
        ),
        # two pages: a document, whatever it shows
        "pages.pdf": (_PAGE + b"2 0 obj << /Type /Page >>\n", False),
        "not-a-pdf.pdf": (b"hello", None),
    }
    for name, (data, expected) in cases.items():
        target = tmp_path / name
        target.write_bytes(data)
        assert pdf_is_figure(target) is expected, name
