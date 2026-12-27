# frontend/src/features/csv

[中文说明](README_zh.md)

CSV/TSV parser. `scientific_renderers.js` is not modified. Everything that needs to know where a cell ends asks `readCell`, so a table's rows, its first record and its guessed delimiter cannot diverge.

Quotes read as in Python's `csv`, which the server previews a `.csv.gz` with: a quote opens a quoted cell only at the cell's start, and any other quote is text (`12" pipe`). Two readings differ. White space may stand before the opening quote. And a cell that opens with a quote but is never closed as one ends at its line, where Python reads on and hides the rows below. A text without any LF ends its lines with CR, as Excel's "CSV (Macintosh)" does.

## Files

| File | Responsibility |
| --- | --- |
| [`csv.ts`](csv.ts) | `parseDelimited`, `delimiterFor`, `firstFilledRecord`, `parseTable` and `keyedRows` (rows keyed by column name, which carry the names from left to right in `columns`, since an object lists whole numbers first), and `tableShape` (row count, columns and the cells of the first rows, for thumbnails; also of the beginning of a file). |
| [`csv.test.ts`](csv.test.ts) | Quoted-newline sample: the same grid on every path; a quote inside a cell is text, with the rows Python's `csv` gives and the two readings that differ; lines that end with CR alone; a prefix leaves out the row, or the JSON record, it was cut in, but no row behind a stray quote, and makes no rows of a long cell it ends in; a declared CSV is never sniffed as JSON, and a name in brackets is not taken for it, `[18F]FDG` included, unless a number or a word of JSON stands there alone; an undeclared table is read behind a blank corner cell and a header cell with a line break or an inch mark; the first record ends at its line where a quote is an inch mark; the first line of a header decides its delimiter; declared JSON that does not parse is no table; of several lists in a JSON object, the first of `rows`, `data`, `candidates` and `items` is the table, and of one written twice the last; repeated headers and cells past the header keep their own columns, and thousands of equal ones are named at once; `tableShape` agrees with `parseTable`. |
