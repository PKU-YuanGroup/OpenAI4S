/**
 * H-39: the execution log lists, under each cell, the files it wrote, each
 * opening its artifact.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { applyArtifactDeepLink, dockOpen } from "../artifacts/ui";
import { FakeDoc } from "../messages/fakeDom.testkit";
import { buildExecutedCodeView } from "./exec";
import type { ExecSourcesState } from "./types";

vi.mock("../notebook/Notebook", () => ({
  renderNotebook: vi.fn(),
  cellNode: vi.fn(() => document.createElement("div")),
}));

vi.mock("../artifacts/ui", () => ({
  dockOpen: vi.fn(),
  applyArtifactDeepLink: vi.fn(async () => undefined),
}));

const bound = (filename: string, n: number) => ({
  filename,
  artifact_id: "a-" + n,
  version_id: "v-" + n,
  url: "/api/artifacts/a-" + n + "/versions/v-" + n + "/content",
});

const WROTE = {
  producing_cell_id: "c-1",
  cell_index: 1,
  source: "df.to_csv('summary.csv'); fig.savefig('plot.png'); open('notes.txt','w')",
  status: "ok",
  files_written: ["summary.csv", "notes.txt"],
  figures: ["plot.png"],
  output_artifacts: [bound("summary.csv", 1), bound("plot.png", 2)],
};
const PRINTED = { producing_cell_id: "c-2", cell_index: 2, source: "print(1)", status: "ok", stdout: "1\n" };

function view(): HTMLElement {
  const st = {
    open: true,
    data: { frames: [{ frame_id: "f-1", depth: 0, counts: { cells: 2 } }] },
    selected: "f-1",
    cells: { "f-1": [WROTE, PRINTED] },
    loading: false,
    error: "",
    request: 1,
  } as unknown as ExecSourcesState;
  return buildExecutedCodeView(st);
}

const rows = (root: HTMLElement): HTMLElement[] => Array.from(root.querySelectorAll(".nb-exec-wrote")) as HTMLElement[];

beforeEach(async () => {
  await setLang("en");
  vi.stubGlobal("document", new FakeDoc());
  vi.mocked(dockOpen).mockClear();
  vi.mocked(applyArtifactDeepLink).mockClear();
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

describe("the execution log's written files (H-39)", () => {
  it("lists under a cell every file it wrote, figures included, and none under a cell that wrote nothing", () => {
    const root = view();
    const cells = Array.from(root.querySelectorAll(".nb-exec-cells > div")) as HTMLElement[];
    expect(cells).toHaveLength(2);
    const row = cells[0]?.querySelector(".nb-exec-wrote") as HTMLElement;
    expect(row.textContent).toBe("Wrote:summary.csv, notes.txt, plot.png");
    expect(cells[1]?.querySelector(".nb-exec-wrote")).toBeNull();
    expect(rows(root)).toHaveLength(1);
  });

  it("opens the exact artifact version a saved file was bound to", () => {
    const root = view();
    const buttons = Array.from(root.querySelectorAll("button.nb-exec-wrote-file")) as Array<HTMLElement & { onclick: () => void }>;
    expect(buttons.map((b) => b.textContent)).toEqual(["summary.csv", "plot.png"]);
    expect(buttons[0]?.getAttribute("aria-label")).toBe("Open summary.csv");
    buttons[1]?.onclick();
    expect(dockOpen).toHaveBeenCalledTimes(1);
    expect(applyArtifactDeepLink).toHaveBeenCalledWith({ artifactId: "a-2", versionId: "v-2" });
  });

  it("says a file with no artifact was not saved instead of linking nowhere", () => {
    const unsaved = view().querySelector(".nb-exec-wrote-file.unsaved") as HTMLElement;
    expect(unsaved.textContent).toBe("notes.txt");
    expect(unsaved.tagName).not.toBe("BUTTON");
    expect(unsaved.title).toBe("notes.txt was not saved as an artifact");
  });

  it("reads in the UI language", async () => {
    await setLang("zh");
    const row = rows(view())[0] as HTMLElement;
    expect(row.textContent).toBe("写出：summary.csv、notes.txt、plot.png");
  });
});
