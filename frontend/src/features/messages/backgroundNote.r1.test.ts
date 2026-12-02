/**
 * Round-1 review (lane UIA): a background job's end note sits in the same
 * place live and after a reopen (R1-UIA-9).
 *
 * Live, the note was appended after the whole conversation: below the turn's
 * answer, its Reviewer and its action row, outside the turn. Reopened, it was
 * put inside the turn with no prose block of its own, so the answer that the
 * model wrote after the job ended was drawn above it. The stored rows put the
 * note first. Each case below renders one event sequence live, then the rows
 * that sequence stores through the history paint, and compares the two.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { turnDone } from "../send/turn";
import { appendBackgroundNote } from "./backgroundNote";
import { settleLiveCellCard } from "./cardState";
import { chunk, messages, onEvent, setupTranscript, streamCell, teardownTranscript } from "./fakeDom.testkit";
import { interleaveHistory, renderStored, scheduleFramedRender, type HistoryItem, type StoredMessage } from "./list";
import type { StoredCell } from "./cellCard";

const RECORD = { exec_id: "exec-1", state: "completed", duration_ms: 5_000, last_line: "bg-done" };

function at(seconds: number): string {
  return new Date(Date.UTC(2026, 11, 2, 0, 0, seconds)).toISOString();
}

/** The transcript, one entry per top-level row; a turn lists what it holds, in order. */
function shape(): string[] {
  return (Array.from(messages().children) as HTMLElement[]).map((row) => {
    if (row.classList.contains("bg-exec-note")) return "note";
    if (!row.classList.contains("assistant")) return row.className;
    const kids = (Array.from(row.children) as HTMLElement[]).map((kid) => {
      const cls = kid.classList;
      if (cls.contains("turn-process-head")) return "process :: " + (kid.querySelector(".tp-what")?.textContent || "");
      if (cls.contains("activity")) return "cell " + kid.dataset.cellId;
      if (cls.contains("bg-exec-note")) return "note";
      if (cls.contains("msg-actions")) return "actions";
      if (cls.contains("msg-stopped")) return "stopped";
      if (cls.contains("md")) return "md :: " + (kid.textContent || "").trim();
      return kid.className;
    });
    return "turn: " + kids.join(" | ");
  });
}

function liveCell(): void {
  streamCell("c-1", 1, "Start the job", "host.exec_background(job)", "EXEC_ID=exec-1\n");
  settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok", stdout: "EXEC_ID=exec-1\n" });
}

const cell: StoredCell = {
  producing_cell_id: "c-1",
  cell_index: 1,
  origin: "agent",
  title: "Start the job",
  source: "host.exec_background(job)",
  stdout: "EXEC_ID=exec-1\n",
  status: "ok",
  started_at: Date.parse(at(1)),
  finished_at: Date.parse(at(1)) + 100,
};

const note = (seconds: number): StoredMessage => ({
  role: "assistant",
  content: "[Background job ended] exec-1 completed after 5 s",
  message_id: "m-note",
  created_at: at(seconds),
  background_exec: RECORD,
});

/** R1-UIA-10: the job's own Notebook row (TEAM-11), stored when it ended. */
const jobRow = (start: number, end: number): StoredCell => ({
  producing_cell_id: "exec-1",
  kernel_id: "python — background",
  cell_index: 2,
  origin: "agent",
  source: "time.sleep(5)",
  stdout: "bg-done\n",
  status: "ok",
  started_at: Date.parse(at(start)),
  finished_at: Date.parse(at(end)),
});

async function reopen(msgs: StoredMessage[], cells: StoredCell[] = [cell]): Promise<string[]> {
  messages().replaceChildren();
  const items: HistoryItem[] = interleaveHistory(msgs, [], [], cells);
  await new Promise<void>((resolve) => scheduleFramedRender(items, { host: messages(), openTail: false, onDone: resolve }));
  return shape();
}

beforeEach(async () => {
  await setupTranscript();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  renderStored({ role: "user", content: "Run it in the background", message_id: "m-1" });
  onEvent({ type: "text_reset", root_frame_id: "f-1" });
});

