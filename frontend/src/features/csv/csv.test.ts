import { describe, expect, it } from "vitest";
import { columnNames, delimiterFor, firstFilledRecord, parseDelimited, parseTable, tableShape } from "./csv";

/**
 * Quoted-newline sample. The consumers that used to disagree
 * (parseDelimited 9690, parseTable 12878) must now agree.
 */
const QUOTED_NEWLINE = ['id,note,count', '1,"hello', 'world",2', '3,"plain",4'].join(
  "\n",
);

const EXPECTED_ROWS = [
  ["id", "note", "count"],
  ["1", "hello\nworld", "2"],
  ["3", "plain", "4"],
];

describe("CSV quoted-newline: the paths agree", () => {
  it("parseDelimited keeps the newline inside the quoted field", () => {
    expect(parseDelimited(QUOTED_NEWLINE, ",")).toEqual(EXPECTED_ROWS);
  });

  it("delimiterFor + parseDelimited matches parseDelimited with a comma", () => {
    const firstLine = QUOTED_NEWLINE.split("\n")[0] || "";
    const sep = delimiterFor("table.csv", "", firstLine);
    expect(sep).toBe(",");
    expect(parseDelimited(QUOTED_NEWLINE, sep)).toEqual(EXPECTED_ROWS);
  });

  it("parseTable object rows match the same grid", () => {
    expect(parseTable(QUOTED_NEWLINE, { filename: "table.csv" })).toEqual([
      { id: "1", note: "hello\nworld", count: "2" },
      { id: "3", note: "plain", count: "4" },
    ]);
  });

  it("doubled quotes still unescape", () => {
    expect(parseDelimited('a,"b""c"\n', ",")).toEqual([["a", 'b"c']]);
  });

  it("drops the carriage return of a line end and keeps one inside quotes", () => {
    expect(parseDelimited('a,b\r\n1,"x\r\ny"\r\n', ",")).toEqual([["a", "b"], ["1", "x\r\ny"]]);
  });

  it("reads lines that end with CR alone, as Excel's CSV (Macintosh) and Python's csv do", () => {
    const rows = [["id", "gene", "note"], ["1", "TP53", "two\nlines"], ["2", "TP53", "b"]];
    // The line break inside a cell can be another one than the lines end with.
    for (const inside of ["\r", "\n", "\r\n"]) {
      const text = `id,gene,note\r1,TP53,"two${inside}lines"\r2,TP53,b\r`;
      expect(parseDelimited(text, ",")).toEqual(rows);
      expect(tableShape(text, { filename: "mac.csv" })).toEqual({ rows: 2, columns: rows[0], head: rows.slice(1) });
      expect(parseTable(text, { filename: "mac.csv" })).toHaveLength(2);
    }
    // Written twice through a text mode on Windows: this ends one line, not two.
    expect(parseDelimited("a,b\r\r\n1,2\r\r\n", ",")).toEqual([["a", "b"], ["1", "2"]]);
  });
});

