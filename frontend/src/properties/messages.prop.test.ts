import { afterAll, describe, expect, it, vi } from "vitest";

import { setLang, t } from "../i18n/runtime";
import { historyT } from "../features/messages/copy";
import {
  continuePrompt,
  failureCodeHint,
  failureMeta,
  isContinuePrompt,
} from "../features/messages/failure";
import {
  MIN_GROUP,
  groupSpans,
  groupSummary,
  groupSummaryText,
  type CardStatus,
  type TurnItem,
} from "../features/messages/stepGroup";
import { failureHint } from "../features/send/turn";
import { fc } from "./fc";

afterAll(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

/** Just enough of an element for the failure bubble: its own text, then its buttons. */
class FakeEl {
  className = "";
  type = "";
  onclick: unknown = null;
  dataset: Record<string, string> = {};
  children: FakeEl[] = [];
  private own = "";
  constructor(readonly tag: string) {}
  get textContent(): string {
    return [this.own, ...this.children.map((child) => child.textContent)].filter(Boolean).join(" ");
  }
  set textContent(value: string) {
    this.own = value;
    this.children = [];
  }
  appendChild(child: FakeEl): FakeEl {
    this.children.push(child);
    return child;
  }
  /** Children with class `cls` (the bubble's buttons are its direct children). */
  withClass(cls: string): FakeEl[] {
    return this.children.filter((child) => child.className.split(/\s+/).includes(cls));
  }
}

const KINDS = ["cell", "bash", "search", "fetch", "files", "edit", "artifact", "skill", "env", "mcp", "subagent", "weird"];

const cardArb: fc.Arbitrary<TurnItem> = fc.record({
  type: fc.constant("card" as const),
  kind: fc.constantFrom(...KINDS),
  status: fc.constantFrom<CardStatus>("done", "done", "failed", "declined", "running"),
});

const itemArb: fc.Arbitrary<TurnItem> = fc.oneof(
  { weight: 5, arbitrary: cardArb },
  { weight: 2, arbitrary: fc.constant<TurnItem>({ type: "empty" }) },
  { weight: 2, arbitrary: fc.constant<TurnItem>({ type: "progress" }) },
  { weight: 2, arbitrary: fc.constant<TurnItem>({ type: "other" }) },
);

/** A turn: single items, and now and then a narrated run (progress, blank prose, three cards). */
const turnArb: fc.Arbitrary<TurnItem[]> = fc
  .array(
    fc.oneof(
      { weight: 6, arbitrary: itemArb.map((item) => [item]) },
      {
        weight: 1,
        arbitrary: fc
          .tuple(cardArb, cardArb, cardArb)
          .map((cards): TurnItem[] => [{ type: "progress" }, { type: "empty" }, ...cards]),
      },
    ),
    { maxLength: 10 },
  )
  .map((chunks) => chunks.flat());

/** What one part of the summary counts: its number, or one when it says so in words. */
function partCount(part: string): number {
  const digits = /\d+/.exec(part);
  return digits ? Number(digits[0]) : 1;
}

describe("a turn's steps folded under one row", () => {
  // Rule: every run of three or more cards, with only empty or progress-only
  // prose between them, is one group, and nothing else is: a group never
  // takes the model's words or what follows its last card, takes the
  // progress block just before its first card, and its row adds up -- the
  // kinds it names (most frequent first, at most three, the rest "other")
  // count every card, beside the step total and the failed and declined
  // counts; inside a sentence it reads in lower case.
  // Generalises: 234a38ed2, 499bc837e
  it("groups each run of three or more cards, and its row adds up", async () => {
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      await fc.assert(
        fc.property(turnArb, (items) => {
          const spans = groupSpans(items);
          // The runs, by the model's words that split them.
          const runs: number[][] = [[]];
          items.forEach((item, i) => {
            if (item.type === "other") runs.push([]);
            else if (item.type === "card") runs[runs.length - 1]!.push(i);
          });
          expect(spans.map((span) => span.cards)).toEqual(runs.filter((run) => run.length >= MIN_GROUP));

          let after = -1;
          for (const span of spans) {
            expect(span.start).toBeGreaterThan(after);
            after = span.end;
            const first = span.cards[0]!;
            expect(span.end).toBe(span.cards[span.cards.length - 1]);
            let lead = first - 1;
            while (lead >= 0 && items[lead]!.type === "empty") lead -= 1;
            expect(span.start).toBe(lead >= 0 && items[lead]!.type === "progress" ? lead : first);

            const cards = span.cards.map((i) => items[i] as { kind: string; status: CardStatus });
            const summary = groupSummary(cards);
            const parts = summary.what.split(lang === "zh" ? "、" : ", ");
            expect(parts.length).toBeLessThanOrEqual(4);
            expect(parts.reduce((sum, part) => sum + partCount(part), 0)).toBe(cards.length);
            const named = parts.filter((part) => !/other|其他/.test(part)).map(partCount);
            for (let i = 1; i < named.length; i += 1) expect(named[i]).toBeLessThanOrEqual(named[i - 1]!);
            expect(summary.steps).toBe(historyT("stepGroup.steps", cards.length));
            expect(summary.steps).toContain(String(cards.length));
            const failed = cards.filter((card) => card.status === "failed").length;
            const declined = cards.filter((card) => card.status === "declined").length;
            expect(summary.failed).toBe(failed ? historyT("stepGroup.failed", failed) : "");
            expect(summary.declined).toBe(declined ? historyT("stepGroup.declined", declined) : "");
            expect(groupSummaryText(summary).split(" · ")).toEqual(
              [summary.what, summary.steps, summary.failed, summary.declined].filter(Boolean),
            );
            if (lang === "en") {
              expect(summary.what[0]).toBe(summary.what[0]!.toUpperCase());
              const inSentence = groupSummary(cards, false).what;
              expect(inSentence[0]).toBe(inSentence[0]!.toLowerCase());
            }
          }
        }),
      );
    }
  });
});

