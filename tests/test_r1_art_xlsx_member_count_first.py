"""R1-ART-8: a spreadsheet with too many members is refused before it is parsed.

ART-11 caps an `.xlsx` preview at 10 000 zip members, but checked
`len(infolist())` after `zipfile.ZipFile()` had already built one `ZipInfo`
per central directory entry -- the order R1-ART-4 fixed for Word files. An
entry is 47 bytes, so a 61 MB file (under the 128 MB workbook cap) lists 1.3
million of them: measured at 0019f67f, 2.0 s and +508 MB of daemon memory
before the "too many members" refusal.
"""

from __future__ import annotations

import struct
import tracemalloc
import zipfile

import pytest

from openai4s.server.table_preview import (
    MAX_XLSX_MEMBERS,
    TablePreviewError,
    preview_table,
)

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
    target = tmp_path / "bomb.xlsx"
    _directory_bomb(target, 250_000)

    tracemalloc.start()
    try:
        with pytest.raises(TablePreviewError) as refused:
            preview_table(target, filename="bomb.xlsx")
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert refused.value.status == 413
    assert refused.value.code == "too_large_to_inspect"
    # 250 000 parsed entries were ~100 MB; the check reads in 1 MB pieces.
    assert peak < 8 << 20, f"peak {peak / 2**20:.1f} MB"


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


def test_a_workbook_at_the_member_limit_still_opens(tmp_path):
    target = tmp_path / "many.xlsx"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{_PKG}"><Relationship Id="rId1" '
            f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>'
            '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{_PKG}"><Relationship Id="rId1" '
            f'Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{_MAIN}"><sheetData><row r="1">'
            '<c r="A1"><v>7</v></c></row></sheetData></worksheet>',
        )
        for index in range(MAX_XLSX_MEMBERS - 4):
            archive.writestr(f"customXml/item{index}.xml", b"")

    result = preview_table(target, filename="many.xlsx")

    assert result["rows"] == [["7"]]
    assert result["total_rows"] == 1