describe("a quote inside a cell is text", () => {
  it("counts for the card every column of a JSON table, and reads no cell that a record lacks", () => {
    const text = '[{"gene":"a"},{"gene":"b","s1":1,"constructor":2}]';
    expect(tableShape(text, { filename: "t.json" })).toEqual({
      rows: 2,
      columns: ["gene", "s1", "constructor"],
      head: [["a", "", ""], ["b", "1", "2"]],
    });
    expect(parseTable(text, { filename: "t.json" })!.columns).toEqual(["gene", "s1", "constructor"]);
  });

  /** A parts list written without quoting, where `"` is the inch mark. */
  const FITTINGS = 'id,name,OD\n1,12" pipe,8.6\n2,elbow,6.6\n3,5" tee,5.5\n4,cap,4.5\n';

  it("keeps every row, and every mark, of a table written without quoting", () => {
    const rows = [
      { id: "1", name: '12" pipe', OD: "8.6" },
      { id: "2", name: "elbow", OD: "6.6" },
      { id: "3", name: '5" tee', OD: "5.5" },
      { id: "4", name: "cap", OD: "4.5" },
    ];
    for (const [text, a] of [
      [FITTINGS, { filename: "fittings_small.csv" }],
      [FITTINGS.replace(/\n/g, "\r\n"), { filename: "fittings_small.csv" }],
      [FITTINGS.replace(/,/g, "\t"), { filename: "fittings.txt" }],
    ] as const) {
      expect(parseTable(text, a)).toEqual(rows);
      expect(tableShape(text, a)).toMatchObject({ rows: 4, columns: ["id", "name", "OD"] });
    }
  });

  // What Python's csv answers for the same text: a small file has to read as
  // its .csv.gz does, which the server reads (server/table_preview.py).
  it.each<[string, string[][]]>([
    ['a "b" c,d', [['a "b" c', "d"]]],
    ['"a"b,c', [["ab", "c"]]],
    ['"a" "b",c', [['a "b"', "c"]]],
    ['"a""b",""', [['a"b', ""]]],
    ['"a"""b,c', [['a"b', "c"]]],
    ['6" x 4",12" pipe\n"3",x', [['6" x 4"', '12" pipe'], ["3", "x"]]],
    ['1,"two\nlines",3\n2,b,c', [["1", "two\nlines", "3"], ["2", "b", "c"]]],
    ['a,""\n,\n"",b', [["a", ""], ["", ""], ["", "b"]]],
    ['"a, b" and "c, d",e', [['a, b and "c', ' d"', "e"]]],
  ])("reads %j as Python's csv does", (text, rows) => {
    expect(parseDelimited(text, ",")).toEqual(rows);
  });

  // Not as Python's csv, which reads on to the next quote or the file's end:
  // a cell that opens with a quote nothing closes must not hide a row.
  it("takes no row into a cell that opens with a quote and is never closed as one", () => {
    expect(parseDelimited('id,note\n1,"open\n2,b\n3,c\n', ",")).toEqual([["id", "note"], ["1", '"open'], ["2", "b"], ["3", "c"]]);
    expect(parseDelimited('id,note\n1,"open\n2,12" pipe\n3,c', ",")).toEqual([
      ["id", "note"], ["1", '"open'], ["2", '12" pipe'], ["3", "c"],
    ]);
  });

  // Nor this: Python's csv takes the quote for text and splits the cell.
  it("lets white space stand before the quote that opens a cell", () => {
    expect(parseDelimited('a, "b, c" ,d', ",")).toEqual([["a", " b, c ", "d"]]);
    expect(parseTable('a, "b, c" ,d\n1, "2, 3" ,4\n', { filename: "t.csv" })).toEqual([{ a: "1", "b, c": "2, 3", d: "4" }]);
  });
});

