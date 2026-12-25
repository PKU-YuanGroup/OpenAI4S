import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { currentId } from "../stores/session";
import { resetStoreFields } from "../stores/signal-field";
import { _seqSeen, _streamEpoch } from "../stores/stream";
import { handleIncomingMessage } from "../features/ws/connect";
import { registerBuiltinHandlers } from "../features/ws/handlers";
import { registerWsHandler, resetWsHandlers } from "../features/ws/registry";
import { fc } from "./fc";

/** One frame as the socket delivers it, before JSON encoding. */
type Frame = Record<string, unknown>;

const ROOTS = ["f-1", "f-2"] as const;

// A seq as the server might stamp it, and as a broken or hostile one might:
// repeats and reorders of small numbers, zero, negatives, fractions, strings,
// null and no seq at all.
const seqArb = fc.oneof(
  { weight: 6, arbitrary: fc.integer({ min: 1, max: 12 }) },
  { weight: 1, arbitrary: fc.constantFrom(0, -3, 2.5, 1e9, "4", null) },
  { weight: 1, arbitrary: fc.constant(undefined) },
);

const rootArb = fc.oneof(
  { weight: 8, arbitrary: fc.constantFrom(...ROOTS) },
  { weight: 1, arbitrary: fc.constant(undefined) },
);

const frameArb: fc.Arbitrary<Frame> = fc.oneof(
  {
    weight: 8,
    arbitrary: fc.record({
      type: fc.constant("probe_event"),
      root_frame_id: rootArb,
      seq: seqArb,
      boom: fc.constant(false),
    }),
  },
  {
    weight: 1,
    arbitrary: fc.record({ type: fc.constant("probe_event"), root_frame_id: rootArb, seq: seqArb, boom: fc.constant(true) }),
  },
  {
    weight: 2,
    arbitrary: fc.record({ type: fc.constant("await_permission"), root_frame_id: rootArb, seq: seqArb }),
  },
  {
    weight: 2,
    arbitrary: fc.record({
      type: fc.constant("replay_begin"),
      root_frame_id: rootArb,
      gap: fc.boolean(),
      epoch: fc.constantFrom("e1", "e1", "e1", "e2"),
    }),
  },
  { weight: 1, arbitrary: fc.record({ type: fc.constant("replay_end"), root_frame_id: rootArb }) },
);

/** The position a frame claims, by the protocol's own definition: a finite number above zero. */
function position(frame: Frame): number {
  const raw = frame.seq;
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? raw : 0;
}

/** Frames that hand over state rather than a stream position: never gated. */
const UNGATED = new Set(["replay_begin", "replay_end", "await_permission"]);

describe("the socket's sequence gate", () => {
  let dispatched: Frame[] = [];

  beforeEach(() => {
    resetStoreFields();
    resetWsHandlers();
    registerBuiltinHandlers();
    const probe = (m: Frame): void => {
      dispatched.push(m);
      if (m.boom === true) throw new Error("handler failed");
    };
    registerWsHandler("probe_event", probe);
    registerWsHandler("await_permission", probe);
    currentId.value = "f-1";
  });

  afterEach(() => {
    resetWsHandlers();
    resetStoreFields();
  });

  // Rule: whatever the delivery order, repeats, reconnect replays (with or
  // without a gap) and failing handlers, a sequenced event of a root is
  // applied exactly when its seq is above the highest seq that root has
  // applied since the daemon's epoch last changed, and the resume cursor is
  // that highest seq -- a gap never moves it back.
  // Generalises: de73b3fdf
  it("applies each position once, in increasing order, and never moves the cursor back", async () => {
    await fc.assert(
      fc.property(fc.array(frameArb, { maxLength: 60 }), (frames) => {
        resetStoreFields();
        currentId.value = "f-1";
        // A page that has already connected once: the daemon's epoch is known.
        _streamEpoch.value = "e1";
        let epoch: string | null = "e1";
        let highest: Record<string, number> = {};
        for (const frame of frames) {
          dispatched = [];
          const root = typeof frame.root_frame_id === "string" ? frame.root_frame_id : "";
          const type = String(frame.type);
          const sq = position(frame);
          // Expected, before delivery: a new epoch forgets every position.
          if (type === "replay_begin" && frame.epoch && frame.epoch !== epoch) {
            epoch = String(frame.epoch);
            highest = {};
          }
          const gated = !!root && sq > 0 && !UNGATED.has(type);
          const due = !gated || sq > (highest[root] || 0);
          let threw = false;
          try {
            handleIncomingMessage(JSON.stringify(frame));
          } catch {
            threw = true;
          }
          const reached = type === "probe_event" || type === "await_permission" ? dispatched.length === 1 : due;
          expect(reached, `${JSON.stringify(frame)} after ${JSON.stringify(highest)}`).toBe(due);
          if (due && !threw && root && sq > (highest[root] || 0)) highest[root] = sq;
          for (const r of ROOTS) {
            expect(_seqSeen.value[r] || 0, `cursor of ${r} after ${JSON.stringify(frame)}`).toBe(highest[r] || 0);
          }
          expect(_streamEpoch.value).toBe(epoch);
        }
      }),
    );
  });
});
