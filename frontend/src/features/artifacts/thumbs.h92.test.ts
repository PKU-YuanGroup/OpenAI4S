import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { filesT } from "./copy";
import { pruneThumbReads, tileTable, tileThumb } from "./thumbs";
import type { ArtifactRow } from "./types";

/**
 * H-92: a library table card marked every column with the same "T", numeric
 * columns included, while the answer card for the same file said which
 * columns are numbers. The card now uses the answer card's inference.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  html = "";
  isConnected = true;
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.html = value;
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
}

const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
const settle = async (rounds = 6) => {
  for (let i = 0; i < rounds; i++) await new Promise<void>((resolve) => setTimeout(resolve, 0));
};
/** Each column the tile draws: its name, the type its glyph stands for, and its tooltip. */
const columns = (tile: HTMLElement) =>
  walk(tile as unknown as Node)
    .filter((node) => node.className.startsWith("col"))
    .map((node) => [node.children[1]!.textContent, node.className.slice("col col-".length), node.title]);
const partial = (tile: HTMLElement) =>
  walk(tile as unknown as Node).some((node) => node.textContent === filesT("files.thumb.partial"));

const CSV = "gene,mean_estimate,bias,n_ctrl,run_date,passed\nTP53,2.4,-0.1,12,2026-11-01,yes\nBRCA1,-1.1,0.03,9,2026-11-02,no\n";

