import { describe, expect, it } from "vitest";

import { figureCheckSummary } from "./figureCheck";

describe("G-99 figure check line", () => {
  it("says nothing without a check", () => {
    expect(figureCheckSummary(undefined)).toBeNull();
    expect(figureCheckSummary("clean")).toBeNull();
  });

  it("reports a clean figure as clean", () => {
    const line = figureCheckSummary({ overlaps: [], overlap_count: 0, out_of_bounds: [], legend_over_data: [], clean: true });
    expect(line?.warn).toBe(false);
    expect(line?.text).toMatch(/clean|无问题/);
  });

  it("counts each kind of issue and lists the labels in the tooltip", () => {
    const line = figureCheckSummary({
      overlaps: [["label one", "label two"]],
      overlap_count: 3,
      out_of_bounds: ["edge"],
      legend_over_data: ["axes 1"],
      missing_cjk_font: true,
      rerender: true,
    });
    expect(line?.warn).toBe(true);
    expect(line?.text).toMatch(/3/);
    expect(line?.text.split(" · ")).toHaveLength(4);
    expect(line?.detail).toContain('"label one" / "label two"');
    expect(line?.detail).toContain('"edge"');
  });

  it("says when the re-render budget is spent", () => {
    const line = figureCheckSummary({ overlaps: [["a", "b"]], overlap_count: 1, rerender: false });
    expect(line?.text.split(" · ")).toHaveLength(2);
  });
});
