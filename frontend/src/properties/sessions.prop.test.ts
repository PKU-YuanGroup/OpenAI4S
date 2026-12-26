import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../i18n/runtime";
import { APP_TITLE, RUNNING_MARK, documentTitle } from "../features/sessions/doc-title";
import { dashCopy, lastTurnOutcome } from "../features/sessions/copy";
import { buildSessionMarkdown, type MarkdownCell } from "../features/sessions/markdown-export";
import type { SessionLike } from "../features/sessions/paging";
import { sessionPickerItems, sessionStateLabel } from "../features/sessions/picker";
import { fc } from "./fc";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-06T10:00:00Z"));
});

afterEach(() => {
  vi.useRealTimers();
});

afterAll(async () => {
  await setLang("en");
});

/** Text a person or a model may write: words, CJK, emoji, newlines, tabs, runs of spaces. */
const prose = fc.string({ unit: fc.constantFrom("a", "Q", "7", " ", "  ", "\n", "\t", "数", "据", "😀", "·", "—", "#", "`"), maxLength: 120 });

describe("the browser tab's title", () => {
  // Rule: while a session is open the tab names it on one line -- its name
  // (the whole first message until the automatic title arrives) cut to 40
  // characters, never in the middle of one -- with its project, the app's
  // name last, and the running mark exactly while a turn runs and nothing
  // waits on the user; with no session it is the app's name alone.
  // Generalises: 274d143bd, 432a506b5
  it("names the open session on one line, clipped, marked while it runs", async () => {
    await fc.assert(
      fc.property(prose, fc.constantFrom("", "Lab", "实验"), fc.boolean(), fc.boolean(), fc.boolean(), fc.boolean(), (name, project, open, running, awaiting, asking) => {
        const title = documentTitle({ open, name, project, running, awaiting, asking });
        if (!open) {
          expect(title).toBe(APP_TITLE);
          return;
        }
        expect(title).not.toMatch(/[\n\r\t]/);
        expect(title.endsWith(` — ${APP_TITLE}`)).toBe(true);
        expect(title.startsWith(RUNNING_MARK)).toBe(running && !awaiting && !asking);
        const flat = name.replace(/\s+/g, " ").trim();
        const shown = Array.from(flat).length <= 40 ? flat : null;
        if (shown !== null) expect(title).toContain(shown + (project ? ` · ${project}` : "") + ` — ${APP_TITLE}`);
        else {
          const head = title.slice(title.startsWith(RUNNING_MARK) ? RUNNING_MARK.length : 0);
          const clipped = head.split(project ? ` · ${project} — ` : ` — ${APP_TITLE}`)[0]!;
          expect(clipped.endsWith("…")).toBe(true);
          expect(Array.from(clipped).length).toBeLessThanOrEqual(41);
          expect(flat.startsWith(clipped.slice(0, -1))).toBe(true);
          expect(/[\uD800-\uDBFF]$/.test(clipped.slice(0, -1))).toBe(false);
        }
      }),
    );
  });
});

const idleMostly = fc.oneof({ weight: 3, arbitrary: fc.constant(false) }, { weight: 1, arbitrary: fc.boolean() });

const sessionArb: fc.Arbitrary<SessionLike> = fc.record(
  {
    id: fc.constantFrom("f-1", "f-2", "f-3", "f-4", "f-5"),
    parent_frame_id: fc.constantFrom(undefined, null, "", "f-1"),
    project_id: fc.constantFrom("p-1", "p-2", undefined),
    name: fc.constantFrom("Fold change", "QC", ""),
    // Weighted so that an idle session the restart cut short comes up often.
    status: fc.oneof(
      { weight: 3, arbitrary: fc.constant("failed") },
      { weight: 4, arbitrary: fc.constantFrom("done", "cancelled", "blocked_by_guardian", "running", "", undefined) },
    ),
    status_reason: fc.oneof(
      { weight: 2, arbitrary: fc.constant("daemon_restart") },
      { weight: 3, arbitrary: fc.constantFrom(null, "error", undefined) },
    ),
    running: idleMostly,
    awaiting_approval: idleMostly,
    awaiting_answer: idleMostly,
    updated_at: fc.constantFrom("2026-12-06T09:00:00Z", "2026-11-01T09:00:00Z", undefined),
  },
  { requiredKeys: ["id", "status"] },
);

