"""R1-ART-9: one huge XML token in a workbook cannot take the daemon's memory.

The `.xlsx` preview streams a worksheet into the parser under a 512 MB inflate
cap, but expat keeps one markup token -- a start tag with its attributes, a
comment -- whole until it ends. A 511 KB workbook whose first cell carries a
500 MB attribute (deflate shrinks a run of one letter a thousandfold) took
+2 GB of daemon memory for one preview at 0019f67f. The parser may now hold
at most `MAX_XLSX_TOKEN_BYTES` without opening an element; past that the part
stops, and the preview keeps the rows it has and says it was truncated.
"""

from __future__ import annotations

import tracemalloc
import zipfile

from openai4s.server import table_preview
from openai4s.server.table_preview import preview_table

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_MB = 1 << 20


def _workbook(path, sheet_pieces) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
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
        info = zipfile.ZipInfo("xl/worksheets/sheet1.xml")
        info.compress_type = zipfile.ZIP_DEFLATED
        with archive.open(info, "w") as sheet:
            for piece in sheet_pieces:
                sheet.write(piece)


def _one_huge_attribute(size: int):
    yield (
        f'<worksheet xmlns="{_MAIN}"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>kept</t></is></c></row>'
        '<row r="2"><c r="A2" x="'
    ).encode()
    block = b"A" * _MB
    for _ in range(size // _MB):
        yield block
    yield b'"><v>1</v></c></row></sheetData></worksheet>'


def test_a_huge_attribute_stops_the_sheet_instead_of_filling_memory(tmp_path):
    path = tmp_path / "token.xlsx"
    _workbook(path, _one_huge_attribute(48 * _MB))
    assert path.stat().st_size < 1 * _MB

    tracemalloc.start()
    try:
        result = preview_table(path, filename="token.xlsx")
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    # The 48 MB token was held whole (and copied into a str) before the bound.
    assert peak < 24 * _MB, f"peak {peak / _MB:.1f} MB"
    assert result["rows"] == [["kept"]]
    assert result["total_rows"] is None
    assert result["total_rows_lower_bound"] == 1
    assert result["truncated"] is True


def test_ordinary_sheets_are_read_to_the_end(tmp_path):
    rows = "".join(
        f'<row r="{n}"><c r="A{n}" t="inlineStr"><is><t>{"x" * 30_000}</t></is></c>'
        f'<c r="B{n}"><v>{n}</v></c></row>'
        for n in range(1, 301)
    )
    path = tmp_path / "plain.xlsx"
    _workbook(
        path,
        [
            f'<worksheet xmlns="{_MAIN}"><sheetData>{rows}</sheetData></worksheet>'.encode()
        ],
    )

    result = preview_table(path, filename="plain.xlsx")

    assert result["total_rows"] == 300
    assert result["rows"][0][1] == "1"
    assert len(result["rows"][0][0]) == table_preview.MAX_CELL_CHARS
