"""R1-ART-20: a worksheet row wider than Excel allows still previews.

The `.xlsx` preview keeps at most 512 columns of a row, but a row only became
a preview row at its ``</row>``. A row of millions of cells (a 1.5 MB workbook
inflates to 500 MB of them) was parsed until the 10 s head budget ran out,
and the preview showed 0 rows. A row now holds at most `MAX_ROW_CELLS`
(16,384, Excel's last column XFD): past that it is kept as far as it went,
the scan stops, and the preview says it was cut.

The budget clock is injected: each read of it is half a second later, so the
head budget ends after about 20 chunks of XML, well before the 200,000-cell
row (about 50 chunks) ends.
"""

from __future__ import annotations

from openai4s.server import table_preview
from openai4s.server.table_preview import preview_table
from tests.test_r1_art_xlsx_token_bound import _MAIN, _workbook


def _clock():
    now = [0.0]

    def tick() -> float:
        now[0] += 0.5
        return now[0]

    return tick


def _wide_row(cells: int):
    yield f'<worksheet xmlns="{_MAIN}"><sheetData><row r="1">'.encode()
    block = b"<c><v>7</v></c>" * 1000
    for _ in range(cells // 1000):
        yield block
    yield b'</row><row r="2"><c r="A2"><v>8</v></c></row></sheetData></worksheet>'


def test_a_row_wider_than_excel_shows_its_first_columns(tmp_path):
    path = tmp_path / "wide.xlsx"
    _workbook(path, _wide_row(200_000))
    assert path.stat().st_size < 1 << 20

    result = preview_table(path, filename="wide.xlsx", clock=_clock())

    assert result["row_numbers"] == [1]
    (row,) = result["rows"]
    assert len(row) == table_preview.MAX_PREVIEW_COLUMNS
    assert set(row) == {"7"}
    assert result["total_columns"] == table_preview.MAX_ROW_CELLS
    assert result["total_rows"] is None
    assert result["total_rows_lower_bound"] == 1
    assert result["truncated"] is True


def test_a_row_as_wide_as_excel_allows_is_not_cut(tmp_path):
    path = tmp_path / "xfd.xlsx"
    _workbook(path, _wide_row(table_preview.MAX_ROW_CELLS - 384))

    result = preview_table(path, filename="xfd.xlsx")

    assert result["row_numbers"] == [1, 2]
    assert result["total_rows"] == 2
    assert result["rows"][1][0] == "8"
