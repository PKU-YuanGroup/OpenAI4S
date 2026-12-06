"""Property tests for the bounds the workbook and Word previews keep.

A preview opens a file someone uploaded, so its size limits are what stand
between one file and the daemon's memory. Each property builds the archive
inside its body, with the module's limit lowered so a small file crosses it,
and states what the preview does on either side of the limit.

| Bug class | Property | Fixes |
| --- | --- | --- |
| zipfile built every directory entry before the member cap was checked | ``test_an_archive_over_the_member_cap_is_refused_before_zipfile_reads_it`` | 9955667ef, ee9a4abe8 |
| A row wider than Excel, or one huge XML token, was parsed whole | ``test_a_worksheet_stops_at_a_row_wider_than_excel_or_a_token_too_big_to_hold`` | 1ce86d3e5, 49ab7c04e |
"""

from __future__ import annotations

import tempfile
import unittest.mock
import zipfile
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.server import docx_preview, table_preview
from openai4s.server.docx_preview import DocxPreviewError, convert_docx
from openai4s.server.table_preview import TablePreviewError, preview_table

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _write(path: Path, parts: dict[str, bytes], padding: int) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        for index in range(padding):
            archive.writestr(f"pad/{index}.bin", b"x")


def _workbook_parts(sheet: bytes) -> dict[str, bytes]:
    return {
        "_rels/.rels": (
            f'<Relationships xmlns="{_PKG}"><Relationship Id="rId1" '
            f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ).encode(),
        "xl/workbook.xml": (
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>'
            '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ).encode(),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{_PKG}"><Relationship Id="rId1" '
            f'Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
        ).encode(),
        "xl/worksheets/sheet1.xml": sheet,
    }


def _document_parts() -> dict[str, bytes]:
    return {
        "_rels/.rels": (
            f'<Relationships xmlns="{_PKG}"><Relationship Id="rId1" '
            f'Type="{_REL}/officeDocument" Target="word/document.xml"/></Relationships>'
        ).encode(),
        "word/document.xml": (
            f'<w:document xmlns:w="{_WORD}"><w:body><w:p><w:r><w:t>hello</w:t>'
            "</w:r></w:p></w:body></w:document>"
        ).encode(),
    }


_SHEET = (
    f'<worksheet xmlns="{_MAIN}"><sheetData><row r="1"><c r="A1"><v>1</v></c>'
    "</row></sheetData></worksheet>"
).encode()


@given(
    kind=st.sampled_from(("xlsx", "docx")),
    extra=st.integers(min_value=0, max_value=10),
)
@example(kind="xlsx", extra=10)
@example(kind="docx", extra=10)
def test_an_archive_over_the_member_cap_is_refused_before_zipfile_reads_it(kind, extra):
    """A workbook or Word file whose zip lists more members than the preview's
    cap is refused as too large before ``zipfile`` builds its directory, and
    one within the cap is not refused for its members.

    Generalises: 9955667ef, ee9a4abe8
    """

    cap = 6
    parts = _workbook_parts(_SHEET) if kind == "xlsx" else _document_parts()
    members = len(parts) + extra
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / f"file.{kind}"
        _write(path, parts, extra)
        real = zipfile.ZipFile
        opened: list[int] = []

        def counting(*args, **kwargs):
            opened.append(1)
            return real(*args, **kwargs)

        with (
            unittest.mock.patch.object(table_preview, "MAX_XLSX_MEMBERS", cap),
            unittest.mock.patch.object(docx_preview, "MAX_MEMBERS", cap),
            unittest.mock.patch.object(zipfile, "ZipFile", counting),
        ):
            try:
                if kind == "xlsx":
                    preview_table(path, filename=path.name)
                else:
                    convert_docx(path, filename=path.name)
                refusal = ""
            except (TablePreviewError, DocxPreviewError) as error:
                refusal = str(error)
    if members > cap:
        assert "too many members" in refusal, (members, refusal)
        assert opened == [], "zipfile read the directory before the cap was checked"
    else:
        assert "too many members" not in refusal, (members, refusal)


def _sheet(width: int, token: int) -> bytes:
    """Row 1 ``width`` cells of 7; row 2 one cell with a ``token``-byte attribute; row 3."""

    return (
        f'<worksheet xmlns="{_MAIN}"><sheetData><row r="1">'.encode()
        + b"<c><v>7</v></c>" * width
        + b'</row><row r="2"><c r="A2" x="'
        + b"A" * token
        + b'"><v>1</v></c></row><row r="3"><c r="A3"><v>8</v></c></row>'
        + b"</sheetData></worksheet>"
    )


_ROW_CELLS = 30
_COLUMNS = 8
_CHUNK = 1 << 16
#: A token spanning at most two parser chunks is held; one over eight is not.
_TOKEN_LIMIT = 2 * _CHUNK


@given(
    width=st.integers(min_value=1, max_value=3 * _ROW_CELLS),
    token=st.sampled_from((1, 300, 16_000, 8 * _CHUNK, 12 * _CHUNK)),
)
@example(width=_ROW_CELLS + 1, token=1)
@example(width=3, token=8 * _CHUNK)
@example(width=_ROW_CELLS, token=16_000)
def test_a_worksheet_stops_at_a_row_wider_than_excel_or_a_token_too_big_to_hold(
    width, token
):
    """A worksheet row wider than the widest row Excel allows is kept as far as
    that column and ends the scan, and so does a markup token too large to
    hold; the preview then shows the rows it has and says it was cut. A sheet
    within both bounds is read to its end.

    Generalises: 1ce86d3e5, 49ab7c04e
    """

    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "sheet.xlsx"
        _write(path, _workbook_parts(_sheet(width, token)), 0)
        with (
            unittest.mock.patch.object(table_preview, "MAX_ROW_CELLS", _ROW_CELLS),
            unittest.mock.patch.object(table_preview, "MAX_PREVIEW_COLUMNS", _COLUMNS),
            unittest.mock.patch.object(
                table_preview, "MAX_XLSX_TOKEN_BYTES", _TOKEN_LIMIT
            ),
        ):
            result = preview_table(path, filename=path.name)
    first = ["7"] * min(width, _ROW_CELLS, _COLUMNS)
    if width > _ROW_CELLS or token > _TOKEN_LIMIT:
        assert result["rows"] == [first], result["row_numbers"]
        assert result["total_rows"] is None
        assert result["total_rows_lower_bound"] == 1
        assert result["truncated"] is True
    else:
        assert result["row_numbers"] == [1, 2, 3]
        assert result["total_rows"] == 3
        assert result["rows"][0] == first
        assert result["rows"][2][0] == "8"
