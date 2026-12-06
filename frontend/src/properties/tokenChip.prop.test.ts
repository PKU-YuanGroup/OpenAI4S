import { afterAll, describe, expect, it, vi } from "vitest";

import { setLang } from "../i18n/runtime";
import { HEAVY_TURN_TOKENS, formatTokens, refreshSessionUsage } from "../features/send/progress";
import { S } from "../features/timeline/s";
import { currentId } from "../stores/session";
import { resetStoreFields } from "../stores/signal-field";
import { running } from "../stores/stream";
import { actionTimeline } from "../stores/timeline";
import { fc } from "./fc";

/** The header chip's stand-in: text, child spans, classes and a title. */
class FakeNode {
  private text = "";
  children: FakeNode[] = [];
  className = "";
  title = "";
  get textContent(): string {
    return this.text + this.children.map((child) => child.textContent).join("");
  }
  set textContent(value: string) {
    this.text = value;
    this.children = [];
  }
  appendChild(child: FakeNode): FakeNode {
    this.children.push(child);
    return child;
  }
  private classes = new Set<string>(["hidden"]);
  classList = {
    add: (name: string) => this.classes.add(name),
    remove: (name: string) => this.classes.delete(name),
    toggle: (name: string, on?: boolean) => {
      const next = on ?? !this.classes.has(name);
      if (next) this.classes.add(name);
      else this.classes.delete(name);
      return next;
    },
    contains: (name: string) => this.classes.has(name),
  };
}

afterAll(() => {
  vi.unstubAllGlobals();
  resetStoreFields();
});

type Call = { kind: string; input: number; cached: number; output: number };

const callArb: fc.Arbitrary<Call> = fc
  .record({
    kind: fc.constantFrom("code", "native_tools", "finalize", "no_action"),
    input: fc.nat({ max: 120_000 }),
    cachedPercent: fc.nat({ max: 100 }),
    output: fc.nat({ max: 6_000 }),
  })
  .map(({ cachedPercent, ...call }) => ({ ...call, cached: Math.floor((call.input * cachedPercent) / 100) }));

/** A turn: the user's row, its model calls, and maybe the closing row. */
const turnArb = fc.record({ calls: fc.array(callArb, { maxLength: 4 }), closed: fc.boolean() });

const caseArb = fc.record({
  turns: fc.array(turnArb, { maxLength: 4 }),
  /** Rows after the last turn's own that carry no turn id (a note). */
  trailing: fc.nat({ max: 2 }),
  /** How many leading rows the loaded window leaves out. */
  cut: fc.nat({ max: 14 }),
  /** Pages before the first modelled turn exist on the server. */
  olderPages: fc.boolean(),
  sameSession: fc.oneof({ weight: 4, arbitrary: fc.constant(true) }, { weight: 1, arbitrary: fc.constant(false) }),
  frameIn: fc.oneof(fc.constant(0), fc.nat({ max: 1_500_000 })),
  frameOut: fc.oneof(fc.constant(0), fc.nat({ max: 60_000 })),
  running: fc.boolean(),
});

const sum = (calls: Call[], pick: (call: Call) => number) => calls.reduce((n, call) => n + pick(call), 0);

