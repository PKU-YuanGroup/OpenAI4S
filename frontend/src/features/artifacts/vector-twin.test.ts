import { describe, expect, it } from "vitest";

import { vectorTwinDownload, vectorTwinUrl } from "./vector-twin";

describe("G-101 vector twin download", () => {
  it("is offered only for a version that has a PDF twin", () => {
    expect(vectorTwinDownload("v1", null)).toBeNull();
    expect(vectorTwinDownload("v1", undefined)).toBeNull();
    expect(vectorTwinDownload("v1", { format: "svg" })).toBeNull();
    expect(vectorTwinDownload(null, { format: "pdf" })).toBeNull();
  });

  it("downloads the exact version's twin under the figure's own stem", () => {
    const target = vectorTwinDownload("v 1", { format: "pdf", size_bytes: 2048 }, "plots/figure_cell3_1_Growth.png");
    expect(target?.href).toBe("/api/v1/artifacts/versions/v%201/vector");
    expect(target?.href).toBe(vectorTwinUrl("v 1"));
    expect(target?.download).toBe("figure_cell3_1_Growth.pdf");
    expect(target?.title).toMatch(/PDF/);
    expect(target?.title).toMatch(/2/);
  });
});
