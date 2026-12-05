import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { pruneThumbReads, tileColumnTypes, tileThumb } from "./thumbs";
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
    expect(tileColumnTypes(CSV, row, false, 6)).toEqual(["text", "number", "number", "number", "date", "boolean"]);
    const json: ArtifactRow = { id: "j", filename: "rows.json", content_type: "application/json" };
    expect(tileColumnTypes('[{"gene":"TP53","rin":7.9},{"gene":"BRCA1","rin":8.1}]', json, false)).toEqual([
      "text",
      "number",
    ]);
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
});
