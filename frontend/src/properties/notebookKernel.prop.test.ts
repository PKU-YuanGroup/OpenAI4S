import { describe, expect, it } from "vitest";

import { nbT } from "../features/notebook/copy";
import {
  runtimeStatusText,
  shownKernelSlot,
} from "../features/notebook/kernel";
import { kernelExited, kernelStatusLine } from "../features/notebook/Notebook";
import type { KernelStatus } from "../features/notebook/types";
import { fc } from "./fc";

/**
 * Properties of how the Notebook describes its kernels: the runtime badge
 * (and the Timeline strip, which reads the same words), the status line and
 * the REPL header (`features/notebook/kernel.ts`, `Notebook.tsx`).
 */

/** One language slot as `kernel_status` reports it: never started, running, stopped, ended, or gone after a crash. */
type Slot = {
  state: "none" | "running" | "stopped" | "ended";
  generation_id: string;
};
const slot: fc.Arbitrary<Slot> = fc.record({
  state: fc.constantFrom<Slot["state"]>(
    "none",
    "none",
    "running",
    "stopped",
    "ended",
  ),
  generation_id: fc.constantFrom("", "g-1"),
});
const NEVER: Slot = { state: "none", generation_id: "" };

/** A kernel read: its own fields are the Python slot's, `r` the R slot's. */
function kernel(python: Slot, r: Slot): KernelStatus {
  return {
    state: python.state,
    alive: python.state === "running",
    generation_id: python.generation_id,
    turn_running: false,
    r: {
      state: r.state,
      alive: r.state === "running",
      generation_id: r.generation_id,
    },
  };
}

/** Everything the three views say, minus the language's own name. */
function describeKernel(k: KernelStatus) {
  const live = shownKernelSlot(k).alive;
  return {
    live,
    badge: live ? null : runtimeStatusText("ended", k),
    line: kernelStatusLine(k).cls,
    exited: kernelExited(k),
  };
}

describe("the Notebook's kernel descriptions", () => {
  /**
   * Rule: for any pair of slots, the runtime badge, the status line and the
   * REPL header agree -- the badge says "Not started" exactly when the status
   * line does, and "Exited" exactly when the header does -- and a session
   * that only ever used one language is described the same whichever
   * language that is.
   * Generalises: 379583616, ca4699325, 6439a3869
   */
  it("agree with each other, and do not depend on which language ran", () => {
    fc.assert(
      fc.property(slot, slot, (python, r) => {
        for (const k of [
          kernel(python, r),
          kernel(python, NEVER),
          kernel(NEVER, r),
        ]) {
          const seen = describeKernel(k);
          if (seen.live) continue;
          expect(seen.badge === nbT("nb.kernel.notStarted")).toBe(
            seen.line === "idle",
          );
          expect(seen.badge === nbT("nb.kernel.stateExited")).toBe(seen.exited);
        }
        // One language only: Python's slot alone reads as R's slot alone.
        expect(describeKernel(kernel(python, NEVER))).toEqual(
          describeKernel(kernel(NEVER, python)),
        );
      }),
    );
  });
});
