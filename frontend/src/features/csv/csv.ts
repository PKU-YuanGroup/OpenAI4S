/**
 * Tabular parsers for the new workbench.
 *
 * scientific_renderers.js is the scientific-parser home and is not modified
 * (F-08: 本体不动). It does not export a CSV parser; app.js:9690-9704
 * (parseDelimited) was the only path that kept a newline inside a quoted
 * field. Everything here that needs to know where a cell ends asks `readCell`,
 * so a table's rows, its first record and its guessed delimiter cannot diverge.
 */

export type ArtifactRef = {
  filename?: string | null;
  content_type?: string | null;
};

/** What may separate the cells of a table that does not say; the first of equals is taken. */
const DELIMITERS = "\t,;|";

/** Where the text from `from` on meets a delimiter, a line break or its end. */
function cellEnd(text: string, from: number, delimiters: string): number {
  let at = from;
  for (; at < text.length; at++) {
    const c = text.charAt(at);
    if (c === "\n" || delimiters.includes(c)) break;
  }
  return at;
}

const withoutCr = (text: string): string => (text.includes("\r") ? text.replace(/\r/g, "") : text);

/**
 * Lines that end with CR alone, as Excel's "CSV (Macintosh)" writes them, end
 * with LF. The first line tells: a quoted cell further down may hold an LF.
 */
const withLf = (text: string): string =>
  text.includes("\n") && !/^[^\r\n]*\r(?![\r\n])/.test(text) ? text : text.replace(/\r\n?/g, "\n");

type Cell = {
  text: string;
  /** Where its delimiter or line break stands, or the text's length. */
  end: number;
  /** A quote opens the cell and none closes it before the text ends. */
  unclosed?: boolean;
};

/**
 * The cell that begins at `from`, as Python's `csv` reads it: a small table has
 * to read as its .csv.gz does, which the server previews. A quote opens a
 * quoted cell only at its start; there the first quote that is not doubled
 * closes it, and what follows up to the delimiter still belongs to the cell.
 * Any other quote is text: the inch mark of `12" pipe` once took the rows
 * below into its cell, up to the next one.
 *
 * Two readings differ from Python's. White space may stand before the opening
 * quote (`a, "b, c"`). And a quoted cell that runs over a line break has to end
 * with its closing quote; where other text follows it, or nothing closes the
 * cell, the opening quote is text and the row ends at its line. Python reads on
 * and hides those rows.
 */
function readCell(text: string, from: number, delimiters: string): Cell {
  const end = cellEnd(text, from, delimiters);
  const cell = text.slice(from, end);
  const lead = cell.trimStart();
  if (!lead.startsWith('"')) return { text: withoutCr(cell), end };
  const open = end - lead.length;
  let close = text.indexOf('"', open + 1);
  while (close >= 0 && text.charAt(close + 1) === '"') close = text.indexOf('"', close + 2);
  if (close < 0) return { text: withoutCr(cell), end, unclosed: true };
  const last = cellEnd(text, close + 1, delimiters);
  const tail = text.slice(close + 1, last);
  if (tail.trim() && text.slice(open, close).includes("\n")) return { text: withoutCr(cell), end };
  const quoted = text.slice(open + 1, close).replace(/""/g, '"');
  return { text: withoutCr(text.slice(from, open)) + quoted + withoutCr(tail), end: last };
}

/** What an Excel cell takes in a file at most: 32,767 characters, each quote doubled. */
const LONGEST_CELL = 65536;

/**
 * Whether the quote at `at`, which nothing closes in this beginning of a file, is
 * text, as it is in a whole file. If not, its cell ends behind the cut. `before`
 * are the cells to its left. It is text if the cell would be longer by now than
 * any is, and rows go on behind it: its line and the next 20 have as many cells
 * as the header, or all one more, as R writes them. The lines of a long answer or
 * of a JSON document in a cell do not come out equal.
 */
function isStray(text: string, at: number, sep: string, before: string[], header?: string[]): boolean {
  if (text.length - at <= LONGEST_CELL) return false;
  const lines = text.slice(at).split("\n", 22);
  const [own = 0, ...next] = parseDelimited(lines.slice(0, 21).join("\n"), sep).map((row) => row.length);
  const width = before.length + own;
  const more = header ? width - header.length : 0;
  return lines.length === 22 && width > 1 && (more === 0 || more === 1) && next.every((cells) => cells === width);
}

/**
 * The rows of a delimited text, a blank line as `[""]`. `cut` says that the
 * text is the beginning of a longer file: the row it was cut in is left out.
 */
