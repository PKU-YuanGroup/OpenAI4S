import { afterEach, describe, expect, it, vi } from "vitest";

import { approvalPendingFor, questionPendingFor } from "../features/messages/approval";
import { chunk, messages, onEvent, setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { bindTurnStatus, resetTurnStatus } from "../features/messages/turnStatus";
import { _liveCell } from "../stores/notebook";
import { running } from "../stores/stream";
import { fc } from "./fc";

const part = (cls: string): string => messages().querySelector(".turn-status")?.querySelector(cls)?.textContent || "";
/** What a reader sees in the row: every part that is not hidden. */
function visibleText(): string {
  const row = messages().querySelector(".turn-status");
  if (!row) return "";
  return Array.from(row.children)
    .filter((kid) => !(kid as HTMLElement).hidden)
    .map((kid) => kid.textContent || "")
    .join(" ");
}

async function openSession(): Promise<void> {
  await setupTranscript();
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  vi.stubGlobal("hint", () => {});
  bindTurnStatus();
}

function closeSession(): void {
  resetTurnStatus();
  questionPendingFor.value = null;
  approvalPendingFor.value = null;
  _liveCell.value = null;
  vi.useRealTimers();
  teardownTranscript();
}

function startTurn(): void {
  running.value = true;
  onEvent({ type: "text_reset", root_frame_id: "f-1" });
}

afterEach(() => {
  vi.useRealTimers();
});

const REASONS: Record<string, string> = {
  busy: "the model service is busy",
  rate_limited: "the model service is limiting requests",
  connection: "the connection to the model was interrupted",
};
const REASONING = "Residuals favour the four-parameter fit";

type Event =
  | { kind: "text"; text: string }
  | { kind: "retry"; attempt: number; attempts?: number; reason?: string; status?: number }
  | { kind: "thought"; summary: string }
  | { kind: "question" | "approval"; who: string | null }
  | { kind: "draft"; lines: number }
  | { kind: "wait"; ms: number }
  | { kind: "turn"; afterCell: boolean };

const eventArb: fc.Arbitrary<Event> = fc.oneof(
  { weight: 3, arbitrary: fc.record({ kind: fc.constant("text" as const), text: fc.constantFrom("Here is", " the answer.", "  ") }) },
  {
    weight: 3,
    arbitrary: fc.record(
      {
        kind: fc.constant("retry" as const),
        attempt: fc.constantFrom(1, 2, 3),
        attempts: fc.constantFrom(2, 3, 5),
        reason: fc.constantFrom("busy", "rate_limited", "connection", "teapot"),
        status: fc.constantFrom(429, 503),
      },
      { requiredKeys: ["kind", "attempt"] },
    ),
  },
  { weight: 2, arbitrary: fc.record({ kind: fc.constant("thought" as const), summary: fc.constantFrom(REASONING, "   ") }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constantFrom("question" as const, "approval" as const), who: fc.constantFrom("f-1", "f-2", null) }) },
  { weight: 2, arbitrary: fc.record({ kind: fc.constant("draft" as const), lines: fc.nat({ max: 3 }) }) },
  { weight: 3, arbitrary: fc.record({ kind: fc.constant("wait" as const), ms: fc.constantFrom(1_000, 5_000, 31_000) }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constant("turn" as const), afterCell: fc.boolean() }) },
);

