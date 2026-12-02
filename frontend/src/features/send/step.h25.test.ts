/**
 * H-25: one row per cell. A cell's artifact-capture ("Saving …") step merges
 * into the cell's own row as a "· 2 artifacts" suffix instead of a second row
 * with the same title, live and on reopen.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { settleLiveCellCard } from "../messages/cardState";
import { chunk, messages, onEvent, setupTranscript, streamCell, teardownTranscript } from "../messages/fakeDom.testkit";
import { interleaveHistory, scheduleFramedRender, type HistoryItem } from "../messages/list";

const SAVED = {
  artifacts: [
    { artifact_id: "a-1", version_id: "v-1", filename: "plate.csv", size_bytes: 120, content_type: "text/csv" },
    { artifact_id: "a-2", version_id: "v-2", filename: "layout.png", size_bytes: 900, content_type: "image/png" },
  ],
};

function turn(): HTMLElement {
  return messages().querySelector(".msg.assistant") as HTMLElement;
}
/** The turn's own rows: cards and steps directly in it. */
function rows(): string[] {
  return (Array.from(turn().children) as HTMLElement[])
    .filter((node) => node.classList.contains("activity") || node.classList.contains("step"))
    .map((node) => node.className.split(" ")[0] + " :: " + (node.querySelector(".a-head, .s-head")?.textContent || ""));
}
const cellHead = (): HTMLElement => turn().querySelector(".activity > .a-head") as HTMLElement;
const headParts = (): string[] => (Array.from(cellHead().children) as HTMLElement[]).map((kid) => kid.className);

function saveLive(status: "done" | "error", output: Record<string, unknown>, summary: string): void {
  onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "artifact", title: "Load the plate", status: "running" });
  onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status, summary, output });
}

function at(seconds: number): string {
  return new Date(Date.UTC(2026, 10, 18, 0, 0, seconds)).toISOString();
}

function paintHistory(items: HistoryItem[]): Promise<void> {
  return new Promise((resolve) => scheduleFramedRender(items, { host: messages(), openTail: false, onDone: resolve }));
}

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
});

afterEach(async () => {
  teardownTranscript();
  await setLang("en");
});

describe("a cell's Saving step (H-25)", () => {
  it("is a suffix on the cell's own row while the turn runs", () => {
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Loading the plate.\n\n"));
    streamCell("c-1", 1, "Load the plate", "load()", "96 wells\n");
    saveLive("done", SAVED, "2 artifacts");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok", stdout: "96 wells\n" });
    expect(rows()).toEqual(["activity :: Load the plate2 artifacts96 wells"]);
    expect(turn().querySelector(".activity > .a-saved > .step.step-artifact")).not.toBeNull();
    // After the line count, before the output digest.
    const parts = headParts();
    expect(parts.indexOf("a-artifacts")).toBe(parts.indexOf("meta") + 1);
    expect(parts.indexOf("a-digest")).toBe(parts.indexOf("a-artifacts") + 1);
    // The saved figure stays under the cell's head; the cell is not demoted.
    expect(turn().querySelector(".a-saved .s-thumbs figure")).not.toBeNull();
    expect(turn().querySelector(".activity")?.classList.contains("has-steps")).toBe(false);
  });

  it("reads the same on a reopened turn", async () => {
    await paintHistory(
      interleaveHistory(
        [
          { role: "user", content: "Load it", message_id: "m-1", created_at: at(0) },
          { role: "assistant", content: "Loading the plate.", message_id: "m-2", created_at: at(1) },
          { role: "assistant", content: "Loaded.", message_id: "m-3", created_at: at(5) },
        ],
        [{ step_id: "s-1", kind: "artifact", title: "Load the plate", status: "done", summary: "2 artifacts", output: SAVED, created_at: Date.parse(at(3)), seq: 0 }],
        [],
        [
          {
            producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Load the plate", source: "load()",
            stdout: "96 wells\n", status: "ok", started_at: Date.parse(at(2)), finished_at: Date.parse(at(2)) + 500,
          },
        ],
      ),
    );
    expect(rows()).toEqual(["activity :: Load the plate2 artifacts96 wells"]);
    expect(turn().querySelector(".activity")?.classList.contains("has-steps")).toBe(false);
  });

  it("stays its own row when the model wrote something after the cell", () => {
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    streamCell("c-1", 1, "Load the plate", "load()", "96 wells\n");
    onEvent(chunk("Now saving the layout separately.\n\n"));
    saveLive("done", SAVED, "2 artifacts");
    expect(turn().querySelector(".a-saved")).toBeNull();
    expect(rows().map((row) => row.split(" :: ")[0])).toEqual(["activity", "step"]);
  });

  it("keeps a failed capture's own head and claims no artifacts", () => {
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    streamCell("c-1", 1, "Load the plate", "load()", "96 wells\n");
    saveLive("error", { error: "disk full" }, "failed");
    expect(turn().querySelector(".activity > .a-saved > .step.err")).not.toBeNull();
    expect(cellHead().querySelector(".a-artifacts")).toBeNull();
  });
});