export function parseDelimited(text: string, sep: string, cut = false): string[][] {
  const src = withLf(String(text == null ? "" : text));
  const rows: string[][] = [];
  let row: string[] = [];
  for (let at = 0; at <= src.length; ) {
    const cell = readCell(src, at, sep);
    const atEnd = cell.end === src.length;
    if (cut && (atEnd || (cell.unclosed && !isStray(src, at, sep, row, rows.find((r) => !isBlankRow(r)))))) break;
    row.push(cell.text);
    at = cell.end + 1;
    if (!atEnd && src.charAt(cell.end) !== "\n") continue;
    // Behind the last line break stands no row, only an empty cell.
    if (!atEnd || row.length > 1 || cell.text) rows.push(row);
    row = [];
  }
  return rows;
}

/**
 * The delimiter a tabular artifact actually uses.
 * Port of app.js:12892-12904.
 */
export function delimiterFor(
  filename: string | null | undefined,
  contentType: string | null | undefined,
  headerLine: string | null | undefined,
): string {
  const name = String(filename || "").toLowerCase();
  const type = String(contentType || "").toLowerCase();
  if (/\.tsv$/.test(name) || /tab-separated/.test(type)) return "\t";
  if (/\.csv$/.test(name) || /\bcsv\b/.test(type)) return ",";
  if (/\btsv\b/.test(type)) return "\t";
  // Counted where they end a cell: a quoted name may hold any of them. The first
  // line decides if it holds one. If its only name is quoted and runs on to the
  // next line, the delimiter stands behind the closing quote. What follows is not
  // counted: the commas of `buffer (NaCl, KCl, Tris)` can outnumber the tabs.
  const header = String(headerLine || "");
  const ends: Record<string, number> = {};
  for (let at = 0, runsOn = false; at < header.length && !runsOn; ) {
    const { end } = readCell(header, at, DELIMITERS);
    runsOn = header.slice(at, end).includes("\n");
    if (at && runsOn) break;
    const c = header.charAt(end);
    ends[c] = (ends[c] || 0) + 1;
    at = end + 1;
  }
  let best = ",";
  let most = 0;
  for (const candidate of DELIMITERS) {
    const count = ends[candidate] || 0;
    if (count > most) {
      best = candidate;
      most = count;
    }
  }
  return best;
}

function isBlankRow(row: string[]): boolean {
  return !row.some((c) => String(c).trim());
}

/** Cells up to the last non-blank one; trailing separators add no column. */
export function filledWidth(row: string[]): number {
  let width = row.length;
  while (width > 0 && !String(row[width - 1]).trim()) width--;
  return width;
}

/**
 * One key per column. Row objects are keyed by header, so a repeated name
 * (`mean,mean,sd`) used to overwrite its twin and cells past the header were
 * dropped. A repeat takes pandas' `.1`, `.2` suffix; a cell past the header is
 * keyed by its position, as array rows are. A sheet can have thousands of equal
 * or blank names: each goes on from the last suffix, and does not try them all.
 */
export function columnNames(header: string[], width: number): string[] {
  const seen = new Set<string>();
  const last = new Map<string, number>();
  const names: string[] = [];
  for (let i = 0; i < width; i++) {
    const base = i < header.length ? header[i] || "" : String(i);
    let name = base;
    let n = last.get(base) || 0;
    while (seen.has(name)) name = `${base}.${++n}`;
    last.set(base, n);
    seen.add(name);
    names.push(name);
  }
  return names;
}

/**
 * A table's rows keyed by column name, and those names from left to right. The
 * keys of a row do not say it: an object lists names that are whole numbers
 * before all others, so `gene,0,24` was drawn as `0, 24, gene`.
 */
export interface TableRows extends Array<Record<string, unknown>> {
  columns: string[];
}

/** Not enumerable: compared or printed, the rows are a plain list. */
const withColumns = (rows: Record<string, unknown>[], columns: string[]): TableRows =>
  Object.defineProperty(rows, "columns", { value: columns }) as TableRows;

/** Rows of cells in the order of `columns`, keyed by them; `read` is given every cell. */
export function keyedRows(columns: string[], rows: string[][], read = (cell: string): string => cell): TableRows {
  // A row starts from this: assigned to `{}`, a column of that name would be no key.
  const blank = Object.fromEntries(columns.filter((name) => name === "__proto__").map((name) => [name, ""]));
  const keyed = rows.map((row) => {
    const record: Record<string, unknown> = { ...blank };
    columns.forEach((name, i) => { record[name] = read(row[i] ?? ""); });
    return record;
  });
  return withColumns(keyed, columns);
}

