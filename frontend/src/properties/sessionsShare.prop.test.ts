import { describe, expect, it } from "vitest";

import { shareExpiry, snapshotText } from "../features/sessions/share";
import { fc } from "./fc";

describe("a share link's dates and counts", () => {
  // Rule: a share's expiry and snapshot time -- epoch milliseconds, as a
  // number or a numeric string, or an ISO date -- is shown as that instant,
  // never as "Invalid Date"; anything else is no date at all; and a snapshot
  // line is shown only for counts the server actually sent.
  // Generalises: 7db7e1967
  it("reads every form of an instant as that instant, and shows only counts that were sent", async () => {
    await fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 4_102_444_800_000 }),
        fc.constantFrom("number", "digits", "iso"),
        fc.option(fc.record({ messages: fc.nat(500), cells: fc.nat(500), artifacts: fc.nat(500) }, { requiredKeys: [] }), {
          nil: undefined,
        }),
        (ms, form, counts) => {
          const sent = form === "number" ? ms : form === "digits" ? String(ms) : new Date(ms).toISOString();
          expect(shareExpiry(sent)?.getTime()).toBe(ms);
          const line = snapshotText({ updated_at: sent, ...(counts ? { counts } : {}) });
          const sentCounts = !!counts && Object.keys(counts).length > 0;
          if (!sentCounts) expect(line).toBe("");
          else {
            expect(line).toContain(new Date(ms).toLocaleString());
            expect(line).not.toContain("Invalid Date");
          }
        },
      ),
    );
    await fc.assert(
      fc.property(fc.oneof(fc.stringMatching(/^[a-z ]{1,12}$/), fc.constantFrom(null, undefined, "", "NaN")), (junk) => {
        expect(shareExpiry(junk)).toBeNull();
      }),
    );
  });
});
