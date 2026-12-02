/**
 * H-31: while a turn runs, its steps group and fold as they do after it ends;
 * only the newest step is in view, and the model's one-line narration shares
 * its step's row. A 20-cell run no longer takes six screens.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { turnDone } from "../send/turn";
import { settleLiveCellCard } from "./cardState";
import { chunk, messages, onEvent, setupTranscript, streamCell, teardownTranscript } from "./fakeDom.testkit";
import { interleaveHistory, renderStored, scheduleFramedRender, type HistoryItem } from "./list";

const turn = (): HTMLElement => messages().querySelector(".msg.assistant") as HTMLElement;

/** What the reader sees in the turn, one entry per visible child. */
function inView(): string[] {
  return (Array.from(turn().children) as HTMLElement[])
    .filter((node) => {
      const cls = node.classList;
      if (cls.contains("tp-hidden") || cls.contains("sg-hidden") || cls.contains("said")) return false;
      return !(cls.contains("md") && !(node.textContent || "").trim());
    })
    .map((node) => {
      const cls = node.classList;
      if (cls.contains("turn-process-head")) return "process(" + node.getAttribute("aria-expanded") + ")";
      if (cls.contains("step-group-head")) return "group(" + node.getAttribute("aria-expanded") + ")";
      if (cls.contains("activity")) return "cell " + node.dataset.cellId;
      if (cls.contains("step")) return "step " + node.className.split(" ")[1];
      if (cls.contains("md")) return "md :: " + (node.textContent || "").trim();
      return node.className;
    });
}

function narratedCell(n: number): void {
  onEvent(chunk(`A${n} printed ${n * 2} ticks as expected; on to the next.\n\n`));
  streamCell(`c-${n}`, n, `Run A${n}`, `run(${n})`, `tick ${n}\n`);
  settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: `c-${n}`, cell_index: n, status: "ok", stdout: `tick ${n}\n` });
}

function at(seconds: number): string {
  return new Date(Date.UTC(2026, 10, 18, 0, 0, seconds)).toISOString();
}

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  renderStored({ role: "user", content: "Run A1 to A6", message_id: "m-1" });
  onEvent({ type: "text_reset", root_frame_id: "f-1" });
});

afterEach(() => {
  teardownTranscript();
});

describe("a running turn's steps (H-31)", () => {
  it("fold under one group with only the newest step in view, each narration on its step's row", () => {
    for (let n = 1; n <= 6; n += 1) narratedCell(n);
    expect(inView()).toEqual(["process(true)", "group(false)", "cell c-6"]);
    expect(turn().querySelector(".step-group-head")?.textContent).toContain("6 cells");
    // The sentence is the newest card's first line, not a block of its own.
    const newest = turn().querySelector(".activity:last-of-type") as HTMLElement;
    const cards = Array.from(turn().querySelectorAll(":scope > .activity")) as HTMLElement[];
    const last = cards[cards.length - 1] as HTMLElement;
    expect(newest || last).toBeTruthy();
    expect(last.querySelector(".card-said")?.textContent).toBe("A6 printed 12 ticks as expected; on to the next.");
    expect(turn().querySelectorAll(":scope > .md.said")).toHaveLength(6);
    // The next cell starts: it is the one in view, its predecessor folds.
    onEvent(chunk("A7 next.\n\n"));
    streamCell("c-7", 7, "Run A7", "run(7)", "");
    expect(inView()).toEqual(["process(true)", "group(false)", "cell c-7"]);
  });

  it("folds the newest step with its group once the turn ends with an answer", () => {
    for (let n = 1; n <= 4; n += 1) narratedCell(n);
    onEvent(chunk("All four runs agree: the rate is 0.42 per hour, within the expected range for this strain.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const process = turn().querySelector(".turn-process-head") as HTMLElement & { onclick: () => void };
    expect(process.getAttribute("aria-expanded")).toBe("false");
    process.onclick();
    expect(inView()).toEqual([
      "process(true)",
      "group(false)",
      "md :: All four runs agree: the rate is 0.42 per hour, within the expected range for this strain.",
      "msg-actions",
    ]);
  });

  it("keeps the model's longer analysis as prose, which ends a group", () => {
    narratedCell(1);
    narratedCell(2);
    onEvent(
      chunk(
        "The ticks drift. A longer look: the drift grows with temperature, about 3 ticks per degree above 30 °C, so the later runs need a correction before they can be compared with A1 and A2.\n\n",
      ),
    );
    streamCell("c-3", 3, "Correct", "correct()", "ok\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-3", cell_index: 3, status: "ok", stdout: "ok\n" });
    const prose = (Array.from(turn().querySelectorAll(":scope > .md")) as HTMLElement[]).filter(
      (md) => (md.textContent || "").includes("A longer look"),
    );
    expect(prose).toHaveLength(1);
    expect(prose[0]?.classList.contains("said")).toBe(false);
    expect(turn().querySelector(".step-group-head")).toBeNull();
  });

  it("draws no step row for a memory change, so it joins no group and takes no narration", () => {
    narratedCell(1);
    onEvent(chunk("Noting the strain.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "m-1", kind: "memory", title: "Remembered", status: "done" });
    narratedCell(2);
    narratedCell(3);
    // H-51: a memory change is the line under the answer, drawn from its
    // update; the running process has no row for it to group or caption.
    expect(turn().querySelector(".step-memory")).toBeNull();
    expect(turn().querySelector(".card-said")?.textContent || "").not.toContain("Remembered");
    const cells = Array.from(turn().querySelectorAll(":scope > .activity")) as HTMLElement[];
    expect(cells.map((card) => card.dataset.cellId)).toEqual(["c-1", "c-2", "c-3"]);
  });

  it("reads the same on a reopened turn", async () => {
    const items: HistoryItem[] = interleaveHistory(
      [
        { role: "user", content: "Run A1 to A3", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "A1 first.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: "A2 next.", message_id: "m-3", created_at: at(3) },
        { role: "assistant", content: "A3 last.", message_id: "m-4", created_at: at(5) },
      ],
      [],
      [],
      [1, 2, 3].map((n) => ({
        producing_cell_id: `c-${n}`, cell_index: n, origin: "agent", title: `Run A${n}`, source: `run(${n})`,
        stdout: `tick ${n}\n`, status: "ok", started_at: Date.parse(at(n * 2)), finished_at: Date.parse(at(n * 2)) + 100,
      })),
    );
    messages().replaceChildren();
    await new Promise<void>((resolve) => scheduleFramedRender(items, { host: messages(), openTail: true, onDone: resolve }));
    expect(inView()).toEqual(["process(true)", "group(false)", "cell c-3"]);
    expect(turn().querySelectorAll(":scope > .md.said")).toHaveLength(3);
    expect(turn().querySelector(":scope > .activity .card-said")?.textContent).toBe("A1 first.");
  });
});
