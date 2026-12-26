import { afterEach, describe, expect, it, vi } from "vitest";

import { nbT } from "../features/notebook/copy";
import { setNotebookApi } from "../features/notebook/cells";
import {
  handleKernelStatus,
  invalidateKernelCache,
  kernelView,
  refreshKernelState,
  runtimeStatusText,
  shownKernelSlot,
  type KernelView,
} from "../features/notebook/kernel";
import { currentId } from "../stores/session";
import { sanitizeSecurity } from "../features/timeline/sanitize";
import type { SecurityState } from "../features/timeline/types";
import { securityState } from "../stores/timeline";
import type { WsMessage } from "../features/ws/types";
import { kernelExited, kernelStatusLine } from "../features/notebook/Notebook";
import {
  queryReplReceipt,
  REPL_RECEIPT_GRACE_MS,
  rememberReplReceipt,
  replReceiptGraceLeft,
  replReceiptWithinGrace,
} from "../features/notebook/receipt";
import type { KernelStatus } from "../features/notebook/types";
import { fc } from "./fc";

/**
 * Properties of how the Notebook describes its kernels: the runtime badge
 * (and the Timeline strip, which reads the same words), the status line and
 * the REPL header (`features/notebook/kernel.ts`, `Notebook.tsx`); the
 * receipts that stop a manual Cell whose answer was lost from running twice
 * (`features/notebook/receipt.ts`); and the kernel reads and `kernel_status`
 * messages that feed those descriptions.
 */

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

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
  it("agree with each other, and do not depend on which language ran", async () => {
    await fc.assert(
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

describe("a manual Cell's receipt", () => {
  const WORDS = ["accepted", "refused", "pending", "indeterminate"];
  /** What a 200 can carry that is not the server's own receipt: a proxy's page, other JSON. */
  const foreign = fc
    .oneof(
      fc.constantFrom(
        "<html><body>Sign in to the proxy</body></html>",
        "",
        "OK",
        "null",
      ),
      fc.json({ maxDepth: 2 }),
      fc
        .record({
          admission_state: fc.oneof(
            fc.string({ maxLength: 14 }),
            fc.integer(),
            fc.constant(null),
          ),
          execution_id: fc.string({ maxLength: 4 }),
        })
        .map((r) => JSON.stringify(r)),
    )
    .filter((text) => {
      try {
        const body = JSON.parse(text) as { admission_state?: unknown } | null;
        return !(
          body &&
          typeof body === "object" &&
          WORDS.includes(String(body.admission_state))
        );
      } catch {
        return true;
      }
    });

  /**
   * Rule: only the server's own word settles a Cell whose answer was lost;
   * any other 200 body -- a proxy's sign-in page, unrelated JSON, an unknown
   * state -- is "unavailable", never "indeterminate" (final: the key would be
   * forgotten), "accepted" or "refused".
   * Generalises: 541338ea4
   */
  it("settles a lost Cell only on the server's own word", async () => {
    await fc.assert(
      fc.asyncProperty(foreign, async (text) => {
        vi.stubGlobal("fetch", async () => new Response(text, { status: 200 }));
        const outcome = await queryReplReceipt("f1", "k1");
        expect(outcome.kind).toBe("unconfirmed");
        expect(outcome.kind === "unconfirmed" && outcome.reason).toBe(
          "unavailable",
        );
      }),
    );
  });

  /**
   * Rule: the grace that protects a just-sent Cell from a premature 404 runs
   * the same length whether the browser kept its stamp, refused the write
   * (a full quota) or blocks site storage altogether.
   * Generalises: 567382d25
   */
  it("protects a just-sent Cell as long whether or not storage keeps its stamp", async () => {
    const working = () => {
      const m = new Map<string, string>();
      return {
        getItem: (k: string) => m.get(k) ?? null,
        setItem: (k: string, v: string) => void m.set(k, v),
        removeItem: (k: string) => void m.delete(k),
      };
    };
    const full = () => ({
      getItem: () => null,
      setItem: () => {
        throw new DOMException("quota", "QuotaExceededError");
      },
      removeItem: () => undefined,
    });
    const blocked = () => ({
      getItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
      setItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
      removeItem: () => undefined,
    });
    vi.useFakeTimers({ toFake: ["Date"] });
    await fc.assert(
      fc.property(
        fc.integer({ min: 1_000_000, max: 2_000_000_000_000 }),
        fc.nat({ max: 2 * REPL_RECEIPT_GRACE_MS }),
        (minted, elapsed) => {
          const seen = [working, full, blocked].map((make) => {
            vi.stubGlobal("localStorage", make());
            vi.setSystemTime(minted);
            rememberReplReceipt("f1", "k1");
            vi.setSystemTime(minted + elapsed);
            return [
              replReceiptGraceLeft("f1", "k1", minted),
              replReceiptWithinGrace("f1", "k1", minted),
            ];
          });
          const left = Math.max(0, REPL_RECEIPT_GRACE_MS - elapsed);
          for (const s of seen) expect(s).toEqual([left, left > 0]);
        },
      ),
    );
  });
});

describe("a kernel_status message's sandbox", () => {
  // Rule: a kernel_status that carries a sandbox replaces only the sandbox
  // half of the security state, scrubbed as every other security write is,
  // and keeps the permission half the Timeline already read.
  // Generalises: 296b614df
  it("replaces only the scrubbed sandbox half of the security state", async () => {
    const text = fc.oneof(fc.string({ maxLength: 8 }), fc.string({ minLength: 40, maxLength: 600 }));
    const sandboxRaw = fc.record(
      {
        state: text,
        mode: text,
        backend: text,
        enforced: fc.boolean(),
        detail: text,
        network_policy: text,
        extra_secret: text,
      },
      { requiredKeys: ["state"] },
    );
    const permissionRaw = fc.record({
      mode: fc.constantFrom("ask", "auto", "deny", "read-only"),
      pending_count: fc.nat({ max: 9 }),
    });
    await fc.assert(
      fc.property(fc.option(fc.tuple(sandboxRaw, permissionRaw), { nil: null }), sandboxRaw, (prior, sandbox) => {
        const before = prior ? sanitizeSecurity({ sandbox: prior[0], permission: prior[1] }) : null;
        securityState.value = before;
        handleKernelStatus({ type: "kernel_status", sandbox } as unknown as WsMessage);
        const after = securityState.value as SecurityState;
        const scrubbed = sanitizeSecurity({ sandbox });
        expect(after.sandbox).toEqual(scrubbed.sandbox);
        expect(after.permission).toEqual(before ? before.permission : scrubbed.permission);
      }),
    );
  });
});

describe("the open session's kernel read", () => {
  /** Lets every answered read run to its end; no timer is involved. */
  async function settle(): Promise<void> {
    for (let i = 0; i < 20; i += 1) await Promise.resolve();
  }
  /** Read through a call, so the reset to null below does not narrow later reads. */
  const view = (): KernelView | null => kernelView.value;

  type Step =
    | { k: "switch"; sid: string }
    | { k: "refresh" }
    | { k: "answer"; pick: number }
    | { k: "invalidate" };
  const step: fc.Arbitrary<Step> = fc.oneof(
    fc.constantFrom("s1", "s2", "s3").map((sid): Step => ({ k: "switch", sid })),
    fc.constant<Step>({ k: "refresh" }),
    fc.nat().map((pick): Step => ({ k: "answer", pick })),
    fc.constant<Step>({ k: "invalidate" }),
  );

  // Rule: once its reads have answered, a session that was refreshed while
  // open shows its own kernel status, and one more refresh shows the status
  // from after the last invalidation, whatever other sessions' reads and
  // invalidations happened in between.
  // Generalises: 082c20b82
  it("shows the open session's own status, read again after an invalidation", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(1_700_000_000_000);
    await fc.assert(
      fc.asyncProperty(fc.array(step, { maxLength: 24 }), async (steps) => {
        // The server's status for a session is the number of invalidations
        // (kernel restarts) before the read was sent.
        let restarts = 0;
        const pending: { sid: string; answer: () => void }[] = [];
        setNotebookApi((path) => {
          const sid = /^\/frames\/([^/]+)\/kernel$/.exec(path)?.[1] ?? "";
          const st = { sid, restarts };
          return new Promise((resolve) => {
            pending.push({ sid, answer: () => resolve(st) });
          });
        });
        const answerAll = async (): Promise<void> => {
          while (pending.length) {
            pending.shift()!.answer();
            await settle();
          }
        };
        invalidateKernelCache();
        kernelView.value = null;
        currentId.value = "s0";
        let refreshedWhileOpen = false;
        try {
          for (const s of steps) {
            if (s.k === "switch") {
              if (s.sid !== currentId.value) refreshedWhileOpen = false;
              currentId.value = s.sid;
            } else if (s.k === "refresh") {
              refreshedWhileOpen = true;
              void refreshKernelState();
            } else if (s.k === "answer") {
              if (pending.length) pending.splice(s.pick % pending.length, 1)[0]?.answer();
              await settle();
            } else {
              restarts += 1;
              invalidateKernelCache();
            }
          }
          await answerAll();
          if (!refreshedWhileOpen) return;
          const open = currentId.value;
          const shown = view();
          expect(shown && shown.sid).toBe(open);
          expect(shown && (shown.st as { sid?: string } | null)?.sid).toBe(open);
          void refreshKernelState();
          await answerAll();
          expect(view()?.st).toEqual({ sid: open, restarts });
        } finally {
          await answerAll();
          setNotebookApi(null);
        }
      }),
    );
  });
});