/**
 * The beginning of a JSON table up to its last whole record, closed into a
 * document: `[{"a":1},{"a":2},{"a` gives `[{"a":1},{"a":2}]`, and "" where no
 * record is whole. A record stands where parseTable looks for one: in the
 * outermost list, or in a list one key down (`{"rows":[…]}`).
 */
function wholeRecords(text: string): string {
  const open: string[] = []; // the brackets not closed yet
  let quoted = false;
  let end = 0; // behind the last whole record
  let closing = "";
  for (let i = 0; i < text.length; i++) {
    const c = text.charAt(i);
    if (quoted) {
      if (c === "\\") i++;
      else if (c === '"') quoted = false;
    } else if (c === '"') quoted = true;
    else if (c === "[" || c === "{") open.push(c);
    else if (c === "]" || c === "}") {
      open.pop();
      const around = open.length <= 2 ? open.join("") : "";
      if (around === "[" || around === "{[") {
        end = i + 1;
        closing = around === "[" ? "]" : "]}";
      }
    }
  }
  return text.slice(0, end) + closing;
}

/** The JSON to parse: of a cut text, its whole records. */
const wholeJson = (text: string, cut: boolean): string => (cut ? wholeRecords(text) : text);

/**
 * Whether undeclared text opens as JSON does: a bracket after white space, and
 * behind it what can stand there in JSON (Python writes `NaN`, too), but not the
 * rest of a name (`[Na+]`, `[18F]FDG`, `{x}`). Only a number or a word of JSON
 * alone in brackets, such as `[1]`, is taken for JSON all the same. A tab before
 * the bracket on its own line can also be the delimiter behind a blank first
 * header cell (`\t[1]\t[2]`, a matrix with its row names), so there the text has
 * to parse.
 */
function opensAsJson(text: string, cut: boolean): boolean {
  const lead = /^\s*(?=\{\s*["}]|\[\s*(?:["{[\]]|(?:-?(?:\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|Infinity)|true|false|null|NaN)\s*(?:[,\]]|$)))/.exec(text);
  if (!lead) return false;
  if (!lead[0].slice(lead[0].lastIndexOf("\n") + 1).includes("\t")) return true;
  try {
    JSON.parse(wholeJson(text, cut));
    return true;
  } catch {
    return false;
  }
}

/**
 * Gives `take` every name that stands `depth` brackets deep in JSON text, from
 * left to right and with the place behind it, until it answers true.
 */
function eachName(text: string, depth: number, take: (name: string, end: number) => unknown, at = 0): void {
  const colon = /\s*:/y;
  for (let open = 0; at < text.length; at++) {
    const c = text.charAt(at);
    if (c === "[" || c === "{") open++;
    else if (c === "]" || c === "}") open--;
    else if (c === '"') {
      const from = at++;
      while (at < text.length && text.charAt(at) !== '"') at += text.charAt(at) === "\\" ? 2 : 1;
      colon.lastIndex = at + 1;
      // A text with a colon behind it is a name.
      if (open === depth && colon.test(text) && take(JSON.parse(text.slice(from, at + 1)) as string, at + 1) === true) return;
    }
  }
}

/**
 * The names in the records of a JSON table, each where `text` has it first; any
 * that it has not follow. The text is read only if a name is a whole number, as
 * the records tell the order of all others (see `TableRows`). `list` is the key
 * of the list the records are in, undefined where the document is that list.
 */
function jsonColumns(text: string, records: Record<string, unknown>[], list?: string): string[] {
  const names = new Set<string>();
  for (const record of records) for (const name of Object.keys(record)) names.add(name);
  if (![...names].some((name) => /^\d+$/.test(name))) return [...names];
  let start = 0; // Of a list that is written twice, the last one counts.
  if (list !== undefined) eachName(text, 1, (name, end) => { if (name === list) start = end; });
  const columns = new Set<string>();
  eachName(text, 2, (name) => columns.add(name).size === names.size, start);
  for (const name of names) columns.add(name);
  return [...columns];
}

