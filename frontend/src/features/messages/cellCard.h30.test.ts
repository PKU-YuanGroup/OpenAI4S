/**
 * H-30: a cell card's head ends with an output digest -- its last printed line,
 * or its exception when it failed -- not "20 output lines" alone.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { settleLiveCellCard } from "./cardState";
import { renderStoredCell } from "./cellCard";
import { messages, setupTranscript, streamCell, teardownTranscript } from "./fakeDom.testkit";

const card = (id: string): HTMLElement =>
  (Array.from(messages().querySelectorAll(".activity")) as HTMLElement[]).find(
    (node) => node.dataset.cellId === id,
  ) as HTMLElement;
const digest = (id: string): HTMLElement | null => card(id)?.querySelector(".a-head .a-digest") as HTMLElement | null;
const headParts = (id: string): string[] =>
  (Array.from(card(id).querySelector(".a-head")?.children || []) as HTMLElement[]).map((kid) => kid.className);

const OUTPUT = "Fitting 4PL to 12 wells\n\nEC50 = 3.2 nM, R² = 0.987\n";
const TRACE = [
  "Traceback (most recent call last):",
  '  File "<kernel:4>", line 2, in <module>',
  "    ratio = total / 0",
  "ZeroDivisionError: division by zero",
].join("\n");

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
});

afterEach(() => {
  teardownTranscript();
});

describe("a cell card's output digest (H-30)", () => {
  it("ends a finished card's head with its last printed line, after the line count", () => {
    streamCell("c-1", 1, "Fit the dose-response curve", "fit()", OUTPUT);
    expect(digest("c-1")).toBeNull();
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok", stdout: OUTPUT });
    expect(digest("c-1")?.textContent).toBe("EC50 = 3.2 nM, R² = 0.987");
    const parts = headParts("c-1");
    expect(parts.indexOf("a-digest")).toBe(parts.indexOf("meta") + 1);
  });

  it("names the exception when the cell failed, Python and R alike", () => {
    streamCell("c-2", 2, "Normalise", "ratio = total / 0", "", TRACE);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "error", error: TRACE });
    expect(digest("c-2")?.textContent).toBe("ZeroDivisionError: division by zero");
    streamCell("c-3", 3, "Check", 'stop("intended stop")', "", "Error: intended stop");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-3", cell_index: 3, status: "error", error: "Error: intended stop" });
    expect(digest("c-3")?.textContent).toBe("Error: intended stop");
  });

  it("cuts a long line to about 60 characters and keeps the whole line as its title", () => {
    const line = "Wrote summary table with columns " + "sample, gene, ct_mean, ct_sd, ".repeat(6);
    streamCell("c-4", 4, "Summarise", "summarise()", line + "\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-4", cell_index: 4, status: "ok", stdout: line + "\n" });
    const shown = digest("c-4")?.textContent || "";
    expect(Array.from(shown).length).toBeLessThanOrEqual(60);
    expect(shown.endsWith("…")).toBe(true);
    expect(digest("c-4")?.title).toBe(line.trim());
  });

  it("gives a stopped or declined cell none, and a cell that printed nothing none", () => {
    streamCell("c-5", 5, "Long loop", "loop()", "tick 1\n");
    settleLiveCellCard({
      type: "notebook_cell_finished",
      producing_cell_id: "c-5",
      cell_index: 5,
      status: "interrupted",
      stdout: "tick 1\n",
      error: "KeyboardInterrupt",
    });
    expect(digest("c-5")).toBeNull();
    streamCell("c-6", 6, "Save", "save()", "");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-6", cell_index: 6, status: "ok", stdout: "" });
    expect(digest("c-6")).toBeNull();
  });

  it("reads the same on a reopened turn, from the execution-log record", () => {
    renderStoredCell(
      {
        producing_cell_id: "c-7",
        cell_index: 7,
        origin: "agent",
        title: "Fit the dose-response curve",
        source: "fit()",
        stdout: OUTPUT,
        status: "ok",
        started_at: 1_000,
        finished_at: 4_000,
      },
      messages(),
    );
    expect(digest("c-7")?.textContent).toBe("EC50 = 3.2 nM, R² = 0.987");
    renderStoredCell(
      { producing_cell_id: "c-8", cell_index: 8, origin: "agent", source: "x", error: TRACE, status: "error", started_at: 5_000 },
      messages(),
    );
    expect(digest("c-8")?.textContent).toBe("ZeroDivisionError: division by zero");
  });

  it("has no leading dot when nothing stands before it on the head", () => {
    // A one-line cell has no line count: its empty meta is directly before the digest.
    streamCell("c-9", 9, "Mean", "mean()", "mean ticks 4.0\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-9", cell_index: 9, status: "ok", stdout: "mean ticks 4.0\n" });
    const parts = headParts("c-9");
    expect(parts.indexOf("a-digest")).toBe(parts.indexOf("meta") + 1);
    expect(card("c-9").querySelector(".a-head .meta")?.textContent).toBe("");
    // The separator is CSS (`::before`), so the browser drops it after an
    // empty meta, for the digest and for the "· 2 artifacts" badge (H-25).
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "messages.css"), "utf8").replace(/\s+/g, " ");
    for (const badge of ["a-digest", "a-artifacts"]) {
      const selector = `.activity .a-head .meta:empty + .${badge}::before`;
      const at = css.indexOf(selector);
      expect(at, selector).toBeGreaterThan(-1);
      expect(css.slice(at, css.indexOf("}", at))).toContain("content: none");
    }
  });

  it("takes a line of its own under the title on a phone, so the title is not squeezed out", () => {
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "messages.css"), "utf8").replace(/\s+/g, " ");
    const at = css.lastIndexOf("@media (max-width: 560px) { .activity .a-head:has(> .a-digest)");
    expect(at).toBeGreaterThan(-1);
    const phone = css.slice(at, css.indexOf("} }", at) + 3);
    expect(phone).toContain("flex-wrap: wrap");
    const digestRule = phone.slice(phone.indexOf(".activity .a-head .a-digest {"));
    expect(digestRule).toContain("flex-basis: 100%");
    // After the chevron (`order: 1` in style.css), which stays on the title's line.
    expect(digestRule).toContain("order: 2");
  });
});