describe("the running turn's status row", () => {
  // Rule: the row says what the turn is doing now -- waiting on the open
  // session's approval or question (another session's does not count),
  // writing a cell ("1 line so far", "2 lines so far"), else the model phase
  // by the turn's latest model-side event: retrying ("attempt 2 of 3", and
  // why), the model thinking (its reasoning shown only on request), its
  // answer streaming, or waiting -- "request sent, no reply yet" after 30 s;
  // and the next turn starts from waiting, whether the last one ended after a
  // cell or on its answer, with nothing of the last turn's row left on it.
  // Generalises: 332ad54cc, 696a9bfc0, 743fe95ce, ba064b8f0, 6e4c0721b, 2869d07fc
  it("says what the turn is doing now, by its latest event", async () => {
    await fc.assert(
      fc.asyncProperty(fc.array(eventArb, { maxLength: 12 }), async (events) => {
        await openSession();
        try {
          startTurn();
          let start = Date.now();
          let latest: "none" | "text" | "activity" | "retry" | "thought" = "none";
          let retry: { attempt: number; of?: number; reason?: string; status?: number } | null = null;
          let draft = 0;
          let question: string | null = null;
          let approval: string | null = null;
          const phase = () =>
            approval === "f-1" ? "approval" : question === "f-1" ? "question" : draft ? "writing" : "thinking";
          let shown = phase();

          for (const event of events) {
            if (event.kind === "text") {
              onEvent(chunk(event.text));
              if (event.text.trim()) latest = "text";
            } else if (event.kind === "retry") {
              // The server's `model_wait`: `status` is the HTTP status, a number.
              const wait: Record<string, unknown> = { type: "model_wait", root_frame_id: "f-1", frame_id: "f-1", state: "retrying", ...event };
              onEvent(wait);
              if (event.attempt >= 2) {
                latest = "retry";
                retry = {
                  attempt: event.attempt,
                  ...(event.attempts !== undefined && event.attempts >= event.attempt ? { of: event.attempts } : {}),
                  ...(event.reason !== undefined ? { reason: event.reason } : {}),
                  ...(event.status !== undefined ? { status: event.status } : {}),
                };
              }
            } else if (event.kind === "thought") {
              onEvent({ type: "model_wait", root_frame_id: "f-1", frame_id: "f-1", state: "thinking", summary: event.summary });
              if (event.summary.trim()) latest = "thought";
            } else if (event.kind === "question") {
              questionPendingFor.value = question = event.who;
            } else if (event.kind === "approval") {
              approvalPendingFor.value = approval = event.who;
            } else if (event.kind === "draft") {
              draft = event.lines;
              _liveCell.value = draft
                ? { draft: true, status: "draft", source: Array.from({ length: draft }, () => "x = 1").join("\n") }
                : null;
            } else if (event.kind === "wait") {
              vi.advanceTimersByTime(event.ms);
            } else {
              // The turn ends (after a cell, or on whatever it did last), and the next one starts.
              if (event.kind === "turn" && event.afterCell) _liveCell.value = { draft: true, status: "draft", source: "x = 1" };
              _liveCell.value = null;
              questionPendingFor.value = question = null;
              approvalPendingFor.value = approval = null;
              draft = 0;
              running.value = false;
              expect(messages().querySelector(".turn-status")).toBeNull();
              startTurn();
              start = Date.now();
              latest = "none";
              retry = null;
              shown = phase();
              continue;
            }
            if (phase() !== shown) {
              // The turn moved on: the model is asked again from here.
              shown = phase();
              latest = "activity";
            }

            const now = phase();
            const label = part(".ts-label");
            const note = part(".ts-note");
            if (now === "approval") expect(label).toBe("Waiting for your approval");
            else if (now === "question") expect(label).toBe("Waiting for your answer");
            else if (now === "writing") {
              expect(label).toBe("Writing a cell");
              expect(part(".ts-detail").startsWith(draft === 1 ? "1 line so far · " : `${draft} lines so far · `)).toBe(true);
            } else if (latest === "retry") {
              expect(label).toBe(retry!.of ? `Retrying (attempt ${retry!.attempt} of ${retry!.of})` : `Retrying (attempt ${retry!.attempt})`);
              const why = retry!.reason ? REASONS[retry!.reason] : undefined;
              expect(note).toBe(why ? (retry!.status ? `${why} (HTTP ${retry!.status})` : why) : "");
            } else if (latest === "thought") {
              expect(label).toBe("The model is thinking");
              expect(note).toBe("");
            } else if (latest === "text") {
              expect(label).toBe("Writing the answer");
              expect(note).toBe("");
            } else {
              expect(label).toBe("Waiting for the model");
              expect(note).toBe(Date.now() - start >= 30_000 ? "request sent, no reply yet" : "");
            }
            if (now !== "thinking") expect(note).toBe("");
            expect(visibleText()).not.toContain(REASONING);
          }
        } finally {
          closeSession();
        }
      }),
    );
  });

  // Rule: a turn's status row starts from that turn's own events. The answer
  // streamed in one turn does not count in the next, whose row opens on
  // "Waiting for the model", not "Writing the answer", until the model writes.
  it("starts the next turn from waiting when the last one ended on its answer", async () => {
    await openSession();
    try {
      startTurn();
      onEvent(chunk("Here is the answer."));
      expect(part(".ts-label")).toBe("Writing the answer");
      running.value = false;
      startTurn();
      expect(part(".ts-label")).toBe("Waiting for the model");
    } finally {
      closeSession();
    }
  });
});