/** Whether parseTable reads `text` as JSON rather than as a delimited table. */
function readsAsJson(text: string, a: ArtifactRef, cut: boolean): boolean {
  const nm = (a.filename || "").toLowerCase();
  const type = String(a.content_type || "").toLowerCase();
  // A declared CSV/TSV is not sniffed for JSON: its first header cell can
  // open with a bracket (`[Na+],[Cl-],conc`).
  const delimited = /\.(csv|tsv)$/.test(nm) || /\bcsv\b|tab-separated/.test(type);
  // Declared JSON that opens with a bracket is no table either when it does not parse.
  const declared = /json/.test(type) && /^\s*[\[{]/.test(text);
  return nm.endsWith(".json") || (!delimited && (declared || opensAsJson(text, cut)));
}

/**
 * The first record with any non-space character, else "". A record ends at the
 * first line break outside a quoted cell: cut at the line, a header cell that
 * holds one (`"dose\n(mg)"\tresponse`) hid every delimiter behind it.
 */
export function firstFilledRecord(raw: string): string {
  let start = 0;
  for (let at = 0; at <= raw.length; ) {
    const { end } = readCell(raw, at, DELIMITERS);
    at = end + 1;
    if (end < raw.length && raw.charAt(end) !== "\n") continue;
    const record = raw.slice(start, end);
    if (record.trim()) return record;
    start = at;
  }
  return "";
}

/** A delimited table's column names and the rows under its header, blank rows left out. */
function readGrid(text: string, a: ArtifactRef, cut: boolean): { columns: string[]; rows: string[][] } {
  const raw = withoutCr(withLf(String(text == null ? "" : text)));
  const first = firstFilledRecord(raw);
  const sep = delimiterFor(a.filename, a.content_type, first);
  const rows = parseDelimited(raw, sep, cut).filter((r) => !isBlankRow(r));
  // A header longer than the text still names the columns before the cell it was cut in.
  const names = rows[0] || (cut && parseDelimited(first, sep)[0]?.slice(0, -1)) || [];
  const header = names.map((c) => c.trim());
  let width = header.length;
  for (let i = 1; i < rows.length; i++) width = Math.max(width, filledWidth(rows[i] || []));
  return { columns: columnNames(header, width), rows: rows.slice(1) };
}

/**
 * Artifact table parse. JSON branch is app.js:12878; the CSV branch uses
 * parseDelimited so a newline inside quotes is one cell, not a new row. `cut`
 * says that `text` is the beginning of a longer file: its whole rows are read.
 */
export function parseTable(
  text: string,
  a: ArtifactRef = {},
  cut = false,
): TableRows | null {
  if (readsAsJson(text, a, cut)) {
    try {
      const json = wholeJson(text, cut);
      let j: unknown = JSON.parse(json);
      let list: string | undefined;
      if (!Array.isArray(j)) {
        const obj = (j || {}) as Record<string, unknown>;
        list = ["rows", "data", "candidates", "items"].find((key) => obj[key]);
        j = list && obj[list];
      }
      // A homogeneous array of arrays (`df.values.tolist()`) is a table whose
      // columns are positions; only a MIX of shapes is left as raw text.
      const lists = Array.isArray(j) && j.length > 0 && j.every((row) => Array.isArray(row));
      if (lists) {
        j = (j as unknown[][]).map((row) =>
          Object.fromEntries(row.map((value, index) => [String(index), value])),
        );
      }
      if (
        Array.isArray(j) && j.length &&
        j.every((row) => row !== null && typeof row === "object" && !Array.isArray(row))
      ) {
        // No text names a position.
        return withColumns(j, jsonColumns(lists ? "" : json, j, list));
      }
    } catch {
      // invalid JSON is not a table
    }
    return null;
  }
  const { columns, rows } = readGrid(text, a, cut);
  return rows.length ? keyedRows(columns, rows, (cell) => cell.trim()) : null;
}

/** The rows `tableShape` keeps the cells of. */
const HEAD_ROWS = 200;

/**
 * What a Files thumbnail reads off a table: its row count, its column names in
 * file order, and as text the cells of its first rows, in the order of the
 * columns. The answer is parseTable's, row for row, without its row objects; a
 * `cut` text can also name its columns and hold no whole row.
 */
export function tableShape(
  text: string,
  a: ArtifactRef = {},
  cut = false,
): { rows: number; columns: string[]; head: string[][] } | null {
  if (readsAsJson(text, a, cut)) {
    const rows = parseTable(text, a, cut);
    if (!rows) return null;
    const { columns } = rows;
    const cell = (row: Record<string, unknown>, key: string): string => {
      const value = Object.prototype.hasOwnProperty.call(row, key) ? row[key] : null;
      return value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
    };
    return { rows: rows.length, columns, head: rows.slice(0, HEAD_ROWS).map((row) => columns.map((key) => cell(row, key))) };
  }
  const { columns, rows } = readGrid(text, a, cut);
  if (!rows.length && !cut) return null;
  return { rows: rows.length, columns, head: rows.slice(0, HEAD_ROWS) };
}