afterEach(() => {
  teardownTranscript();
});

describe("a background job's end note, live and reopened (R1-UIA-9)", () => {
  it("a job that ends while the turn waits for it: the note sits where it ended, before the answer", async () => {
    liveCell();
    onEvent(chunk("Waiting for the job.\n"));
    appendBackgroundNote(RECORD);
    onEvent(chunk("The job printed bg-done.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = shape();
    expect(live).toEqual([
      "msg user",
      "turn: process :: Worked through 1 step: ran 1 cell | cell c-1 | md :: Waiting for the job. | note | md :: The job printed bg-done. | actions",
    ]);

    const reopened = await reopen([
      { role: "user", content: "Run it in the background", message_id: "m-1", created_at: at(0) },
      { role: "assistant", content: "Waiting for the job.", message_id: "m-2", created_at: at(2) },
      note(8),
      { role: "assistant", content: "The job printed bg-done.", message_id: "m-3", created_at: at(9) },
    ]);
    expect(reopened).toEqual(live);
  });

  it("a job that ends after the turn: the note joins that turn, above its action row", async () => {
    liveCell();
    onEvent(chunk("Started it; it runs on its own.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    appendBackgroundNote(RECORD);
    const live = shape();
    expect(live).toEqual([
      "msg user",
      "turn: process :: Worked through 1 step: ran 1 cell | cell c-1 | md :: Started it; it runs on its own. | note | actions",
    ]);

    const reopened = await reopen([
      { role: "user", content: "Run it in the background", message_id: "m-1", created_at: at(0) },
      { role: "assistant", content: "Started it; it runs on its own.", message_id: "m-2", created_at: at(2) },
      note(40),
    ]);
    expect(reopened).toEqual(live);
  });

  it("a job that ends after a stopped turn: the note is a row of its own, after the turn", async () => {
    liveCell();
    turnDone("cancelled", { type: "frame_update", status: "cancelled", cancelled: { reason: "user", request_id: "web-1" } });
    appendBackgroundNote(RECORD);
    const live = shape();
    expect(live[live.length - 1]).toBe("note");
    expect(live[1]).toContain("stopped");
    expect(live[1]).not.toContain("note");
  });

  it("the job's own Notebook row is no Cell card: a reopen still counts 1 cell (R1-UIA-10)", async () => {
    liveCell();
    onEvent(chunk("Started it; it runs on its own.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    appendBackgroundNote(RECORD);
    const live = shape();

    const msgs: StoredMessage[] = [
      { role: "user", content: "Run it in the background", message_id: "m-1", created_at: at(0) },
      { role: "assistant", content: "Started it; it runs on its own.", message_id: "m-2", created_at: at(2) },
      note(40),
    ];
    expect(await reopen(msgs, [cell, jobRow(3, 40)])).toEqual(live);
    // While the turn waits for it, too.
    messages().replaceChildren();
    renderStored({ role: "user", content: "Run it in the background", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    liveCell();
    onEvent(chunk("Waiting for the job.\n"));
    appendBackgroundNote({ ...RECORD, exec_id: "exec-2" });
    onEvent(chunk("The job printed bg-done.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const waited = shape();
    expect(waited[1]).toContain("ran 1 cell");
    const reopened = await reopen(
      [
        { role: "user", content: "Run it in the background", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "Waiting for the job.", message_id: "m-2", created_at: at(2) },
        { ...note(8), background_exec: { ...RECORD, exec_id: "exec-2" } },
        { role: "assistant", content: "The job printed bg-done.", message_id: "m-3", created_at: at(9) },
      ],
      [cell, { ...jobRow(3, 8), producing_cell_id: "exec-2" }],
    );
    expect(reopened).toEqual(waited);
  });

  it("never draws a second note for one job", () => {
    liveCell();
    appendBackgroundNote(RECORD);
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(appendBackgroundNote(RECORD)).toBeNull();
    expect(messages().querySelectorAll(".bg-exec-note")).toHaveLength(1);
  });
});
