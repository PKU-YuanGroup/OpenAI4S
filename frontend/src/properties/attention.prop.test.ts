import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

import { setLang } from "../i18n/runtime";
import { refreshAttention } from "../features/attention/api";
import { cardsFromItems, parseAttentionPage } from "../features/attention/parse";
import { attentionCards, resetAttentionState } from "../features/attention/state";
import { DOCKS } from "../features/attention/types";
import { resetStoreFields } from "../stores/signal-field";
import { fc } from "./fc";

beforeAll(async () => {
  await setLang("en");
  // The Home board is on screen and the page is visible: the board reads.
  vi.stubGlobal("document", {
    hidden: false,
    getElementById: (id: string) => (id === "dashboard" ? { classList: { contains: () => false } } : null),
  });
});

afterAll(() => {
  vi.unstubAllGlobals();
  resetAttentionState();
  resetStoreFields();
});

/** The fact kinds the server sends, and some it may send later. */
const KINDS = ["running", "queued", "approval", "question", "recovery", "blocked", "compute", "failed", "finished"];
const ENDINGS = new Set(["failed", "finished"]);

/** How an unread ended session's card names its ending, by the row's `state`. */
const ENDED_LABEL: Record<string, string> = {
  failed: "Failed, not seen yet",
  stopped: "Stopped, not seen yet",
  blocked: "Blocked, not seen yet",
  interrupted: "Interrupted, not seen yet",
};

type Row = {
  source_kind: string;
  source_id: string;
  state: string;
  severity: string;
  frame_id: string;
  title: string;
  target: { surface: string; dock: string; frame_id?: string };
};

const rowArb: fc.Arbitrary<Row> = fc
  .record({
    kind: fc.oneof({ weight: 6, arbitrary: fc.constantFrom(...KINDS) }, { weight: 1, arbitrary: fc.constantFrom("done", "idle") }),
    source: fc.constantFrom("f-1", "f-2", "f-3", "f-4"),
    state: fc.constantFrom("failed", "stopped", "blocked", "interrupted", "cancelled", ""),
    severity: fc.oneof({ weight: 6, arbitrary: fc.constantFrom("high", "medium", "low") }, { weight: 1, arbitrary: fc.constant("urgent") }),
    dock: fc.oneof({ weight: 6, arbitrary: fc.constantFrom(...DOCKS) }, { weight: 1, arbitrary: fc.constant("sidebar") }),
    targetFrame: fc.constantFrom(undefined, "", "same", "other"),
  })
  .map((r) => ({
    source_kind: r.kind,
    source_id: r.source,
    state: r.kind === "failed" ? r.state : r.kind,
    severity: r.severity,
    frame_id: r.source,
    title: `Session ${r.source}`,
    target: {
      surface: "session",
      dock: r.dock,
      ...(r.targetFrame === undefined ? {} : { frame_id: r.targetFrame === "same" ? r.source : r.targetFrame === "other" ? "f-9" : "" }),
    },
  }));

/** Whether a row is a fact the board can open: a known kind, level and dock, aimed at its own session. */
function opens(row: Row): boolean {
  const aim = row.target.frame_id;
  return (
    KINDS.includes(row.source_kind) &&
    ["high", "medium", "low"].includes(row.severity) &&
    (DOCKS as readonly string[]).includes(row.target.dock) &&
    (!aim || aim === row.frame_id)
  );
}

describe("the Home board's Needs attention cards", () => {
  // Rule: the board lists each fact once (the newest row of it), only what
  // waits on a person -- never a running or queued session, a remote job
  // only when it is urgent -- with every decision above the cards that
  // report how a turn ended, each group newest first; an ended session's
  // card says how it ended (failed, stopped, blocked, interrupted).
  // Generalises: c9269c627, 3a588c2f3, 53fc96c1a, 56b173d71
  it("lists each decision once, above the turns that ended, and names how each ended", async () => {
    await fc.assert(
      fc.asyncProperty(fc.array(rowArb, { maxLength: 10 }), async (rows) => {
        resetAttentionState();
        vi.stubGlobal(
          "fetch",
          vi.fn(async () => ({
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ items: rows, next_cursor: null, has_more: false }),
          })),
        );
        await refreshAttention();

        const seen = new Set<string>();
        const kept: Row[] = [];
        for (const row of rows) {
          if (!opens(row)) continue;
          const key = row.source_kind + " " + row.source_id;
          if (seen.has(key)) continue;
          seen.add(key);
          if (row.source_kind === "running" || row.source_kind === "queued") continue;
          if (row.source_kind === "compute" && row.severity !== "high") continue;
          kept.push(row);
        }
        const expected = [...kept.filter((r) => !ENDINGS.has(r.source_kind)), ...kept.filter((r) => ENDINGS.has(r.source_kind))];

        const board = attentionCards.value;
        expect(board.map((card) => `${card.sourceKind} ${card.sourceId}`)).toEqual(
          expected.map((row) => `${row.source_kind} ${row.source_id}`),
        );
        for (const card of board) {
          if (card.sourceKind === "failed") expect(card.kindLabel).toBe(ENDED_LABEL[card.state] ?? ENDED_LABEL.failed);
          if (card.sourceKind === "finished") expect(card.kindLabel).toBe("Finished, not opened yet");
        }
      }),
    );
  });
});

describe("a needs-you card's stuck line", () => {
  // Rule: a card waiting on a person names the step it is stuck on -- an
  // approval's tool and its target, a question's topic -- and only the app's
  // own question carries the app's mark, through the page parse and the card
  // parse alike.
  // Generalises: 1e8b58250, 58fb9e04f, 20fd16761
  it("names what an approval or a question waits on, and marks only the app's own question", async () => {
    const now = 1_800_000_000_000;
    const stepArb = fc.record(
      {
        tool: fc.constantFrom("web_fetch", "bash", "env_setup", "call_mcp_tool", "delegate_task", "my_tool.v2"),
        target: fc.stringMatching(/^[a-z]{3,10}\.(?:org|gov|io)$/),
        asked_by_app: fc.boolean(),
      },
      { requiredKeys: ["tool"] },
    );
    const card = (row: Record<string, unknown>) => cardsFromItems(parseAttentionPage({ items: [row] }).items, { now })[0];
    // A language switch repaints the page's static text: give it a page to repaint.
    const board = globalThis.document;
    vi.stubGlobal("document", { ...board, querySelectorAll: () => [] });
    try {
      for (const lang of ["en", "zh"] as const) {
        await setLang(lang);
        await fc.assert(
          fc.property(
            fc.constantFrom("approval", "question"),
            fc.option(stepArb, { nil: undefined }),
            fc.integer({ min: 0, max: 3 * 86_400_000 }),
            (kind, step, waited) => {
              const row = {
                source_kind: kind,
                source_id: "s-1",
                state: kind,
                severity: "high",
                frame_id: "f-1",
                title: "Session f-1",
                updated_at: now - waited,
                target: { surface: "session", dock: "conversation" },
              };
              const generic = card(row)!.stuckLabel;
              const shown = card(step ? { ...row, step } : row)!;
              expect(shown.stuckLabel).not.toBe("");
              if (step?.target) expect(shown.stuckLabel).toContain(step.target);
              if (step && (kind === "approval" || step.target)) expect(shown.stuckLabel).not.toBe(generic);
              expect(!!shown.askedByApp).toBe(kind === "question" && step?.asked_by_app === true);
            },
          ),
        );
      }
    } finally {
      await setLang("en");
      vi.stubGlobal("document", board);
    }
  });
});