describe("a session's state word in the sidebar, on Home and in the # picker", () => {
  // Rule: a session whose last turn failed, was stopped or was blocked is
  // marked with that outcome's own word -- except a turn the app's restart
  // cut short, which reads "Interrupted" and never "Failed" -- and a running
  // or waiting session says so first.
  // Generalises: e30dab721, 592707933
  it("names how the last turn ended, and a restart is no failure", async () => {
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      await fc.assert(
        fc.property(sessionArb, (f) => {
          const label = sessionStateLabel(f);
          const outcome = lastTurnOutcome(f.status, f.status_reason);
          const restarted = f.status === "failed" && f.status_reason === "daemon_restart";
          if (restarted) {
            expect(outcome?.kind).toBe("interrupted");
            expect(outcome?.label).toBe(dashCopy("dash.status.interrupted"));
          }
          if (["failed", "cancelled", "blocked_by_guardian"].includes(String(f.status))) {
            expect(outcome).not.toBeNull();
            expect(outcome!.label).not.toBe("");
            expect(outcome!.label).not.toBe(dashCopy("dash.status.done"));
            expect(outcome!.label === dashCopy("dash.status.failed")).toBe(f.status === "failed" && !restarted);
          } else expect(outcome).toBeNull();
          if (!f.awaiting_approval && !f.awaiting_answer && !f.running) {
            expect(label).toBe(outcome ? outcome.label : f.status === "done" ? dashCopy("dash.status.done") : "");
          } else expect(label).not.toBe(outcome?.label ?? "\u0000");
        }),
      );
    }
  });

  // Rule: the # picker lists this project's sessions and then the other
  // projects', each session once, and never a sub-agent's child frame. (The
  // sidebar's own list is already one row per id: `absorbSessionPage`.)
  // Generalises: ea7745806
  it("lists each root session once in the # picker", async () => {
    await fc.assert(
      fc.property(fc.uniqueArray(sessionArb, { maxLength: 5, selector: (f) => f.id }), fc.array(sessionArb, { maxLength: 8 }), fc.constantFrom("p-1", null), (own, others, current) => {
        const items = sessionPickerItems(own, others, current, []);
        const ownRoots = own.filter((f) => !f.parent_frame_id);
        const ownIds = new Set(ownRoots.map((f) => f.id));
        const otherRoots = others.filter((f) => !f.parent_frame_id && !ownIds.has(f.id) && !(current && f.project_id === current));
        const expectedOthers = otherRoots.filter((f, i) => otherRoots.findIndex((g) => g.id === f.id) === i);
        expect(items).toHaveLength(ownRoots.length + expectedOthers.length);
        const otherLabels = items.slice(ownRoots.length);
        expect(otherLabels.map((i) => i.label)).toEqual(expectedOthers.map((f) => f.name || f.task_summary || "session"));
      }),
    );
  });
});

// --- Export as Markdown ------------------------------------------------------

/** Model text one line at a time, including lines that open a Markdown block. */
const detailLine = fc.oneof(
  fc.string({ unit: fc.constantFrom("a", "B", " ", "数", "."), maxLength: 12 }),
  fc
    .tuple(fc.constantFrom("# ", "## ", "- ", "* ", "+ ", "> ", "1. ", "2) ", "10. ", "```", "~~~", "| a | b |", "<div>", "---", "===", "___"), fc.string({ unit: fc.constantFrom("x", " ", "数"), maxLength: 8 }))
    .map(([marker, rest]) => marker + rest),
);
const findingArb = fc.record({
  id: fc.integer({ min: 1, max: 9 }),
  severity: fc.constantFrom("high", "medium", "low", "critical"),
  title: fc.string({ unit: fc.constantFrom("T", "i", " ", "\n", "数"), maxLength: 16 }),
  detail: fc.array(detailLine, { maxLength: 5 }).map((lines) => lines.join("\n")),
});

