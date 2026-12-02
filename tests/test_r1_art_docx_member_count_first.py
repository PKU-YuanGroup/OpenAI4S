"""R1-ART-4: a Word file with too many members is refused before it is parsed.

H-104 caps a `.docx` at 10 000 zip members, but checked `len(infolist())`
after `zipfile.ZipFile()` had already built one `ZipInfo` per central
directory entry. An entry is 47 bytes, so a file under the 64 MB size cap
can list 1.4 million of them: measured at 29715e10, 2.2 s and ~550 MB of
daemon memory per read before the "too many members" refusal -- and the
viewer issues two reads per open.
"""

from __future__ import annotations

import struct
import tracemalloc
import zipfile

import pytest

from openai4s.server.docx_preview import MAX_MEMBERS, DocxPreviewError, convert_docx

_NAME = b"a"


def _directory_bomb(path, entries: int) -> None:
    """One empty member, listed ``entries`` times in the central directory."""

    local = (
        struct.pack("<4s5H3L2H", b"PK\x03\x04", 20, 0, 0, 0, 0, 0, 0, 0, len(_NAME), 0)
        + _NAME
    )
    entry = (
        struct.pack(
            "<4s6H3L5H2L",
            b"PK\x01\x02",
            *(20, 20, 0, 0, 0, 0),
            *(0, 0, 0),
            *(len(_NAME), 0, 0, 0, 0),
            *(0, 0),
        )
        + _NAME
    )
    with open(path, "wb") as handle:
        handle.write(local)
        start = handle.tell()
        handle.write(entry * entries)
        size = handle.tell() - start
        handle.write(
            struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, size, start, 0)
        )


def test_a_directory_bomb_is_refused_without_parsing_the_directory(tmp_path):
    target = tmp_path / "bomb.docx"
    _directory_bomb(target, 250_000)

    tracemalloc.start()
    try:
        with pytest.raises(DocxPreviewError) as refused:
            convert_docx(target, include_html=False)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert refused.value.status == 413
    assert refused.value.code == "too_large_to_inspect"
    # 250 000 parsed entries were ~100 MB; the check reads in 1 MB pieces.
    assert peak < 8 << 20, f"peak {peak / 2**20:.1f} MB"


def test_a_document_at_the_member_limit_still_opens(tmp_path):
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    target = tmp_path / "many.docx"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>kept</w:t>'
            "</w:r></w:p></w:body></w:document>",
        )
        for index in range(MAX_MEMBERS - 1):
            archive.writestr(f"customXml/item{index}.xml", b"")

    result = convert_docx(target, include_html=False)

    assert result["word_count"] == 1
    assert result["excerpt"] == "kept"
