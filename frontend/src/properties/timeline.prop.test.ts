import { describe, expect, it } from "vitest";

import {
  carryRevertPreview,
  mergeComputeTaskPages,
  refreshFirstComputeTaskPage,
  sanitizeBranches,
  sanitizeComputeTasks,
  sanitizeRevertPreview,
} from "../features/timeline/sanitize";
import type { ComputeTasks } from "../features/timeline/types";
import { fc } from "./fc";

/** An opaque page token, as the server mints them: letters, digits, `_` and `-`. */
const tokenArb = fc.oneof(
  fc.stringMatching(/^[A-Za-z0-9_-]{1,40}$/),
  fc.stringMatching(/^[A-Za-z0-9_-]{280,512}$/),
  fc.stringMatching(/^sk-[A-Za-z0-9]{12,40}$/),
);
/** What a page's cursor field may hold: a token, nothing, or something no token is. */
const cursorArb = fc.oneof(
  { weight: 4, arbitrary: tokenArb },
  { weight: 1, arbitrary: fc.constantFrom(null, "", "a b", "../p2", "p/2", "x".repeat(513)) },
);

const taskArb = fc.record({
  job_id: fc.constantFrom("j-1", "j-2", "j-3", "j-4", "j-5", "j-6"),
  live: fc.boolean(),
  status: fc.constantFrom("running", "done", "failed"),
  updated_at: fc.nat({ max: 1000 }),
});

const pageArb = fc.record({
  tasks: fc.uniqueArray(taskArb, { selector: (task) => task.job_id, maxLength: 4 }),
  has_more: fc.boolean(),
  next_cursor: cursorArb,
  live_count: fc.nat({ max: 9 }),
});

describe("the remote-task list's pages", () => {
  // Rule: "Load more" appends a page, a later copy of a job replacing the
  // earlier one in place; a refresh re-reads page one without dropping what
  // was appended -- page one's rows lead, each job listed once, its newest
  // copy shown -- keeping the deepest cursor reached; the live count is what
  // is loaded; and a page cursor goes back to the server verbatim (an opaque
  // token is never clipped or scrubbed) or not at all.
  // Generalises: 096190adf
  it("keeps every appended row through a refresh of page one, and the cursor verbatim", async () => {
    await fc.assert(
      fc.property(fc.array(pageArb, { minLength: 1, maxLength: 4 }), pageArb, (pages, firstRaw) => {
        for (const raw of [...pages, firstRaw]) {
          const cursor = sanitizeComputeTasks(raw).next_cursor;
          expect(cursor === null || cursor === raw.next_cursor).toBe(true);
          if (typeof raw.next_cursor === "string" && /^[A-Za-z0-9_-]{1,512}$/.test(raw.next_cursor)) {
            expect(cursor).toBe(raw.next_cursor);
          }
        }

        let held: ComputeTasks | null = null;
        for (const raw of pages) held = mergeComputeTaskPages(held, sanitizeComputeTasks(raw));
        const first = sanitizeComputeTasks(firstRaw);
        const shown = refreshFirstComputeTaskPage(held!, first);

        // The newest copy of each job: page one's, else the last page that listed it.
        const newest = new Map<string, unknown>();
        for (const raw of pages) for (const task of sanitizeComputeTasks(raw).tasks) newest.set(task.job_id, task);
        for (const task of first.tasks) newest.set(task.job_id, task);

        const ids = shown.tasks.map((task) => task.job_id);
        expect(new Set(ids).size).toBe(ids.length);
        expect(new Set(ids)).toEqual(new Set(newest.keys()));
        expect(shown.tasks.slice(0, first.tasks.length)).toEqual(first.tasks);
        for (const task of shown.tasks) expect(task).toEqual(newest.get(task.job_id));
        const last = sanitizeComputeTasks(pages[pages.length - 1]);
        expect(shown.next_cursor).toBe(last.next_cursor);
        expect(shown.has_more).toBe(last.has_more);
        expect(shown.live_count).toBe(shown.tasks.filter((task) => task.live).length);
      }),
    );
  });
});

describe("a revert preview across workbench refreshes", () => {
  // Rule: a revert preview the user asked for survives a refresh of the
  // branch state exactly while it still describes it -- the same branch,
  // whose head has not moved since -- and a refresh that brings its own
  // preview shows that one.
  // Generalises: 4b04f75c8
  it("stays while its branch and head are unchanged, and only then", async () => {
    const branchPayload = (current: string, head: string, preview: Record<string, unknown> | null) => ({
      branch: {
        root_frame_id: "f-1",
        branch_id: current,
        branches: [
          { branch_id: "b-main", head_checkpoint_id: current === "b-main" ? head : "c-1", checkpoints: [{ checkpoint_id: "c-1" }] },
          { branch_id: "b-fork", head_checkpoint_id: current === "b-fork" ? head : "c-7", checkpoints: [{ checkpoint_id: "c-7" }] },
        ],
        revert_preview: preview,
      },
    });
    /** What a preview says beyond where it was taken: its target and its diff. */
    const diffArb = fc.record({
      target_checkpoint_id: fc.constantFrom("c-1", "c-2", "c-7"),
      can_apply: fc.boolean(),
      messages: fc.record({ delta: fc.integer({ min: -9, max: 9 }) }),
    });
    const branchArb = fc.constantFrom("b-main", "b-fork");
    const headArb = fc.constantFrom("c-3", "c-4", "c-5");
    const caseArb = fc.record({
      branch: branchArb,
      head: headArb,
      preview: diffArb,
      refreshes: fc.array(
        fc.record({
          // Mostly an ordinary refresh: same branch, same head.
          moves: fc.oneof({ weight: 3, arbitrary: fc.constant(false) }, { weight: 1, arbitrary: fc.constant(true) }),
          branch: branchArb,
          head: headArb,
          own: fc.option(diffArb, { freq: 4 }),
        }),
        { minLength: 1, maxLength: 5 },
      ),
    });
    const preview = (branch: string, head: string, diff: Record<string, unknown>) => ({
      branch_id: branch,
      current_checkpoint_id: head,
      ...diff,
    });
    await fc.assert(
      fc.property(caseArb, (c) => {
        let at = { branch: c.branch, head: c.head };
        const asked = preview(at.branch, at.head, c.preview);
        let state = carryRevertPreview(null, sanitizeBranches(branchPayload(at.branch, at.head, asked)));
        let held = sanitizeRevertPreview(asked);
        expect(state.revert_preview).toEqual(held);
        for (const refresh of c.refreshes) {
          const now = refresh.moves ? { branch: refresh.branch, head: refresh.head } : at;
          const own = refresh.own ? preview(now.branch, now.head, refresh.own) : null;
          state = carryRevertPreview(state, sanitizeBranches(branchPayload(now.branch, now.head, own)));
          if (own) held = sanitizeRevertPreview(own);
          else if (now.branch !== at.branch || now.head !== at.head) held = null;
          at = now;
          expect(state.revert_preview).toEqual(held);
        }
      }),
    );
  });
});
