import { describe, expect, it } from "vitest";

import { envPackageCount } from "../features/execution/lineage";
import { timelineGroupDurationMs } from "../features/timeline/model";
import { sanitizeArtifactEvidence } from "../features/timeline/sanitize";
import type { TimelineGroup } from "../features/timeline/types";
import { fc } from "./fc";

const SHA = /^[0-9a-f]{64}$/;
const REASONS = ["other_frame", "no_checksum", "no_snapshot", "snapshot_missing"];

describe("what a provenance record claims", () => {
  // Rule: a sub-agent's evidence row says "verified" only for a version it
  // names that has a recorded sha256; a row claiming more than its record
  // holds reads as insufficient and says the checksum is missing, with at
  // most four reasons; a row naming no version is not shown.
  // Generalises: fb1cf8316
  it("calls a file verified only when its version and checksum were recorded", async () => {
    const itemArb = fc.record(
      {
        verdict: fc.constantFrom("verified_version_and_producer", "insufficient_evidence", "verified"),
        checksum: fc.oneof(fc.stringMatching(/^[0-9a-f]{64}$/), fc.stringMatching(/^[0-9a-f]{8}$/), fc.stringMatching(/^[0-9A-F]{64}$/)),
        version_id: fc.oneof(fc.stringMatching(/^v-[a-z0-9]{4}$/), fc.constantFrom("", "   ", 7)),
        reasons: fc.array(fc.constantFrom(...REASONS, "made_up"), { maxLength: 6 }),
        filename: fc.constantFrom("a.csv", "fig.png"),
      },
      { requiredKeys: ["verdict", "filename"] },
    );
    await fc.assert(
      fc.property(fc.array(itemArb, { maxLength: 14 }), (items) => {
        const evidence = sanitizeArtifactEvidence({ scope: "version_and_producer", items });
        const named = items
          .slice(0, 12)
          .filter((raw) => raw.verdict !== "verified" && typeof raw.version_id === "string" && raw.version_id.trim());
        expect(evidence!.items.length).toBe(named.length);
        evidence!.items.forEach((item, i) => {
          const raw = named[i]!;
          expect(item.version_id).toBe(String(raw.version_id).trim());
          expect(item.reasons.length).toBeLessThanOrEqual(4);
          const recorded = typeof raw.checksum === "string" && SHA.test(raw.checksum);
          if (item.verdict === "verified_version_and_producer") expect(item.checksum).toMatch(SHA);
          if (raw.verdict === "verified_version_and_producer" && !recorded) {
            expect(item.verdict).toBe("insufficient_evidence");
            expect(item.reasons).toContain("no_checksum");
          }
        });
      }),
    );
  });

  // Rule: an environment snapshot whose packages were never read (it lists
  // none, says why, and records no positive count) has no package count;
  // it is never "0 packages".
  // Generalises: 25b6db9bd
  it("never counts an unread package list as zero", async () => {
    await fc.assert(
      fc.property(
        fc.array(fc.stringMatching(/^[a-z]{2,8}==1\.[0-9]$/), { maxLength: 4 }),
        fc.option(fc.nat(300), { nil: undefined }),
        fc.option(fc.constantFrom("remote_worker", "mode_only", "not_python"), { nil: undefined }),
        (packages, count, unavailable) => {
          const env = {
            packages,
            ...(count === undefined ? {} : { package_count: count }),
            ...(unavailable ? { packages_unavailable: unavailable } : {}),
          };
          const shown = envPackageCount(env as Parameters<typeof envPackageCount>[0]);
          const unread = !packages.length && !!unavailable && !(count && count > 0);
          if (unread) expect(shown).toBeNull();
          else expect(shown).toBe(count ?? packages.length);
        },
      ),
    );
  });

  // Rule: a tool row of the Timeline takes from its first proposed call to
  // its last result, whatever order its events arrive in, once every
  // proposed call has a result; until then it has no time.
  // Generalises: d16e0b3ad
  it("times a finished tool row from its first proposal to its last result", async () => {
    const base = Date.parse("2026-12-01T10:00:00Z");
    await fc.assert(
      fc.property(
        fc.array(fc.tuple(fc.nat(60_000), fc.nat(60_000)), { minLength: 1, maxLength: 5 }),
        fc.nat(4),
        fc.boolean(),
        (calls, unanswered, iso) => {
          const at = (ms: number) => (iso ? new Date(base + ms).toISOString() : base + ms);
          const answered = calls.length - Math.min(unanswered, calls.length);
          const events = calls.flatMap(([start, took], i) => [
            { type: "proposed", created_at: at(start) },
            ...(i < answered ? [{ type: "result", created_at: at(start + took) }] : []),
          ]);
          // Arrival order is not time order.
          const shuffled = [...events].reverse();
          const group = { events: shuffled, attempts: [] } as unknown as TimelineGroup;
          const took = timelineGroupDurationMs(group);
          if (answered < calls.length) expect(took).toBe("");
          else {
            const first = Math.min(...calls.map(([start]) => start));
            const last = Math.max(...calls.map(([start, t]) => start + t));
            expect(took).toBe(last - first);
          }
        },
      ),
    );
  });
});
