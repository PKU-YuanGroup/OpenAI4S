import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, expect, it } from "vitest";

import { columnNames, firstFilledRecord, parseDelimited, parseTable, tableShape } from "../features/csv/csv";
import { fc } from "./fc";

/** Properties of the table reader behind the viewer, the Files tiles and the Notebook (`features/csv`). */

const DELIMITERS = ["\t", ",", ";", "|"];

/** One cell as a CSV writer puts it: quoted when it holds a delimiter, a quote or a line break. */
function writeCell(cell: string, sep: string, sniffed: boolean): string {
  const risky = cell.includes(sep) || /["\n]/.test(cell) || (sniffed && DELIMITERS.some((d) => cell.includes(d)));
  return risky ? '"' + cell.replace(/"/g, '""') + '"' : cell;
}

const cellText = fc.oneof(
  fc.stringMatching(/^[A-Za-z0-9 .+\-_]{0,8}$/),
  fc.constantFrom("", " ", "[Na+]", "{x}", "mean", "sd", "数据", "a,b", "a\tb", "x;y", "p|q", 'say "hi"', '"', "line1\nline2", "1e-3", "  padded  "),
);

/** A cell written without quoting though it holds a quote, as R's `quote = FALSE` does. */
const inch = fc.constantFrom('OD (")', '12" pipe', '5"', '6" x 4"', '3\'4"');

const header = fc
  .array(fc.oneof(cellText, fc.constantFrom("mean", "mean", "mean.1", "3", "0")), { minLength: 1, maxLength: 6 })
  .filter((cells) => cells.some((c) => c.trim() !== ""));

const table = fc.record({
  header,
  rows: fc.array(fc.array(cellText, { maxLength: 8 }), { minLength: 1, maxLength: 8 }),
  sep: fc.constantFrom("\t", ",", ";", "|"),
  // How the file says what it is: by name, by type, or not at all.
  declared: fc.constantFrom("name", "type", "none"),
  eol: fc.constantFrom("\n", "\r\n"),
  leadingBlank: fc.boolean(),
  trailingEol: fc.boolean(),
});

const blank = (row: string[]) => !row.some((cell) => cell.trim() !== "");
const filledWidth = (row: string[]) => {
  let width = row.length;
  while (width > 0 && !(row[width - 1] as string).trim()) width--;
  return width;
};

/** The rows `share.js` draws for a CSV when a visitor clicks its card. */
async function sharePage(): Promise<(csv: string) => Promise<string[][]>> {
  class Element {
    children: Element[] = [];
    onclick = () => {};
    private text = "";
    constructor(readonly tag: string) {}
    appendChild = (child: Element) => this.children.push(child);
    get textContent(): string {
      return this.text;
    }
    set textContent(value: string) {
      this.children = [];
      this.text = value;
    }
  }
  const ids: Record<string, Element> = {};
  const byId = (id: string) => (ids[id] ??= new Element("div"));
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const view = { artifacts: [{ filename: "t.csv", content_type: "text/csv", sha256: "0" }] };
  let csv = "";
  runInNewContext(readFileSync(new URL("../../../openai4s/server/webui/share/share.js", import.meta.url), "utf8"), {
    document: { createElement: (tag: string) => new Element(tag), getElementById: byId, querySelectorAll: () => [] },
    fetch: async (path: string) => ({ ok: true, json: async () => (path === "/api/view" ? view : {}), text: async () => csv }),
    navigator: {},
    window: { location: {} },
  });
  await settle();
  return async (text) => {
    csv = text;
    byId("artifact-grid").children[0]!.onclick();
    await settle();
    const table = byId("preview-body").children[0]!;
    return table.children.map((tr) => tr.children.map((cell) => cell.textContent));
  };
}

describe("reading a delimited table", () => {
  /**
   * Rule: a CSV or TSV, declared by name or type or recognised from a header
   * of two or more cells, reads back as the rows and cells it was written
   * from: every header kept as written (a bracketed one too), a repeated
   * header given its own `.1`/`.2` key, every cell past the header kept under
   * its position, blank rows left out, and the row count and the column names
   * the Files tile shows, from left to right, agreeing with it.
   * Generalises: 613bf0c53, 54ef6e8cf
   */
  it("keeps every header and every cell", async () => {
    await fc.assert(
      fc.property(table, ({ header: head, rows, sep, declared, eol, leadingBlank, trailingEol }) => {
        const sniffed = declared === "none";
        // A header of one cell names no delimiter.
        fc.pre(!sniffed || head.length >= 2);
        fc.pre(rows.some((row) => !blank(row)));
        const text =
          (leadingBlank ? eol : "") +
          [head, ...rows].map((row) => row.map((cell) => writeCell(cell, sep, sniffed)).join(sep)).join(eol) +
          (trailingEol ? eol : "");
        const ext = sep === "\t" ? ".tsv" : sep === "," ? ".csv" : ".txt";
        // Only a CSV or a TSV can declare itself.
        fc.pre(declared === "none" || sep === "\t" || sep === ",");
        const ref =
          declared === "name"
            ? { filename: "data/table" + ext }
            : declared === "type"
              ? { filename: "table", content_type: sep === "\t" ? "text/tab-separated-values" : "text/csv" }
              : { filename: "table" };

        const parsed = parseTable(text, ref);
        const kept = rows.filter((row) => !blank(row));
        expect(parsed).not.toBeNull();
        expect(parsed!.length).toBe(kept.length);
        const width = Math.max(head.length, ...kept.map(filledWidth));
        const shape = tableShape(text, ref);
        expect(shape?.rows).toBe(kept.length);
        const columns = shape!.columns;
        expect(new Set(columns).size).toBe(width);
        expect(parsed!.columns).toEqual(columns);
        expect(new Set(Object.keys(parsed![0] as object))).toEqual(new Set(columns));
        columns.forEach((name, i) => {
          const base = i < head.length ? (head[i] as string).trim() : String(i);
          expect(name === base || (name.startsWith(base + ".") && /^\d+$/.test(name.slice(base.length + 1)))).toBe(true);
        });
        kept.forEach((row, r) => {
          columns.forEach((name, i) => {
            expect((parsed![r] as Record<string, unknown>)[name]).toBe((row[i] ?? "").trim());
          });
        });
      }),
      // A bracketed first name of an undeclared table is drawn once in some 200 runs.
      { examples: [[{ header: ["[Na+]", "conc"], rows: [["140", "7.4"]], sep: "\t", declared: "none", eol: "\n", leadingBlank: false, trailingEol: true }]] },
    );
  });

  /**
   * Rule: every column has a key of its own: its name, or where that is taken
   * the first of `.1`, `.2`, … that is not.
   */
  it("gives a repeated name the first suffix that is free", async () => {
    const name = fc.constantFrom("", "a", "a", "a.1", "a.2", "a.1.1", ".1", "3", "4", "4.1");
    await fc.assert(
      fc.property(fc.array(name, { maxLength: 12 }), fc.nat({ max: 5 }), (names, past) => {
        const keys: string[] = [];
        for (let i = 0; i < names.length + past; i++) {
          const base = names[i] ?? String(i);
          const free = [base, ...Array.from({ length: i + 1 }, (_, n) => `${base}.${n + 1}`)].find((key) => !keys.includes(key));
          keys.push(free!);
        }
        expect(columnNames(names, names.length + past)).toEqual(keys);
      }),
    );
  });

  /**
   * Rule: where the first name runs over a line break, the character behind its
   * closing quote separates the columns, whatever the names behind it hold.
   */
  it("finds an undeclared delimiter behind a first name with a line break", async () => {
    // As pandas writes a table: a name that holds another delimiter is not quoted for it.
    const name = fc.oneof(cellText, fc.constantFrom("buffer (NaCl, KCl, Tris)", "a; b; c", "P(x|y|z)", "a\tb\tc"));
    await fc.assert(
      fc.property(fc.constantFrom("dose\n(mg)", "dose, total\n(mg)", 'x\n"y"'), fc.array(name, { minLength: 1, maxLength: 4 }), fc.constantFrom(...DELIMITERS), (first, names, sep) => {
        const text = [first, ...names].map((cell) => writeCell(cell, sep, false)).join(sep) + "\n" + ["1", ...names.map(() => "2")].join(sep) + "\n";
        const shape = tableShape(text, { filename: "table", content_type: "text/plain" });
        expect(shape?.head).toEqual([["1", ...names.map(() => "2")]]);
        expect(shape?.columns[0]).toBe(first);
      }),
    );
  });

  /**
   * Rule: the first record is the header as written, the line breaks of its
   * quoted cells included, and nothing of the rows below. A quote inside a
   * cell written without quoting (`12" pipe`) is text wherever it stands.
   */
  it("ends the header's record where the header ends", async () => {
    const row = fc.array(fc.oneof(cellText.map((cell) => writeCell(cell, ",", true)), inch), { minLength: 1, maxLength: 5 });
    await fc.assert(
      fc.property(
        row.filter((cells) => cells.join("").trim() !== ""),
        fc.array(row, { maxLength: 6 }),
        fc.constantFrom(...DELIMITERS),
        fc.constantFrom("", "\n", " \n\n"),
        (head, rows, sep, blankLines) => {
          const text = blankLines + [head, ...rows].map((cells) => cells.join(sep)).join("\n");
          expect(firstFilledRecord(text)).toBe(head.join(sep));
        },
      ),
    );
  });

  /**
   * Rule: rows whose cells are quoted as a CSV writer quotes them, or hold a
   * quote without being quoted (`12" pipe`), read back cell for cell. From
   * the beginning of such a file, the rows that are whole in it and no more.
   */
  it("reads a quote inside a cell as text, and only whole rows of a prefix", async () => {
    const cell = fc.oneof(
      fc.record({ value: cellText, bare: fc.constant(false) }),
      fc.record({ value: inch, bare: fc.constant(true) }),
    );
    await fc.assert(
      fc.property(
        fc.array(fc.array(cell, { minLength: 1, maxLength: 5 }), { minLength: 1, maxLength: 6 }),
        fc.constantFrom(...DELIMITERS),
        fc.double({ min: 0, max: 1, noNaN: true }),
        (cells, sep, at) => {
          const lines = cells.map((row) => row.map((c) => (c.bare ? c.value : writeCell(c.value, sep, true))).join(sep) + "\n");
          const text = lines.join("");
          const values = cells.map((row) => row.map((c) => c.value));
          expect(parseDelimited(text, sep)).toEqual(values);
          const cut = Math.floor(at * text.length);
          let whole = 0;
          for (let end = 0; whole < lines.length && (end += lines[whole]!.length) <= cut; ) whole++;
          expect(parseDelimited(text.slice(0, cut), sep, true)).toEqual(values.slice(0, whole));
        },
      ),
    );
  });

  /**
   * Rule: a quote that opens a cell and is never closed as one takes no row
   * into that cell. Where no cell ends with a quote, each line is a row and
   * reads as it does alone.
   */
  it("keeps the rows apart below a stray opening quote", async () => {
    const cell = fc.array(fc.constantFrom('"', '""', "12", " "), { maxLength: 4 }).map((parts) => parts.join("") + "x");
    const line = fc.array(cell, { minLength: 1, maxLength: 4 }).map((cells) => cells.join(","));
    await fc.assert(
      fc.property(fc.array(line, { minLength: 1, maxLength: 6 }), (lines) => {
        expect(parseDelimited(lines.join("\n"), ",")).toEqual(lines.map((one) => parseDelimited(one, ",")[0]));
      }),
    );
  });

  /**
   * Rule: the page of a shared session, which cannot load the workbench's
   * reader and has its own, draws the rows that parseDelimited reads.
   */
  it("reads a CSV on the share page as the workbench does", async () => {
    const draw = await sharePage();
    const piece = fc.constantFrom("a", "b", ",", '"', '""', " ", "\t", "\u00a0", "\n", "\r\n", "\r", '"a, b"', '"a\nb"', '12" pipe');
    await fc.assert(
      fc.asyncProperty(fc.array(piece, { maxLength: 30 }), async (pieces) => {
        const text = pieces.join("");
        expect(await draw(text), JSON.stringify(text)).toEqual(parseDelimited(text, ",").filter((row) => !blank(row)));
      }),
    );
  });

  /**
   * Rule: the beginning of a JSON table reads as the records that are whole in
   * it, whatever they hold, and as no table where there is none.
   */
  it("reads the whole records of the beginning of a JSON table", async () => {
    await fc.assert(
      fc.property(
        fc.array(fc.dictionary(fc.string({ maxLength: 4 }), fc.jsonValue({ maxDepth: 3 }), { maxKeys: 4 }), { minLength: 1, maxLength: 5 }),
        fc.constantFrom(["[", "]"], [" [\n ", " ]\n"], ['{"rows":[', "]}"], ['{"n": [1, "]"], "data" : [ ', "], \"end\": {}}"]),
        fc.constantFrom(0, 2),
        fc.double({ min: 0, max: 1, noNaN: true }),
        (records, [open, close], indent, at) => {
          const written = records.map((record) => JSON.stringify(record, null, indent));
          const text = open + written.join(",") + close;
          const cut = Math.floor(at * text.length);
          let whole = 0;
          for (let end = open!.length - 1; whole < written.length && (end += 1 + written[whole]!.length) <= cut; ) whole++;
          const read = parseTable(text.slice(0, cut), { filename: "t.json" }, true);
          expect(JSON.stringify(read)).toBe(JSON.stringify(whole ? records.slice(0, whole) : null));
        },
      ),
    );
  });

  /**
   * Rule: the columns of a JSON table stand as its records write them, each
   * where it comes first, whatever they are called and whatever the values or
   * the document around the records hold, and the Files tile shows the same.
   * The beginning of the file has the columns of its whole records.
   */
  it("keeps the columns of a JSON table in the order of the file", async () => {
    const name = fc.constantFrom("gene", "0", "7", "24", "2024", "01", "-1", "", "rows", 'a"b', "\\", "数据", "__proto__");
    const value = fc.oneof(
      name,
      fc.constantFrom<unknown>(1, null, "x", '"7": 1', '{"7":', "]", "}", '\\"', [], {}),
      fc.dictionary(name, fc.nat(), { maxKeys: 3 }),
      fc.array(fc.dictionary(name, fc.nat(), { maxKeys: 3 }), { maxLength: 2 }),
    );
    const record = fc.uniqueArray(fc.tuple(name, value), { maxLength: 6, selector: ([key]) => key });
    const written = (pairs: Array<[string, unknown]>, space: string) =>
      "{" + pairs.map(([key, val]) => space + JSON.stringify(key) + space + ":" + JSON.stringify(val)).join(",") + "}";
    await fc.assert(
      fc.property(
        fc.array(record, { minLength: 1, maxLength: 5 }),
        fc.constantFrom(
          ["[", "]"], ['{"rows":[', "]}"], ['{"7":[{"7":1,"gene":2}],"n":{"data":[{"24":1,"0":2}]},"data":[', '],"rows":null,"more":[{"9":1}]}'],
          ['{"rows":[{"24":1,"gene":2,"0":3}],"rows":[', "]}"],
        ),
        fc.constantFrom("", " ", "\n  "),
        fc.double({ min: 0, max: 1, noNaN: true }),
        (records, [open, close], space, at) => {
          const lines = records.map((pairs) => written(pairs, space));
          const text = open + lines.join(",") + close;
          const names = (whole: number) => [...new Set(records.slice(0, whole).flatMap((pairs) => pairs.map(([key]) => key)))];
          expect(parseTable(text, { filename: "t.json" })?.columns).toEqual(names(records.length));
          expect(tableShape(text, { filename: "t.json" })?.columns).toEqual(names(records.length));
          const cut = Math.floor(at * text.length);
          let whole = 0;
          for (let end = open!.length - 1; whole < lines.length && (end += 1 + lines[whole]!.length) <= cut; ) whole++;
          // Of a list that is written twice, the last one counts, once a record of it is whole.
          const earlier = open!.startsWith('{"rows":[{') && cut > open!.indexOf("}") ? ["24", "gene", "0"] : undefined;
          expect(parseTable(text.slice(0, cut), { filename: "t.json" }, true)?.columns).toEqual(whole ? names(whole) : earlier);
        },
      ),
    );
  });

  /**
   * Rule: a JSON list of equal-shaped lists (`df.values.tolist()`) is a
   * table whose columns are the positions, each value kept as it was.
   * Generalises: a5764cd7a
   */
  it("reads a JSON list of lists as positional columns", async () => {
    await fc.assert(
      fc.property(
        fc.array(fc.array(fc.jsonValue({ maxDepth: 2 }), { maxLength: 5 }), { minLength: 1, maxLength: 6 }),
        fc.constantFrom({ filename: "values.json" }, { filename: "values" }),
        (lists, ref) => {
          const parsed = parseTable(JSON.stringify(lists), ref);
          expect(parsed).not.toBeNull();
          expect(parsed!.length).toBe(lists.length);
          lists.forEach((list, r) => {
            const row = parsed![r] as Record<string, unknown>;
            expect(Object.keys(row).length).toBe(list.length);
            list.forEach((value, i) => expect(row[String(i)]).toEqual(JSON.parse(JSON.stringify(value))));
          });
        },
      ),
    );
  });
});
