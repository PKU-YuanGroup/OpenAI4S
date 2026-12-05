/**
 * R1-UIB-13: a Cell that wrote 1000 files listed all 1000 in the execution
 * log's "Wrote" row and in the provenance view's "wrote" row. Each shows its
 * first files (and every file an answer cited), then "+N more", which lists
 * the rest in place.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { FOLD_FIRST } from "../artifacts/fold";
import { FakeDoc } from "../messages/fakeDom.testkit";
import type { NotebookCell } from "../notebook/types";
import { provenanceT } from "./copy";
import { renderProvReview } from "./provenance";
import { buildWroteRow } from "./wrote";

vi.mock("../notebook/Notebook", () => ({ renderNotebook: vi.fn(), cellNode: vi.fn() }));
vi.mock("../sessions/messages", () => ({ fetchRecentMessages: vi.fn() }));
vi.mock("../artifacts/ui", () => ({
  addOpenTab: vi.fn(),
  setActiveTab: vi.fn(),
  dockOpen: vi.fn(),
  applyArtifactDeepLink: vi.fn(async () => undefined),
}));

const names = Array.from({ length: 1000 }, (_v, i) => `many/f${String(i).padStart(4, "0")}.csv`);
const click = (node: Element) => ((node as HTMLElement).onclick as unknown as () => void)();

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  vi.stubGlobal("document", new FakeDoc());
});
afterEach(() => {
  vi.unstubAllGlobals();
  resetStoreFields();
});

describe("the execution log's Wrote row folds past its first files (R1-UIB-13)", () => {
  // Every other file was saved as an artifact; f0700 is one an answer cited.
  const cell = {
    producing_cell_id: "c-1",
    cell_index: 1,
    files_written: names,
    output_artifacts: names
      .filter((_n, i) => i % 2 === 0)
      .map((filename, i) => ({ filename, artifact_id: "a-" + i * 2, version_id: "v-" + i * 2, url: "/x" })),
  } as unknown as NotebookCell;
  const files = (row: HTMLElement) => Array.from(row.querySelectorAll(".nb-exec-wrote-file")).map((n) => n.textContent);

  it("shows the first files and the cited one, then lists the rest on request", () => {
    artifactsSignal.value = [{ id: "a-700", cited: true }];
    const row = buildWroteRow(cell)!;
    const shown = files(row);
    expect(shown).toEqual([...names.slice(0, FOLD_FIRST), "many/f0700.csv"]);
    const more = row.querySelector(".nb-exec-wrote-more")!;
    expect(more.textContent).toBe("+987 more");
    // An unsaved file keeps its words (the lead owns them, server side).
    const unsaved = row.querySelector(".nb-exec-wrote-file.unsaved") as HTMLElement;
    expect(unsaved.title).toBe(provenanceT("wroteNotSaved", "many/f0001.csv"));
    click(more);
    expect(files(row)).toEqual(names);
    expect(row.querySelector(".nb-exec-wrote-more")).toBeNull();
    expect(row.querySelectorAll(".nb-exec-wrote-label")).toHaveLength(1);
  });

  it("keeps a short list whole", () => {
    const row = buildWroteRow({ ...cell, files_written: names.slice(0, FOLD_FIRST + 1) } as NotebookCell)!;
    expect(files(row)).toHaveLength(FOLD_FIRST + 1);
    expect(row.querySelector(".nb-exec-wrote-more")).toBeNull();
  });
});

describe("the provenance view's file rows fold past their first files (R1-UIB-13)", () => {
  it("shows the first files written, then lists the rest on request", () => {
    const root = document.createElement("div");
    renderProvReview(root, { id: "a", root_frame_id: "f" }, {
      interactions: [{ kind: "cell", cell_index: 1, files_written: names }],
      dependency_mappings: { inputs: [] },
    } as never);
    const pills = () => Array.from(root.querySelectorAll(".prov-pill")).map((n) => n.textContent);
    expect(pills()).toEqual([...names.slice(0, FOLD_FIRST), "+988 more"]);
    click(root.querySelector(".prov-pill-more")!);
    expect(pills()).toEqual(names);
  });
});