describe("H-92 library table card column types", () => {
  let body: string;

  beforeEach(() => {
    resetStoreFields();
    body = CSV;
    vi.stubGlobal("document", { createElement: () => new Node() });
    setArtifactsFetch(async () => new Response(body));
  });
  afterEach(() => {
    pruneThumbReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("infers each column's type the way the answer cards do", () => {
    const row: ArtifactRow = { id: "t", filename: "stats.csv", content_type: "text/csv" };
    const types = (text: string, a: ArtifactRow) => tileTable(text, a, false, 6)!.columns.map((column) => column.type);
    expect(types(CSV, row)).toEqual(["text", "number", "number", "number", "date", "boolean"]);
    const json: ArtifactRow = { id: "j", filename: "rows.json", content_type: "application/json" };
    expect(types('[{"gene":"TP53","rin":7.9},{"gene":"BRCA1","rin":8.1}]', json)).toEqual(["text", "number"]);
  });

  it("counts every column of a table and names an encoding that is not UTF-8", async () => {
    const texts = async (id: string, bytes: BodyInit) => {
      setArtifactsFetch(async () => new Response(bytes));
      const tile = tileThumb({ id, filename: `${id}.csv`, content_type: "text/csv", version_id: "v1", size_bytes: 60 });
      await settle();
      return walk(tile as unknown as Node).map((node) => [node.className, node.textContent]);
    };
    // The card draws three of the six columns.
    expect(await texts("utf8", CSV)).toContainEqual(["rc", "2 rows · 6 columns"]);
    expect((await texts("utf8", CSV)).map(([name]) => name)).not.toContain("thumb-encoding");
    // `基因,剂量` as GB18030.
    const gb = new Uint8Array([0xbb, 0xf9, 0xd2, 0xf2, 0x2c, 0xbc, 0xc1, 0xc1, 0xbf, ...new TextEncoder().encode("\nTP53,5\n")]);
    expect(await texts("gb", gb)).toContainEqual(["thumb-encoding", "GB18030"]);
  });

  it("marks a numeric column with a number glyph, not the text 'T'", async () => {
    const tile = tileThumb({ id: "t", filename: "stats.csv", content_type: "text/csv", version_id: "v1", size_bytes: CSV.length });
    await settle();
    const cols = walk(tile as unknown as Node).filter((node) => node.className.startsWith("col"));
    expect(cols.map((node) => node.className)).toEqual(["col col-text", "col col-number", "col col-number"]);
    expect(cols[1]!.title).toBe("mean_estimate · number");
    const glyphs = cols.map((node) => node.children[0]!.html);
    // The text column keeps the "T"; the numeric ones do not.
    expect(glyphs[0]).toContain('points="4 7 4 4 20 4 20 7"');
    expect(glyphs[1]).not.toContain('points="4 7 4 4 20 4 20 7"');
    expect(glyphs[1]).toBe(glyphs[2]);
  });

  it("types the columns of a prefix from its whole rows only", async () => {
    // Past the 256 KiB tile budget: the tile says "Partial preview" and still types.
    body = "sample,rin\n" + "S1,7.9\n".repeat(50_000);
    const tile = tileThumb({ id: "big", filename: "rin.csv", content_type: "text/csv", version_id: "v1", size_bytes: body.length });
    await settle();
    const cols = walk(tile as unknown as Node).filter((node) => node.className.startsWith("col"));
    expect(cols.map((node) => node.className)).toEqual(["col col-text", "col col-number"]);
  });

  // The names and the types came from two readings of the file and were paired
  // by position: the one of a large file left out a blank name, and the types
  // were split at a delimiter guessed without the file's declared type.
  const tableTile = async (id: string, text: string, filename: string, content_type: string) => {
    body = text;
    const tile = tileThumb({ id, filename, content_type, version_id: "v1", size_bytes: text.length });
    await settle();
    return tile;
  };

  it.each([
    ["de.csv", "text/csv", ","],
    ["de.txt", "text/tsv", "\t"],
  ])("gives each column of %s its own type, however large the file", async (filename, type, sep) => {
    // `df.to_csv()` leaves the name of the index blank.
    const table = (rows: number) => ",gene,log2FC\n0,TP53,-1.25\n".replace(/,/g, sep) + `1,MYC,0.5\n`.replace(/,/g, sep).repeat(rows);
    const small = await tableTile("small", table(2), filename, type);
    const large = await tableTile("large", table(30_000), filename, type);
    expect([partial(small), partial(large)]).toEqual([false, true]);
    expect(columns(small)).toEqual([["", "number", " · number"], ["gene", "text", "gene · text"], ["log2FC", "number", "log2FC · number"]]);
    expect(columns(large)).toEqual(columns(small));
  });

  it.each([2, 40_000])("splits names and types at the delimiter the file's type declares (%i rows)", async (rows) => {
    const tile = await tableTile("export", "a;b;c,d\n" + "1;2;7.5,x\n".repeat(rows), "export", "text/csv");
    expect(partial(tile)).toBe(rows > 2);
    expect(columns(tile)).toEqual([["a;b;c", "text", "a;b;c · text"], ["d", "text", "d · text"]]);
  });

  it.each([
    ["a name in brackets", "[Na+]\t[Cl-]\tconc\n", "140\t103\t7.4\n", [["[Na+]", "number"], ["[Cl-]", "number"], ["conc", "number"]]],
    ["a number in brackets", "[18F]FDG\tSUV\n", "7.1\t2.5\n", [["[18F]FDG", "number"], ["SUV", "number"]]],
    ["a list in a name", 'group ("low, mid, high")\tn\n', "A\t3\n", [['group ("low, mid, high")', "text"], ["n", "number"]]],
  ])("reads a tab-separated table saved as text/tsv with %s", async (_form, head, line, expected) => {
    for (const rows of [2, 70_000]) {
      const tile = await tableTile("tsv" + rows, head + line.repeat(rows), "ions.txt", "text/tsv");
      expect(partial(tile)).toBe(rows > 2);
      expect(columns(tile)).toEqual(expected.map(([name, type]) => [name, type, `${name} · ${type}`]));
    }
  });

  it("draws the card of a large sheet with thousands of empty columns at once", async () => {
    const line = (cells: string) => cells + ",".repeat(16_381) + "\n";
    const text = line("id,name,value") + line("1,s1,0.5").repeat(18);
    const started = performance.now();
    const tile = await tableTile("sheet", text, "sheet.csv", "text/csv");
    expect(performance.now() - started).toBeLessThan(2_000);
    expect(partial(tile)).toBe(true);
    expect(columns(tile).map(([name, type]) => [name, type])).toEqual([["id", "number"], ["name", "text"], ["value", "number"]]);
  });

  it("types a column by its place in the file when its name is a number", async () => {
    const tile = await tableTile("years", "gene\t2024\nTP53\t7.5\n", "years.txt", "text/tsv");
    expect(columns(tile)).toEqual([["gene", "text", "gene · text"], ["2024", "number", "2024 · number"]]);
  });

  it("names, without a type, the columns of a header longer than what is read", async () => {
    const samples = Array.from({ length: 40_000 }, (_, i) => "sample" + i);
    const tile = await tableTile("wide", ["gene", ...samples].join(",") + "\n" + "TP53" + ",1".repeat(40_000) + "\n", "wide.csv", "text/csv");
    expect(partial(tile)).toBe(true);
    expect(columns(tile)).toEqual([["gene", "", ""], ["sample0", "", ""], ["sample1", "", ""]]);
  });

  it("names, without a type, the columns above a first row longer than what is read", async () => {
    const tile = await tableTile("long", "id,note\n1," + "x".repeat(300_000) + "\n", "long.csv", "text/csv");
    expect(partial(tile)).toBe(true);
    expect(columns(tile)).toEqual([["id", "", ""], ["note", "", ""]]);
  });

  // The beginning of a large JSON file was split as a CSV: `[{dose:5` stood for a column.
  const record = (i: number) => ({ dose: 5 * i, response: 0.1, note: 'bracket "]" or }' });
  const names = [["dose", "number", "dose · number"], ["response", "number", "response · number"], ["note", "text", "note · text"]];
  it.each<[string, (records: object[]) => string, string[][]]>([
    ["a list of records", (records) => JSON.stringify(records), names],
    ["records under a key", (records) => JSON.stringify({ unit: "mg", rows: records }, null, 2), names],
    ["a list of lists", (records) => JSON.stringify(records.map(Object.values)), names.map(([, type], i) => [String(i), type!, `${i} · ${type}`])],
  ])("names the columns of a large JSON file as those of a small one: %s", async (_form, write, expected) => {
    const document = (count: number) => write(Array.from({ length: count }, (_v, i) => record(i)));
    const small = await tableTile("small", document(3), "assay.json", "application/json");
    const large = await tableTile("large", document(20_000), "assay.json", "application/json");
    expect([partial(small), partial(large)]).toEqual([false, true]);
    expect(columns(small)).toEqual(expected);
    expect(columns(large)).toEqual(expected);
  });

  it.each([
    ["one record longer than what is read", JSON.stringify([{ id: 1, sequence: "ACGT".repeat(80_000) }])],
    ["an object that is no table", JSON.stringify(Object.fromEntries(Array.from({ length: 30_000 }, (_v, i) => ["key" + i, { value: i }])))],
    ["one object a line", '{"dose": 5, "response": 0.1}\n'.repeat(20_000)],
    ["a value JSON does not have", "[" + '{"dose": NaN, "response": 0.1}, '.repeat(20_000) + "{}]"],
  ])("names no column where a large JSON file gives none: %s", async (_form, text) => {
    const tile = await tableTile("large", text, "assay.json", "application/json");
    expect(partial(tile)).toBe(true);
    expect(columns(tile)).toEqual([]);
  });
});