describe("a table read from a prefix of its file", () => {
  it("leaves out the row the prefix ends in, wherever it was cut", () => {
    const text = 'id,note\n1,12" pipe\n2,"two\n""quoted"" lines"\n3,c\n';
    const whole = parseDelimited(text, ",");
    expect(whole).toEqual([["id", "note"], ["1", '12" pipe'], ["2", 'two\n"quoted" lines'], ["3", "c"]]);
    const ends = [8, 19, 44, 48]; // where the line after each row begins
    expect(ends[3]).toBe(text.length);
    for (let cut = 0; cut <= text.length; cut++) {
      const rows = ends.filter((end) => end <= cut).length;
      expect(parseDelimited(text.slice(0, cut), ",", true), String(cut)).toEqual(whole.slice(0, rows));
    }
  });

  it("takes an opening quote for text where nothing closes it and rows go on behind it", () => {
    const line = (i: number) => `${i},text ${i},5\n`;
    const rows = Array.from({ length: 6_000 }, (_, i) => line(i + 3)).join("");
    const text = "id,note,value\n1,a,5\n" + '2,"see below,5\n' + rows;
    const whole = parseDelimited(text, ",");
    expect(whole).toHaveLength(6_003);
    // The last row is whole, too, but a cut text does not tell.
    expect(parseDelimited(text, ",", true)).toEqual(whole);
    expect(parseDelimited(text.slice(0, -3), ",", true)).toEqual(whole.slice(0, -1));
    expect(whole[2]).toEqual(["2", '"see below', "5"]);
    // A cell takes up to 65,536 characters in a file, so this one may end behind the cut.
    const start = text.indexOf('"see');
    expect(parseDelimited(text.slice(0, start + 65_536), ",", true)).toEqual(whole.slice(0, 2));
    expect(parseDelimited(text.slice(0, start + 65_537), ",", true).length).toBeGreaterThan(3_000);
    // The quote in a name; rows with one cell more than the header, as R writes them; a blank first line.
    for (const [head, first] of [
      ['id,"size,value\n', "1,a,5\n"],
      ["note,value\n", '1,"see below,5\n'],
      ["\nid,note,value\n", '1,"see below,5\n'],
    ]) {
      const table = head! + first + rows;
      expect(parseDelimited(table, ",", true)).toEqual(parseDelimited(table, ","));
    }
  });

  it("makes no rows of a long cell that the prefix ends in", () => {
    const answer = "Step 1: we mixed 5 mM NaCl, 5 mM Tris, and water, then waited.\n".repeat(2_000);
    const json = JSON.stringify(Array.from({ length: 4_000 }, (_, i) => ({ gene: "G" + i, up: i % 2 === 0 })), null, 1).replace(/"/g, '""');
    const log = Array.from({ length: 3_000 }, (_, i) => `2026-12-26 10:00:00,${100 + (i % 900)} INFO step ${i}\n`).join("");
    for (const [header, long, end] of [
      ["id,score,answer", answer, ""],
      ["id,params", json, ""],
      ["id,params,state", json, ",ok"],
      ["id,log", log, ""],
      ["note", answer, ""],
    ] as const) {
      const before = header === "note" ? "" : "7,".repeat(header.split(",").length - (end ? 2 : 1));
      const row = `${before}"${long}"${end}\n`;
      expect(row.length, header).toBeGreaterThan(80_000);
      const text = header + "\n" + row + row;
      const whole = parseDelimited(text, ",");
      expect(whole, header).toHaveLength(3);
      // Cut at every length of the second cell: only the header and the first row are whole.
      const second = header.length + 1 + row.length;
      for (let cut = second + 60; cut < text.length; cut += 9_973) {
        expect(parseDelimited(text.slice(0, cut), ",", true), `${header} ${cut - second}`).toEqual(whole.slice(0, 2));
      }
    }
  });

  it("names the columns where no row under them is whole", () => {
    const a = { filename: "t.csv" };
    expect(tableShape("id,note\n1,abc", a, true)).toEqual({ rows: 0, columns: ["id", "note"], head: [] });
    expect(parseTable("id,note\n1,abc", a, true)).toBeNull();
    // Cut inside the header: the last name may go on.
    expect(tableShape("id,note,le", a, true)).toEqual({ rows: 0, columns: ["id", "note"], head: [] });
    expect(tableShape('id,"dose\n(m', a, true)).toEqual({ rows: 0, columns: ["id"], head: [] });
  });

  it("reads the whole records of a JSON file, wherever it was cut", () => {
    const records = [{ a: 1, b: "x]},\\" }, { a: null, b: { c: [1, { d: '"' }], e: [[2]] } }, {}, { b: [] }];
    for (const [open, close] of [["[", "]"], ['\t{"n": [1, 2], "data": [\n ', "]}"], ['[ ', "\n]\n"]] as const) {
      const written = records.map((one) => JSON.stringify(one));
      const text = open + written.join(", ") + close;
      expect(parseTable(text, { filename: "t" })).toEqual(records);
      let end = open.length - 2;
      const ends = written.map((one) => (end += 2 + one.length));
      for (let cut = 0; cut <= text.length; cut++) {
        const whole = records.slice(0, ends.filter((at) => at <= cut).length);
        expect(parseTable(text.slice(0, cut), { filename: "t.json" }, true), text.slice(0, cut)).toEqual(whole.length ? whole : null);
        if (whole.length) expect(parseTable(text.slice(0, cut), { filename: "t" }, true)).toEqual(whole);
      }
    }
  });
});

describe("delimiterFor", () => {
  it("trusts .tsv / .csv before sniffing", () => {
    expect(delimiterFor("x.tsv", "", "a,b,c")).toBe("\t");
    expect(delimiterFor("x.csv", "", "a\tb\tc")).toBe(",");
    // `save_artifact("table.txt", content_type="text/tsv")`: there are more commas than tabs.
    expect(delimiterFor("table.txt", "text/tsv", 'Treatment ("low, mid, high")\tn')).toBe("\t");
    // The share page, the card and the server go by the name.
    expect(delimiterFor("de.csv", "text/tsv", "id,gene,padj")).toBe(",");
  });

  it("sniffs the widest split when the name is not csv/tsv", () => {
    expect(delimiterFor("x.txt", "", "a\tb\tc")).toBe("\t");
    expect(delimiterFor("x.dat", "", "a;b;c")).toBe(";");
  });

  it("counts what stands between cells, not what a quoted name holds", () => {
    expect(delimiterFor("x.txt", "", '"dose, mg";"response, %"')).toBe(";");
    expect(delimiterFor("x.txt", "", 'pipe 5"\tlength')).toBe("\t");
    expect(delimiterFor("x.txt", "", "note")).toBe(",");
    // As many of each: a tab first, then a comma.
    expect(delimiterFor("x.txt", "", "a|b;c,d\te")).toBe("\t");
    expect(delimiterFor("x.txt", "", "a|b;c,d")).toBe(",");
  });
});

describe("heterogeneous JSON tables", () => {
  const wrap = (key: string | null, rows: unknown[]) => JSON.stringify(key ? { [key]: rows } : rows);
  it("keeps sparse object rows unchanged through every supported wrapper", () => {
    for (const key of [null, "rows", "data", "candidates", "items"]) {
      expect(parseTable(wrap(key, [{}, { late: 0, valid: false }]), { filename: "data.json" })).toEqual(
        [{}, { late: 0, valid: false }],
      );
    }
  });
  it("takes the first of rows, data, candidates and items that holds something", () => {
    const lists = { items: [{ i: 1 }], candidates: [{ c: 1 }], data: [{ d: 1 }], rows: [{ r: 1 }] };
    const table = (over: object) => parseTable(JSON.stringify({ ...lists, ...over }), { filename: "data.json" });
    expect(table({})).toEqual(lists.rows);
    expect(table({ rows: null })).toEqual(lists.data);
    expect(table({ rows: 0, data: "" })).toEqual(lists.candidates);
    expect(table({ rows: 0, data: "", candidates: false })).toEqual(lists.items);
  });
  it("has the columns of the list written first until a record of the second one is whole", () => {
    const text = '{"rows":[{"24":1,"gene":"MYC","0":3}],"rows":[{"gene":"TP53","0":2},{"24":';
    const columns = (end: number) => parseTable(text.slice(0, end), { filename: "data.json" }, true)?.columns;
    const second = text.indexOf("}", text.indexOf("TP53"));
    expect(columns(text.indexOf("}"))).toBeUndefined();
    expect(columns(text.indexOf("}") + 1)).toEqual(["24", "gene", "0"]);
    expect(columns(second)).toEqual(["24", "gene", "0"]);
    expect(columns(second + 1)).toEqual(["gene", "0"]);
    expect(columns(text.length)).toEqual(["gene", "0"]);
  });
  it("refuses a non-object at any row instead of filtering it from the source", () => {
    for (const key of [null, "rows", "data", "candidates", "items"]) {
      for (const invalid of [null, [], 0, false, "text"]) {
        for (const rows of [
          [invalid, { a: 1 }], [{ a: 1 }, invalid], [{ a: 1 }, invalid, { b: 2 }],
        ]) {
          expect(parseTable(wrap(key, rows), { filename: "data.json" })).toBeNull();
        }
      }
    }
  });
});

describe("delimited tables keep every column (AUDIT A44)", () => {
  it("does not sniff a declared CSV/TSV as JSON when a header opens with a bracket", () => {
    expect(parseTable("[Na+],[Cl-],conc\n1,2,3\n", { filename: "ions.csv" })).toEqual([
      { "[Na+]": "1", "[Cl-]": "2", conc: "3" },
    ]);
    expect(parseTable("{a}\tb\n1\t2\n", { filename: "t", content_type: "text/tab-separated-values" })).toEqual([
      { "{a}": "1", b: "2" },
    ]);
    // Undeclared text that looks like JSON is still read as JSON.
    expect(parseTable('[{"a":1}]', { filename: "rows.txt" })).toEqual([{ a: 1 }]);
  });

  it("suffixes a repeated header instead of overwriting its twin", () => {
    expect(parseTable("mean,mean,sd,mean\n1,2,3,4\n", { filename: "t.csv" })).toEqual([
      { mean: "1", "mean.1": "2", sd: "3", "mean.2": "4" },
    ]);
  });

  it("names thousands of equal columns without trying every suffix for each", () => {
    // Blank names, as a sheet with formatted but empty columns has. The card of
    // such a file, which is drawn without a click, stopped the page for seconds.
    const started = performance.now();
    const names = columnNames(["id", ...Array<string>(40_000).fill("")], 40_001);
    expect(performance.now() - started).toBeLessThan(2_000);
    expect(names.slice(0, 4)).toEqual(["id", "", ".1", ".2"]);
    expect(names[40_000]).toBe(".39999");
    expect(new Set(names).size).toBe(40_001);
  });

  it("keeps cells past the header under their position; trailing separators add nothing", () => {
    expect(parseTable("a,b\n1,2,3\n4,5\n", { filename: "t.csv" })).toEqual([
      { a: "1", b: "2", "2": "3" },
      { a: "4", b: "5", "2": "" },
    ]);
    expect(parseTable("a,b\n1,2,\n3,4,,\n", { filename: "t.csv" })).toEqual([
      { a: "1", b: "2" },
      { a: "3", b: "4" },
    ]);
  });
});

describe("undeclared tables, as pandas writes them", () => {
  // Neither the name nor the type says the delimiter, so the reader looks for it.
  const undeclared = { filename: "table.txt", content_type: "text/plain" };

  it("reads a matrix whose blank corner cell stands before a bracketed name", () => {
    const text = "\t[Na+]\t[Cl-]\nplasma\t140\t103\ncytosol\t12\t4\n";
    expect(parseTable(text, undeclared)).toEqual([
      { "": "plasma", "[Na+]": "140", "[Cl-]": "103" },
      { "": "cytosol", "[Na+]": "12", "[Cl-]": "4" },
    ]);
    expect(tableShape(text, undeclared)).toMatchObject({ rows: 2, columns: ["", "[Na+]", "[Cl-]"] });
    expect(parseTable("\n\t{x}\nA\t1\n", undeclared)).toEqual([{ "": "A", "{x}": "1" }]);
  });

  it("reads a header whose first name stands in brackets, unless JSON could open so", () => {
    for (const name of ["[Na+]", "{x}", "[mean]", "[ %]", "{1}", "[.5]", "[18F]FDG", "[3H]thymidine", "[1-13C]pyruvate", "[NaN3]", "[2E]", "[true mean]"]) {
      expect(parseTable(name + "\tconc\n1\t2\n", undeclared), name).toEqual([{ [name]: "1", conc: "2" }]);
    }
    for (const text of ['["a"]', "[ [1]]", "[{}]", "[]", "[-1]", "[1.5e-3 ]", "[null]", "[NaN, 1]", "[-Infinity]", '{ "a":1}', "{}"]) {
      expect(parseTable(text + "\nx\ty\n", undeclared), text).toBeNull();
    }
  });

  it("still reads JSON as JSON, indented with tabs or not", () => {
    expect(parseTable('\t[{"a":1}]', undeclared)).toEqual([{ a: 1 }]);
    expect(parseTable('\n\t{\n\t\t"rows": [{"a": 1}]\n\t}\n', undeclared)).toEqual([{ a: 1 }]);
    // One object a line is neither a JSON document nor a table.
    expect(parseTable('{"a":1,"b":2}\n{"a":3,"b":4}\n', undeclared)).toBeNull();
  });

  it("shows declared JSON that does not parse as its text, also when a tab stands first", () => {
    const declared = { filename: "result", content_type: "application/json; charset=utf-8" };
    for (const text of ['\t{"a":1}\n\t{"a":2}\n', "\t[1,NaN],\n\t[2,3]\n"]) {
      expect(parseTable(text, declared)).toBeNull();
      expect(tableShape(text, declared)).toBeNull();
      expect(tableShape(text, declared, true)?.columns ?? []).not.toContain("");
    }
    // One object a line, under the type of such a file.
    expect(parseTable('\t{"a":1}\n\t{"a":2}\n', { filename: "x.jsonl", content_type: "application/x-ndjson" })).toBeNull();
    expect(parseTable('\t[{"a":1}]\n', declared)).toEqual([{ a: 1 }]);
    expect(parseTable("a,b\n1,2\n", declared)).toEqual([{ a: "1", b: "2" }]);
  });

  it("finds the delimiter behind a header cell that holds a line break", () => {
    const text = '"dose\n(mg)"\tresponse\r\n5\t0.1\r\n10\t0.4\r\n';
    expect(parseTable(text, undeclared)).toEqual([
      { "dose\n(mg)": "5", response: "0.1" },
      { "dose\n(mg)": "10", response: "0.4" },
    ]);
    expect(tableShape(text, undeclared)).toMatchObject({ rows: 2, columns: ["dose\n(mg)", "response"] });
  });

  it("goes by the delimiters of the first line, not by what a name behind it holds", () => {
    const text = 'id\t"dose\n(mg)"\tbuffer (NaCl, KCl, Tris, EDTA)\n1\t5\tyes\n2\t10\tno\n';
    const columns = ["id", "dose\n(mg)", "buffer (NaCl, KCl, Tris, EDTA)"];
    expect(tableShape(text, undeclared)).toMatchObject({ rows: 2, columns, head: [["1", "5", "yes"], ["2", "10", "no"]] });
    expect(Object.keys(parseTable(text, undeclared)?.[0] ?? {})).toEqual(columns);
    // A quoted name that holds the line break may also hold what looks like a delimiter.
    expect(delimiterFor("t", "", '"dose, total\n(mg)"\tresponse')).toBe("\t");
  });

  it("takes the delimiter behind a first name with a line break, not what a later name holds", () => {
    for (const [sep, name] of [["\t", "buffer (NaCl, KCl, Tris)"], [",", "groups (a; b; c)"], [";", "P(x|y|z)"]] as const) {
      const text = `"dose\n(mg)"${sep}${name}\n5${sep}yes\n10${sep}no\n`;
      expect(tableShape(text, undeclared)).toMatchObject({ rows: 2, columns: ["dose\n(mg)", name], head: [["5", "yes"], ["10", "no"]] });
    }
  });

  it("finds the delimiter behind a header cell that holds an inch mark", () => {
    const text = 'pipe 5"\tlength\n1\t2\n';
    expect(parseTable(text, undeclared)).toEqual([{ 'pipe 5"': "1", length: "2" }]);
    expect(tableShape(text, undeclared)).toMatchObject({ rows: 1, columns: ['pipe 5"', "length"] });
  });
});

describe("where the first record ends", () => {
  it("runs over the line breaks of quoted cells", () => {
    expect(firstFilledRecord('"dose\n(mg)" , "say ""hi""\n\nthere",x\n1,2,3\n')).toBe('"dose\n(mg)" , "say ""hi""\n\nthere",x');
    expect(firstFilledRecord('\n \n"dose\n(mg)"\n1\n')).toBe('"dose\n(mg)"');
    expect(firstFilledRecord("\nid,name,")).toBe("id,name,");
  });

  it("stops at the line when a quote is an inch mark", () => {
    for (const header of ['id,name,OD (")', 'id\t5"\tname', '6" x 4",12" pipe,id']) {
      expect(firstFilledRecord(header + '\n1,elbow,6.6\n2,12" pipe,8.6\n"3",a,b\n')).toBe(header);
    }
  });

  it("stops at the line when the cell a quote opens is never closed as one", () => {
    expect(firstFilledRecord('"OD,length\n1,2\n')).toBe('"OD,length');
    expect(firstFilledRecord('"OD,length\n12" pipe,2\n')).toBe('"OD,length');
    expect(firstFilledRecord('id,"\n')).toBe('id,"');
  });
});

describe("array-of-array JSON tables", () => {
  it("renders a homogeneous array of arrays as positional columns", () => {
    expect(parseTable("[[1,2],[3,4]]", { filename: "values.json" })).toEqual([
      { "0": 1, "1": 2 },
      { "0": 3, "1": 4 },
    ]);
    expect(parseTable(JSON.stringify({ rows: [["a"], ["b", "c"]] }), { filename: "values.json" })).toEqual([
      { "0": "a" },
      { "0": "b", "1": "c" },
    ]);
  });
  it("still refuses a mix of array and object rows", () => {
    expect(parseTable("[[1,2],{\"a\":1}]", { filename: "values.json" })).toBeNull();
  });
});

describe("tableShape: parseTable's rows and columns without the row objects (AUDIT P06)", () => {
  /** What the thumbnail reads off parseTable: the row count and the column set. */
  function fromParse(text: string, a: { filename?: string; content_type?: string }) {
    const rows = parseTable(text, a);
    return rows && rows.length ? { rows: rows.length, columns: Object.keys(rows[0] || {}).sort() } : null;
  }
  function shape(text: string, a: { filename?: string; content_type?: string }) {
    const found = tableShape(text, a);
    return found && { rows: found.rows, columns: [...found.columns].sort() };
  }

  it("agrees with parseTable on hand-picked tables", () => {
    const cases: Array<[string, { filename?: string; content_type?: string }]> = [
      [QUOTED_NEWLINE, { filename: "t.csv" }],
      ["gene\tlogFC\tpval\nTP53\t2.4\t0.001\n", { filename: "de.tsv" }],
      ["gene\ts1\ts2\ts3\nA\t1\t2\t3\n", { filename: "counts.txt" }],
      ["mean,mean,sd\r\n1,2,3\r\n\r\n4,5,6,7\r\n", { filename: "t.csv" }],
      ['a,"b\r\n""c"""\n1,2\n, \n', { filename: "t.csv" }],
      ["[Na+],[Cl-],conc\n1,2,3\n", { filename: "ions.csv" }],
      ["\t[Na+]\t[Cl-]\nplasma\t140\t103\n", { filename: "ions" }],
      ['"dose\r\n(mg)"\tresponse\n5\t0.1\n', { filename: "dose" }],
      ['[{"a":1,"b":2},{"a":3}]', { filename: "rows.json" }],
      ["only a header\n", { filename: "t.csv" }],
      ["", { filename: "t.csv" }],
    ];
    for (const [text, a] of cases) expect(shape(text, a)).toEqual(fromParse(text, a));
    expect(tableShape("x,y,x\n1,2,3,4\n", { filename: "t.csv" })).toMatchObject({ rows: 1, columns: ["x", "y", "x.1", "3"] });
  });

  it("keeps the cells of the first rows in the order of the columns", () => {
    expect(tableShape("x,2024\na,1\nb\n", { filename: "t.csv" })).toEqual({ rows: 2, columns: ["x", "2024"], head: [["a", "1"], ["b"]] });
    expect(tableShape('[{"x":null,"y":{"z":1}},{"y":2}]', { filename: "t.json" })).toEqual({
      rows: 2, columns: ["x", "y"], head: [["", '{"z":1}'], ["", "2"]],
    });
    const long = tableShape("x\n" + "1\n".repeat(300), { filename: "t.csv" });
    expect([long?.rows, long?.head.length]).toEqual([300, 200]);
  });

  it("agrees with parseTable on generated delimited text", () => {
    const tokens = ["a", "b", "7", " ", " ", ",", "\t", ";", "|", '"', '""', "\n", "\r\n", "\r", "[", "{"];
    const names = ["t.csv", "t.tsv", "t.txt", "t"];
    let x = 3;
    const next = (n: number) => ((x = (Math.imul(x, 1103515245) + 12345) >>> 0), (x >>> 8) % n);
    let tables = 0;
    for (let run = 0; run < 3000; run++) {
      let text = "";
      for (let i = 0, n = 1 + next(40); i < n; i++) text += tokens[next(tokens.length)];
      const a = { filename: names[next(names.length)] };
      const expected = fromParse(text, a);
      if (expected) tables += 1;
      expect(shape(text, a), JSON.stringify([text, a])).toEqual(expected);
    }
    // Most generated texts must be real tables, or agreeing on `null` proves little.
    expect(tables).toBeGreaterThan(1000);
  });
});
