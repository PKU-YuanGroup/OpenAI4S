/**
 * R1-UIB-14: H-39's "Wrote" row was added under each cell of Notebook ->
 * Executed code only; the provenance view's Execution Log tab showed the same
 * cell without the files it wrote. Both the open session's log and another
 * session's (H-96) now carry the row, from the same record.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { dockArtifact } from "../../stores/artifacts";
import { cells } from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { provMode, provSub } from "../../stores/ui";
import type { ArtifactRow } from "../artifacts/types";
import { FakeDoc } from "../messages/fakeDom.testkit";
import type { NotebookCell } from "../notebook/types";
import { setExecutionFetch } from "./api";
import { renderProvenanceInto } from "./provenance";

vi.mock("../artifacts/ui", () => ({
  addOpenTab: vi.fn(),
  setActiveTab: vi.fn(),
  dockOpen: vi.fn(),
  applyArtifactDeepLink: vi.fn(async () => undefined),
}));
vi.mock("../notebook/Notebook", () => ({
  renderNotebook: vi.fn(),
  cellNode: vi.fn(() => {
    const node = document.createElement("div");
    node.className = "notebook-cell";
    return node;
  }),
}));
vi.mock("../sessions/messages", () => ({ fetchRecentMessages: vi.fn() }));

const cell = {
  producing_cell_id: "c-1",
  cell_index: 1,
  source: "df.to_csv('summary.csv')",
  status: "ok",
  files_written: ["summary.csv", "notes.txt"],
  output_artifacts: [{ filename: "summary.csv", artifact_id: "a-1", version_id: "v-1", url: "/x" }],
};
const printed = { producing_cell_id: "c-2", cell_index: 2, source: "print(1)", status: "ok", stdout: "1\n" };
const settle = async () => {
  for (let i = 0; i < 4; i++) await new Promise((resolve) => setTimeout(resolve, 0));
};

function view(art: ArtifactRow): HTMLElement {
  dockArtifact.value = art;
  provMode.value = true;
  provSub.value = "exec";
  const root = document.createElement("div");
  renderProvenanceInto(root, art);
  return root;
}
const wroteRows = (root: HTMLElement) =>
  Array.from(root.querySelectorAll(".notebook-cell")).map((node) =>
    Array.from(node.querySelectorAll(".nb-exec-wrote-file")).map((n) => n.textContent),
  );

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  vi.stubGlobal("document", new FakeDoc());
});
afterEach(() => {
  setExecutionFetch(null);
  vi.unstubAllGlobals();
  resetStoreFields();
});

describe("the Execution Log tab lists the files each cell wrote (R1-UIB-14)", () => {
  it("in the open session", () => {
    currentId.value = "f-1";
    cells.value = [cell, printed] as NotebookCell[];
    const root = view({ id: "a-1", filename: "summary.csv", version_id: "v-1", root_frame_id: "f-1" });
    expect(wroteRows(root)).toEqual([["summary.csv", "notes.txt"], []]);
  });

  it("in another session's log (H-96)", async () => {
    currentId.value = "f-open";
    setExecutionFetch(async () => new Response(JSON.stringify({ entries: [cell, printed] }), { status: 200 }));
    const root = view({ id: "a-1", filename: "summary.csv", version_id: "v-1", root_frame_id: "f-source", project_id: "p" });
    await settle();
    expect(wroteRows(root)).toEqual([["summary.csv", "notes.txt"], []]);
  });
});
