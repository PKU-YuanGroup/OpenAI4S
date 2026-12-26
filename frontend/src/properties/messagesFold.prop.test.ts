import { describe, expect, it } from "vitest";

import { FOLD_FIRST, foldItems } from "../features/artifacts/fold";
import { fc } from "./fc";

describe("a long list of files a Cell wrote", () => {
  // Rule: a list longer than its fold shows its first entries and every entry
  // that must stay in view (cited, pinned), in their order, and folds the
  // rest behind "+N more" -- never "+1 more", never a pinned entry, never an
  // entry lost: shown plus folded is the whole list.
  // Generalises: 99f93d4ee
  it("shows the first entries and the pinned ones, and folds at least two others", async () => {
    await fc.assert(
      fc.property(
        fc.array(fc.boolean(), { maxLength: 80 }),
        fc.oneof(fc.constant(FOLD_FIRST), fc.integer({ min: 1, max: 20 })),
        (pinned, first) => {
          const items = pinned.map((pin, i) => ({ i, pin }));
          const { shown, hidden } = foldItems(items, first, (item) => item.pin);
          expect(shown.length + hidden).toBe(items.length);
          // In their order, each once.
          expect(shown.map((item) => item.i)).toEqual([...shown.map((item) => item.i)].sort((a, b) => a - b));
          expect(new Set(shown).size).toBe(shown.length);
          for (const item of items) {
            if (item.pin || item.i < first) expect(shown).toContain(item);
          }
          expect(hidden === 0 || hidden >= 2).toBe(true);
          // A folded list shows no more than its first entries besides the pinned ones.
          if (hidden) expect(shown.filter((item) => !item.pin && item.i >= first)).toEqual([]);
          // A list one past its fold, or shorter, is shown whole.
          if (items.length <= first + 1) expect(hidden).toBe(0);
          // A list with at least two unpinned entries past the fold folds them.
          if (items.filter((item) => !item.pin && item.i >= first).length >= 2) expect(hidden).toBeGreaterThanOrEqual(2);
        },
      ),
    );
  });
});
