import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chunk, messages, onEvent, setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { renderStored } from "../features/messages/list";
import { renderStoredStep } from "../features/send/step";
import { fc } from "./fc";

// The live stream paints markdown on the next frame (a timer under Vitest):
// frames are run while the page they paint is still there.
beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.runOnlyPendingTimers();
  teardownTranscript();
  vi.useRealTimers();
});

type Replay = Array<{ step: number; status: "running" | "done"; prose: boolean }>;

describe("a running session, reopened", () => {
  // Rule: reopening a running session draws each of its steps once: the
  // stored steps the reload drew and the same steps replayed from the
  // turn's text_reset (once, or again after a second reset) are one card
  // per step, and a step only the replay knows gets its own card.
  // Generalises: 2316e234f
  it("shows each step once, however much of the turn is replayed", async () => {
    const replayArb: fc.Arbitrary<Replay> = fc.array(
      fc.record({ step: fc.integer({ min: 1, max: 6 }), status: fc.constantFrom("running" as const, "done" as const), prose: fc.boolean() }),
      { maxLength: 10 },
    );
    await fc.assert(
      fc.asyncProperty(fc.integer({ min: 0, max: 4 }), fc.array(replayArb, { minLength: 1, maxLength: 2 }), async (stored, replays) => {
        vi.runOnlyPendingTimers();
        teardownTranscript();
        await setupTranscript();
        const host = messages();
        renderStored({ role: "user", content: "Fold change?", message_id: "m-1" });
        for (let i = 1; i <= stored; i += 1) {
          renderStoredStep({ step_id: `s-${i}`, kind: "read", title: `Reading file-${i}.csv`, status: i < stored ? "done" : "running", created_at: i });
        }
        const seen = new Set<number>(Array.from({ length: stored }, (_, i) => i + 1));
        for (const replay of replays) {
          onEvent({ type: "text_reset", root_frame_id: "f-1" });
          for (const event of replay) {
            if (event.prose) onEvent(chunk(`Next, file ${event.step}.\n\n`));
            onEvent({
              type: "step",
              root_frame_id: "f-1",
              step_id: `s-${event.step}`,
              kind: "read",
              title: `Reading file-${event.step}.csv`,
              status: event.status,
            });
            seen.add(event.step);
          }
        }
        vi.runOnlyPendingTimers();
        const titles = (Array.from(host.querySelectorAll(".step .s-lbl")) as HTMLElement[]).map((el) => el.textContent);
        expect(titles.length).toBe(seen.size);
        expect(new Set(titles).size).toBe(titles.length);
      }),
    );
  });
});