const RECOVERABLE = [
  "llm_stream_timeout",
  "llm_stream_interrupted",
  "llm_deadline_exceeded",
  "llm_response_too_large",
  "no_progress",
  "kernel_execution_failed",
];
const SETUP = [
  "llm_no_credential",
  "llm_auth_rejected",
  "llm_quota_exhausted",
  "llm_model_not_found",
  "llm_network",
  "llm_authentication_failed",
  "llm_access_denied",
  "llm_model_unavailable",
  "llm_request_target_not_found",
  "llm_endpoint_unreachable",
];
const PASSING = ["llm_rate_limited", "llm_request_burst", "llm_upstream_overloaded"];

describe("a failed turn's way out", () => {
  // Rule: a failed turn's bubble offers the one way out its failure has --
  // Continue after a stop that kept its work (kernel deaths included), Retry
  // after a lost connection, the model settings for a failure fixed there --
  // and never two buttons that submit a turn; it does not repeat a cause its
  // own sentence already gives; it quotes a support id once; the status
  // line under a bubble that offers Continue or the model settings adds
  // nothing to it; and the text Continue sends, in the page's language, is
  // known as the button's in either language, never as the user's words.
  // Generalises: 86e3ba869, e9f89c258, 7afe43b0a, e83544d5a, 2db0da6d7, 8d9bdb036, 0fbc05831, 1bf4c79be, 5f759dc0a
  it("offers the one way out a failure has, and says each thing once", async () => {
    vi.stubGlobal("document", { createElement: (tag: string) => new FakeEl(tag), querySelectorAll: () => [] });
    try {
      for (const lang of ["en", "zh"] as const) {
        await setLang(lang);
        const sent = continuePrompt();
        expect(/[A-Za-z]/.test(sent)).toBe(lang === "en");
        for (const other of ["en", "zh"] as const) {
          await setLang(other);
          expect(isContinuePrompt(sent)).toBe(true);
          expect(isContinuePrompt(` ${sent}\n`)).toBe(true);
        }
        await setLang(lang);
        await fc.assert(
          fc.property(
            fc.constantFrom(...RECOVERABLE, ...SETUP, ...PASSING, "boom", "", undefined),
            fc.boolean(),
            fc.option(fc.stringMatching(/^req_[a-z0-9]{4,120}$/), { nil: undefined }),
            fc.string({ maxLength: 40 }),
            (code, committed, requestId, typed) => {
              expect(isContinuePrompt(typed)).toBe(typed.trim() === continuePrompt().trim() && typed.trim() !== "");
              const box = failureMeta({ code, output_committed: committed, request_id: requestId }) as unknown as FakeEl;
              const recoverable = RECOVERABLE.includes(String(code));
              if (recoverable || SETUP.includes(String(code))) {
                expect(failureHint({ code, output_committed: committed, request_id: requestId }, true)).toBe("");
              }
              expect(box.withClass("turn-continue").length).toBe(recoverable || code === "llm_network" ? 1 : 0);
              expect(box.withClass("turn-retry").length).toBe(code === "llm_network" ? 1 : 0);
              expect(box.withClass("turn-open-models").length).toBe(SETUP.includes(String(code)) ? 1 : 0);
              const text = box.textContent || "";
              const own = failureCodeHint(code);
              if (recoverable || SETUP.includes(String(code))) {
                expect(own).not.toBe("");
                expect(text).not.toContain(own);
              } else if (PASSING.includes(String(code))) expect(text.split(own).length - 1).toBe(1);
              expect(text.includes(t("turn.failedCommitted"))).toBe(committed && !recoverable);
              if (requestId) {
                const quoted = t("turn.supportId", requestId.slice(0, 96));
                expect(text.split(quoted).length - 1).toBe(1);
              } else expect(text).not.toContain(t("turn.supportId", ""));
            },
          ),
        );
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
