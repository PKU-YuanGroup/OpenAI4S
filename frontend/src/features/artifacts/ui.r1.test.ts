import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { activeTab, openTabs } from "../../stores/ui";
import { FakeDoc } from "../messages/fakeDom.testkit";
import type { ArtifactRow } from "./types";
import { dockTabHints, renderDockTabs } from "./ui";

/**
 * R1-UIB-15: `run_a/results.csv` and `run_b/results.csv` opened as two tabs
 * both reading "results.csv" (H-95 kept the path for the tooltip only). A tab
 * whose file name another open tab shares now also shows the shortest end of
 * its folder that the other does not have; every other tab is unchanged.
 */
const tab = (filename: string, extra: Partial<ArtifactRow> = {}): ArtifactRow => ({
  id: "a-" + filename,
  filename,
  version_id: "v-" + filename.length,
  ...extra,
});

describe("dock tab hints for files of the same name (R1-UIB-15)", () => {
  it.each([
    { files: ["run_a/results.csv", "run_b/results.csv"], hints: ["run_a", "run_b"] },
    // The nearest folder is shared: the hint reaches back to where they differ.
    { files: ["x/same/stats.csv", "y/same/stats.csv"], hints: ["x/same", "y/same"] },
    { files: ["qc/plot.csv", "run_a/qc/plot.csv"], hints: ["qc", "run_a/qc"] },
    { files: ["results.csv", "run_a/results.csv"], hints: ["", "run_a"] },
    { files: ["a/b/c/r.csv", "a/x/c/r.csv", "z/r.csv"], hints: ["b/c", "x/c", "z"] },
    // No collision, or the same file twice (two versions): nothing added.
    { files: ["run_a/results.csv", "run_a/summary.md"], hints: ["", ""] },
    { files: ["run_a/results.csv", "run_a/results.csv"], hints: ["", ""] },
    { files: ["a\\results.csv", "b/results.csv"], hints: ["a", "b"] },
  ])("$files -> $hints", ({ files, hints }) => {
    expect(dockTabHints(files.map((f) => tab(f)))).toEqual(hints);
  });

  describe("in the tab strip", () => {
    beforeEach(() => {
      resetStoreFields();
      const doc = new FakeDoc();
      vi.stubGlobal("document", doc);
      const bar = doc.createElement("div");
      bar.id = "dock-tabs";
      doc.body.appendChild(bar);
    });
    afterEach(() => {
      vi.unstubAllGlobals();
      resetStoreFields();
    });

    it("shows the folder only on the colliding tabs, and names it to a screen reader", () => {
      openTabs.value = [tab("run_a/results.csv"), tab("run_b/results.csv"), tab("solo.csv")];
      activeTab.value = "notebook";
      renderDockTabs();
      const files = Array.from(document.querySelectorAll("#dock-tabs .dock-tab")).filter((n) =>
        /\.csv$/.test(String(n.querySelector(".t-name")?.textContent)),
      );
      expect(files.map((n) => [n.querySelector(".t-name")?.textContent, n.querySelector(".t-dir")?.textContent ?? null])).toEqual([
        ["results.csv", "run_a"],
        ["results.csv", "run_b"],
        ["solo.csv", null],
      ]);
      expect(files[0]!.getAttribute("aria-label")).toBe("results.csv — run_a");
      expect(files[2]!.getAttribute("aria-label")).toBeNull();
    });
  });
});
