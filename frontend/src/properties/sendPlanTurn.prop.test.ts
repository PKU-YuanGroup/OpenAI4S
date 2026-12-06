import { afterEach, describe, expect, it, vi } from "vitest";

import { planPending, planPendingTurn } from "../stores/stream";
import { messages, setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { turnDone } from "../features/send/turn";
import { fc } from "./fc";

afterEach(() => {
  teardownTranscript();
});

/** The statuses a turn can end with; the first four are a turn that ran to its end. */
const FINISHED = ["completed", "success", "done", "ready"];
const STATUSES = [...FINISHED, "failed", "cancelled", "blocked_by_guardian"];

type End = { kind: "other"; id: string; status: string } | { kind: "named" };

/**
 * A plan-mode send and the turn ends that reach the page until its own:
 * sent behind a running turn (whose end, and other queued turns' ends, come
 * first) or with nothing running; the server names the plan's execution
 * before it ends.
 */
const scenarioArb = fc.oneof(
  fc
    .tuple(
      fc.array(fc.record({ id: fc.stringMatching(/^x-[a-f0-9]{4}$/), status: fc.constantFrom(...STATUSES) }), { minLength: 1, maxLength: 4 }),
      fc.nat(),
      fc.constantFrom(...STATUSES),
    )
    .map(([others, namedAt, planStatus]) => {
      const ends: End[] = others.map((o) => ({ kind: "other" as const, ...o }));
      ends.splice(namedAt % (ends.length + 1), 0, { kind: "named" });
      return { queued: true, ends, planStatus };
    }),
  fc.tuple(fc.boolean(), fc.constantFrom(...STATUSES)).map(([named, planStatus]) => ({
    queued: false,
    ends: (named ? [{ kind: "named" }] : []) as End[],
    planStatus,
  })),
);

const approvalCards = (): number => messages().querySelectorAll(".plan-card").length;

describe("a plan-mode turn's approval", () => {
  // Rule: a plan-mode send waits for its own turn's end: the end of a turn
  // it was queued behind neither offers to approve a plan nor consumes the
  // wait; its own end always consumes it, and offers approval exactly when
  // that turn ran to its end (not failed, stopped or blocked).
  // Generalises: bdd05a079, 51cc4e8f4
  it("is offered at the plan turn's own end, and only after a turn that finished", async () => {
    await fc.assert(
      fc.asyncProperty(scenarioArb, async ({ queued, ends, planStatus }) => {
        teardownTranscript();
        await setupTranscript();
        vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
        planPending.value = true;
        planPendingTurn.value = { queued, executionId: null };
        for (const end of ends) {
          if (end.kind === "named") {
            planPendingTurn.value = { ...planPendingTurn.value!, executionId: "x-plan" };
            continue;
          }
          turnDone(end.status, { type: "frame_update", status: end.status, execution_id: end.id });
          expect(planPending.value, `after ${end.id} ended ${end.status}`).toBe(true);
          expect(approvalCards()).toBe(0);
        }
        turnDone(planStatus, { type: "frame_update", status: planStatus, execution_id: "x-plan" });
        expect(planPending.value).toBe(false);
        expect(approvalCards()).toBe(FINISHED.includes(planStatus) ? 1 : 0);
      }),
    );
  });
});
