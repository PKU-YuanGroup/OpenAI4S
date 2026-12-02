import { describe, expect, it } from "vitest";
import { countKey, countText, filesT } from "./copy";
import { genomeCountText } from "./renderers";
import { sheetHiddenText, sheetShapeText } from "./sheet";
import { viewerT } from "./viewer-copy";

/**
 * R1-UIB-7: the viewers wrote "1 rows × 3 columns", "1 features · 1
 * chromosomes/sequences", "Ignored 1 invalid records", and printed some
 * counts bare ("20000 chromosomes/sequences"). Every count string in the
 * artifact viewers that can meet a 1 now has its singular, and every count is
 * written with the page's digit grouping.
 */

const one = (key: string, ...rest: unknown[]): string => filesT(countKey(key, 1), countText(1), ...rest);

const CASES: Array<[string, () => string, string]> = [
  // Two counts in one sentence: each one decides its own word.
  ["a one-row table", () => sheetShapeText({ rows: 1, columns: 3 }, 1, 3), "1 row × 3 columns"],
  ["a one-column table", () => sheetShapeText({ rows: 5, columns: 1 }, 5, 1), "5 rows × 1 column"],
  ["a one-cell table", () => sheetShapeText({ rows: 1, columns: 1 }, 1, 1), "1 row × 1 column"],
  ["a large table", () => sheetShapeText({ rows: 20000, columns: 2 }, 20000, 2), "20,000 rows × 2 columns"],
  ["one hidden row", () => sheetHiddenText({ rows: 6, columns: 3 }, 5, 3), "… 1 row not shown"],
  ["one hidden column", () => sheetHiddenText({ rows: 5, columns: 4 }, 5, 3), "… 1 column not shown"],
  ["rows and one column hidden", () => sheetHiddenText({ rows: 10, columns: 4 }, 5, 3), "… 5 rows and 1 column not shown"],
  ["one feature on one sequence", () => genomeCountText(1, 1), "1 feature · 1 chromosome/sequence"],
  ["features on one sequence", () => genomeCountText(2, 1), "2 features · 1 chromosome/sequence"],
  ["many sequences, grouped", () => genomeCountText(20000, 20000), "20,000 features · 20,000 chromosomes/sequences"],
  // One count.
  ["one invalid record", () => one("viewer.genome.invalid"), "Ignored 1 invalid record"],
  ["one collapsed residue", () => one("viewer.sequence.omitted"), "1 additional residue is collapsed to keep the viewer responsive."],
  ["one saved record", () => one("science.records.saved"), "This file contains 1 record."],
  ["a one-cell notebook", () => one("notebook.meta", "python"), "1 cell · language python"],
  ["one more cell not shown", () => one("notebook.cellsOmitted"), "1 more cell is not shown (limit 200)."],
  ["one more output not shown", () => one("notebook.outputsOmitted"), "1 more output in this cell is not shown (limit 20 per cell)."],
  ["show one more cell", () => one("notebook.showMore"), "Show more (1 more cell)"],
  [
    "a one-line text",
    () => filesT(countKey("viewer.text.lineOutOfRange", 1), "9", countText(1)),
    "There is no line 9: the text shown has 1 line.",
  ],
  ["a one-row sheet filtered", () => filesT(countKey("sheet.filtered", 1), countText(0), countText(1)), "0 of 1 row matches"],
  [
    "one Word image left out",
    () => viewerT(countKey("viewer.word.imagesOmitted", 1), countText(1)),
    "1 image is not shown (a linked picture, a chart or an unsupported image format).",
  ],
  // The plural stays as it was.
  ["three invalid records", () => filesT(countKey("viewer.genome.invalid", 3), countText(3)), "Ignored 3 invalid records"],
  ["two lines", () => filesT(countKey("viewer.text.lineOutOfRange", 2), "9", countText(2)), "There is no line 9: the text shown has 2 lines."],
];

describe("count wording in the artifact viewers (R1-UIB-7)", () => {
  it.each(CASES)("%s", (_name, render, expected) => {
    expect(render()).toBe(expected);
  });

  it("picks a key by which counts are one", () => {
    expect(countKey("k", 2)).toBe("k");
    expect(countKey("k", 0)).toBe("k");
    expect(countKey("k", 1)).toBe("k.1");
    expect(countKey("k", 1, 4)).toBe("k.1n");
    expect(countKey("k", 4, 1)).toBe("k.n1");
    expect(countKey("k", 1, 1)).toBe("k.11");
    expect(countText(1234567)).toBe("1,234,567");
  });
});