describe("the session header's token chip", () => {
  // Rule: the chip's figures add up from the session's own timeline -- the
  // latest turn's figure is that whole turn's model calls (input + output,
  // counted, with new input = input - cached) or nothing when its start is
  // not loaded; the session figure is never below the turn it contains; the
  // tooltip splits the session's use only from its whole, own timeline; and
  // the chip is amber, saying why, exactly while a turn past 200k runs.
  // Generalises: 2bda68dac, 983fa962e, f6f5b34cf, 41ede316a, ff89e6c98
  it("adds up from the session's own timeline and warns only while a heavy turn runs", async () => {
    await setLang("en");
    await fc.assert(
      fc.asyncProperty(caseArb, async (c) => {
        resetStoreFields();
        S.executionQueue = null;
        const chip = new FakeNode();
        vi.stubGlobal("document", {
          getElementById: (id: string) => (id === "session-usage" ? chip : null),
          createElement: () => new FakeNode(),
          querySelectorAll: () => [],
        });
        vi.stubGlobal(
          "fetch",
          vi.fn(async () => ({
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ id: "f-u", input_tokens: c.frameIn, output_tokens: c.frameOut }),
          })),
        );

        // The timeline the turns make, and where each turn's user row sits.
        const rows: Array<Record<string, unknown>> = [];
        const starts: number[] = [];
        c.turns.forEach((turn, index) => {
          const turnId = `turn-${index}`;
          starts.push(rows.length);
          rows.push({ turn_id: turnId, kind: "user" });
          for (const call of turn.calls) {
            rows.push({
              turn_id: turnId,
              kind: call.kind,
              usage: { input_tokens: call.input, cache_read: call.cached, output_tokens: call.output },
            });
          }
          if (turn.closed) rows.push({ turn_id: turnId, kind: "terminal" });
        });
        for (let i = 0; i < c.trailing; i += 1) rows.push({ kind: "note" });
        const cut = Math.min(c.cut, rows.length);
        const hasEarlier = cut > 0 || c.olderPages;
        actionTimeline.value = {
          root_frame_id: c.sameSession ? "f-u" : "f-other",
          has_earlier: hasEarlier,
          groups: rows.slice(cut),
        };
        currentId.value = "f-u";
        running.value = c.running;

        await refreshSessionUsage();

        // The spec, from the turns themselves.
        const last = c.turns.length - 1;
        const lastCalls = last >= 0 ? c.turns[last]!.calls : [];
        const lastVisible = last >= 0 && rows.slice(cut).some((row) => row.turn_id === `turn-${last}`);
        const lastWhole = lastVisible && (!hasEarlier || cut <= starts[last]!);
        const turnTotal = sum(lastCalls, (call) => call.input + call.output);
        const turnShown = c.sameSession && lastWhole && turnTotal > 0;
        const session = Math.max(c.frameIn + c.frameOut, turnShown ? turnTotal : 0);
        const heavy = c.running && turnShown && turnTotal > HEAVY_TURN_TOKENS;

        expect(chip.classList.contains("hidden")).toBe(session === 0);
        const figures = turnShown
          ? `${formatTokens(session)} tokens · +${formatTokens(turnTotal)} this turn`
          : `${formatTokens(session)} tokens`;
        expect(chip.textContent).toBe(heavy ? `${figures} · over 200k tokens this turn` : figures);
        expect(chip.classList.contains("heavy")).toBe(heavy);
        expect(chip.title.startsWith("This turn has used more than 200k tokens.")).toBe(heavy);

        const all = c.turns.flatMap((turn) => turn.calls);
        const whole = c.sameSession && !hasEarlier && sum(all, (call) => call.input + call.output) > 0;
        if (whole) {
          const fresh = sum(all, (call) => call.input - call.cached);
          const cached = sum(all, (call) => call.cached);
          const output = sum(all, (call) => call.output);
          expect(chip.title).toContain(
            `${fresh.toLocaleString()} new input · ${cached.toLocaleString()} cached input · ${output.toLocaleString()} output`,
          );
        } else {
          expect(chip.title).toContain(`${c.frameIn.toLocaleString()} in · ${c.frameOut.toLocaleString()} out`);
        }
        if (turnShown) {
          const n = lastCalls.length;
          const calls = n === 1 ? "1 model call · " : n > 1 ? `${n} model calls · ` : "";
          const fresh = sum(lastCalls, (call) => call.input - call.cached);
          expect(chip.title).toContain(`The latest turn: ${calls}${fresh.toLocaleString()} new input · `);
        } else expect(chip.title).not.toContain("The latest turn");
      }),
    );
  });
});
