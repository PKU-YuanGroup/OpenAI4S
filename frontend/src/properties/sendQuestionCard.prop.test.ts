import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { questionForm, type Question } from "../features/send/questionCard";
import { fc } from "./fc";

beforeEach(async () => {
  await setupTranscript();
});
afterEach(() => {
  teardownTranscript();
});

const QUESTION: Question = {
  id: "q1",
  question: "Which normalisation should the analysis use?",
  options: [{ label: "TPM" }, { label: "DESeq2 size factors" }, { label: "None" }],
};

/** Let a settled send's handlers run. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

type Step = { kind: "click"; pick: number } | { kind: "fail" };

describe("a question card's answer", () => {
  // Rule: while a question card's answer is being sent, no control a person
  // can still press -- Send, Skip, or the buttons of a card repainted by
  // picking another option -- sends a second answer; a failed send gives the
  // buttons back, and the next press sends once more.
  // Generalises: 36350f2ba
  it("is sent once at a time, however its enabled buttons are pressed", async () => {
    const stepArb: fc.Arbitrary<Step> = fc.oneof(
      { weight: 6, arbitrary: fc.nat(20).map((pick) => ({ kind: "click" as const, pick })) },
      { weight: 1, arbitrary: fc.constant({ kind: "fail" as const }) },
    );
    await fc.assert(
      fc.asyncProperty(fc.array(stepArb, { minLength: 1, maxLength: 16 }), async (steps) => {
        const pending: Array<(error: Error) => void> = [];
        let sent = 0;
        let failed = 0;
        const card = questionForm([QUESTION], () => {
          sent += 1;
          return new Promise<void>((_, reject) => pending.push(reject));
        });
        const enabled = (): HTMLElement[] =>
          (Array.from(card.querySelectorAll("button")) as HTMLElement[]).filter((b) => !b.getAttribute("disabled"));
        for (const step of steps) {
          if (step.kind === "fail") {
            const reject = pending.shift();
            if (!reject) continue;
            reject(new Error("HTTP 503"));
            failed += 1;
            await settle();
          } else {
            const buttons = enabled();
            if (!buttons.length) continue;
            const button = buttons[step.pick % buttons.length]!;
            (button.onclick as (() => void) | null)?.();
            await settle();
          }
          // At most one answer is in flight at any moment.
          expect(sent - failed).toBeLessThanOrEqual(1);
        }
        // Once nothing is in flight, Send works again.
        if (sent === failed) {
          const send = enabled().find((b) => b.classList.contains("approve-btn"));
          expect(send).toBeDefined();
          (send!.onclick as () => void)();
          expect(sent - failed).toBe(1);
        }
      }),
    );
  });
});