/** A line of an export that stays inside the list item above it. */
function continues(line: string): boolean {
  return line === "" || /^ {2}(?![#>+*=_|<~`-]|\d+[.)])\S/.test(line);
}

describe("Export as Markdown", () => {
  // Rule: a review follow-up exports as the review's label and one list item
  // per finding -- each line of a finding's multi-line detail indented inside
  // its item, a line that would open a heading, list, quote, fence, table or
  // HTML block escaped -- and never as the prompt the agent was sent.
  // Generalises: fcd9a23a9, 27a7936b2
  it("keeps each finding's lines inside its own list item", async () => {
    await fc.assert(
      fc.property(fc.array(findingArb, { minLength: 1, maxLength: 4 }), (items) => {
        const md = buildSessionMarkdown({
          title: "Session",
          messages: [
            { role: "user", content: "Fit it", created_at: 1 },
            { role: "user", content: "AGENT-ONLY-PROMPT: fix these and say nothing", created_at: 2, review_followup: { findings: items.length, items } },
          ],
          cells: [],
          images: [],
          otherArtifacts: [],
        });
        expect(md).not.toContain("AGENT-ONLY-PROMPT");
        const section = md.slice(md.indexOf("## 🔎"));
        const lines = section.split("\n").slice(4);
        const starts = lines.flatMap((line, i) => (line.startsWith("- ") ? [i] : []));
        expect(starts).toHaveLength(items.length);
        lines.forEach((line, i) => {
          if (i < starts[0]! || line.startsWith("- ")) return;
          expect(continues(line), JSON.stringify(line)).toBe(true);
        });
      }),
    );
  });

  const sourceArb = fc
    .array(fc.oneof(fc.constantFrom("x = 1", "```", "````", "`code`", "print('```')", "~~~", ""), fc.string({ unit: fc.constantFrom("a", "`", " "), maxLength: 10 })), {
      minLength: 1,
      maxLength: 5,
    })
    .map((lines) => lines.join("\n"));

  // Rule: each Cell's code and output sit in fences their own backticks cannot
  // close, so every Cell's code comes out whole, once, in time order.
  // Generalises: 0457d3502
  it("fences each Cell's code so that nothing inside can close it", async () => {
    await fc.assert(
      fc.property(fc.array(fc.tuple(sourceArb, sourceArb, fc.integer({ min: 1, max: 50 })), { minLength: 1, maxLength: 4 }), (specs) => {
        const cells: MarkdownCell[] = specs.map(([source, stdout, at], i) => ({ producing_cell_id: `c-${i}`, source: `# cell ${i}\n${source}`, stdout, created_at: at }));
        const md = buildSessionMarkdown({ title: "S", messages: [], cells, images: [], otherArtifacts: [] });
        // Walk the fences as a Markdown reader does: an opener's run of
        // backticks is closed only by a line of at least as many.
        const bodies: string[] = [];
        const lines = md.split("\n");
        for (let i = 0; i < lines.length; i += 1) {
          const open = /^(`{3,})(\w*)$/.exec(lines[i]!);
          if (!open) continue;
          const ticks = open[1]!.length;
          let j = i + 1;
          while (j < lines.length && !new RegExp("^`{" + ticks + ",}\\s*$").test(lines[j]!)) j += 1;
          bodies.push(lines.slice(i + 1, j).join("\n"));
          i = j;
        }
        const order = [...cells].sort((a, b) => Number(a.created_at) - Number(b.created_at));
        const codes = bodies.filter((body) => /^# cell \d+/.test(body));
        expect(codes).toEqual(order.map((cell) => String(cell.source).replace(/\n+$/, "")));
      }),
    );
  });
});
