import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { stream } from "../stores/stream";
import { settleLiveCellCard, settleRunningCards } from "../features/messages/cardState";
import { messages, setupTranscript, streamCell, teardownTranscript } from "../features/messages/fakeDom.testkit";
import type { LiveStream } from "../features/messages/stream";
import { finishStoppedStream } from "../features/messages/stopped";
import { fc } from "./fc";

/** How a Cell's error reads to the card: a real failure, a refusal, or the user's Stop. */
const ERRORS = {
  failed: "Traceback (most recent call last):\n  File \"<cell 2>\", line 1\nZeroDivisionError: division by zero",
  declinedByYou: "RuntimeError: bash: Permission denied: denied by user; command was not executed",
  declinedByRule: "RuntimeError: host.fetch error: Permission denied: Blocked by rule: no network",
  stoppedWhileAsking: "RuntimeError: bash: Permission denied: turn cancelled; command was not executed",
} as const;

type Outcome = { cell: number; status: string | undefined; error: keyof typeof ERRORS | undefined };
type Op = { op: "outcome"; outcome: Outcome } | { op: "stop" } | { op: "turnEnd" };

const outcomeArb: fc.Arbitrary<Outcome> = fc.record({
  // Cells 1..4 exist; 0 and 9 name cells that do not.
  cell: fc.integer({ min: 0, max: 9 }).map((n) => (n > 4 && n < 9 ? (n % 4) + 1 : n)),
  status: fc.constantFrom("ok", "error", "interrupted", "error", undefined, "weird"),
  error: fc.constantFrom(undefined, "failed", "declinedByYou", "declinedByRule", "stoppedWhileAsking"),
});
const opArb: fc.Arbitrary<Op> = fc.oneof(
  { weight: 8, arbitrary: outcomeArb.map((outcome) => ({ op: "outcome" as const, outcome })) },
  { weight: 1, arbitrary: fc.constant({ op: "stop" as const }) },
  { weight: 1, arbitrary: fc.constant({ op: "turnEnd" as const }) },
);

/** What one outcome means for a card still running, by the cell's own status and error. */
function meaning(o: Outcome): string | null {
  const status = o.status || (o.error ? "error" : "ok");
  if (status === "ok") return "ok";
  if (status === "interrupted") return "stopped";
  if (status !== "error") return null;
  if (o.error === "stoppedWhileAsking") return "stopped";
  if (o.error === "declinedByYou" || o.error === "declinedByRule") return "declined";
  return "failed";
}

/** The glyph each state is drawn with. */
const GLYPH: Record<string, string> = {
  running: "loader",
  ok: "check",
  failed: "x",
  stopped: "stop",
  declined: "lock",
  ended: "circle-dot",
};

const card = (id: string): HTMLElement =>
  (Array.from(messages().querySelectorAll(".activity")) as HTMLElement[]).find((node) => node.dataset.cellId === id)!;

describe("a live Cell card's state", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-06T10:00:00Z"));
  });

  afterEach(() => {
    teardownTranscript();
    vi.useRealTimers();
  });

  // Rule: a Cell card leaves "running" once, for the first word on how that
  // cell ended -- its own outcome (an error is failed, a refused Host call is
  // declined, an interruption or a Stop is stopped, ok is ok), the user's
  // Stop, or the turn's end -- and never changes again; an outcome naming
  // another cell never touches it, and nothing but an ok outcome paints it
  // as a success.
  // Generalises: 0482020e4, 63bbff66b, 3f13dbaaf
  it("settles once, by the first word on how its own cell ended", async () => {
    await fc.assert(
      fc.asyncProperty(fc.integer({ min: 1, max: 4 }), fc.array(opArb, { maxLength: 14 }), async (cells, ops) => {
        teardownTranscript();
        await setupTranscript();
        vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
        for (let i = 1; i <= cells; i += 1) streamCell(`c-${i}`, i, `Running analysis · cell ${i}`, `x = ${i}`, `line ${i}\n`);
        const expected = new Map<number, string>();
        for (let i = 1; i <= cells; i += 1) expected.set(i, "running");
        let stopped = false;
        for (const op of ops) {
          if (op.op === "outcome") {
            const { cell, status, error } = op.outcome;
            settleLiveCellCard({
              type: "notebook_cell_finished",
              producing_cell_id: `c-${cell}`,
              cell_index: cell,
              ...(status === undefined ? {} : { status }),
              ...(error === undefined ? {} : { error: ERRORS[error] }),
            });
            const now = expected.get(cell);
            const next = meaning(op.outcome);
            if (now === "running" && next) expected.set(cell, next);
          } else if (op.op === "stop") {
            finishStoppedStream(stream.value as LiveStream, {});
            // The Stop settles the card the stream is writing into, once.
            if (!stopped && expected.get(cells) === "running") expected.set(cells, "stopped");
            stopped = true;
          } else {
            settleRunningCards();
            for (const [i, state] of expected) if (state === "running") expected.set(i, "ended");
          }
          for (let i = 1; i <= cells; i += 1) {
            const el = card(`c-${i}`);
            expect(el.dataset.state, `cell ${i} after ${JSON.stringify(op)}`).toBe(expected.get(i));
            expect(el.classList.contains("ok")).toBe(expected.get(i) === "ok");
            expect(el.classList.contains("running")).toBe(expected.get(i) === "running");
            // The glyph says the same: a success check only for a cell that succeeded.
            const glyph = el.querySelector(".ic") as HTMLElement | null;
            expect(glyph).not.toBeNull();
            expect(glyph!.getAttribute("data-icon")).toBe(GLYPH[expected.get(i)!]);
          }
        }
      }),
    );
  });
});
