import { afterAll, describe, expect, it } from "vitest";

import { t } from "../i18n";
import { setLang } from "../i18n/runtime";
import {
  planCardLabels,
  planConfLevel,
  planConfText,
  planPoints,
  planStepSettled,
  planStepView,
  planT,
} from "../features/send/plan";
import { planChipLabel } from "../features/send/planChip";
import { fc } from "./fc";

const LANGS = ["en", "zh"] as const;

afterAll(async () => {
  await setLang("en");
});

/** A step status as stored rows carry it: the five the server writes, and what older or broken rows hold. */
const stepStatusArb = fc.oneof(
  { weight: 8, arbitrary: fc.constantFrom("pending", "in_progress", "completed", "failed", "skipped") },
  { weight: 1, arbitrary: fc.constantFrom(undefined, "", "running", "COMPLETED") },
);
const stepsArb = fc.array(
  stepStatusArb.map((status) => (status === undefined ? {} : { status })),
  { maxLength: 8 },
);
const planStatusArb = fc.constantFrom("draft", "executing", "completed", "failed", "paused", "discarded", "weird");

describe("a plan's card, chip and step rows", () => {
  // Rule: a plan is called complete -- on the card and in the header chip --
  // only when its status is completed and every one of its steps is settled
  // (completed, failed or skipped); a step drawn as in progress pulses only
  // while the plan is executing.
  // Generalises: 6721aa36a, 4e72d3c3e
  it("calls a plan complete only when every step is settled", async () => {
    for (const lang of LANGS) {
      await setLang(lang);
      await fc.assert(
        fc.property(stepsArb, planStatusArb, (steps, st) => {
          const allSettled = steps.every((s) => planStepSettled(s.status));
          const labels = planCardLabels(steps, st);
          const complete = labels.eyebrow === t("plan.eyebrow.completed") || labels.statusCls === "completed";
          expect(complete).toBe(st === "completed" && allSettled);
          if (st === "completed" && !allSettled) {
            expect(labels.eyebrow).toBe(planT("plan.eyebrow.unconfirmed"));
            expect(labels.statusCls).toBe("unconfirmed");
          }
          const chip = planChipLabel({ steps }, st);
          if (st === "discarded") {
            expect(chip).toBeNull();
          } else {
            const done = steps.filter((s) => s.status === "completed").length;
            const doneWord = planChipLabel({ steps: [{ status: "completed" }] }, "completed")!.long.replace("(1/1)", "").replace("（1/1）", "");
            expect(chip!.long.startsWith(doneWord)).toBe(st === "completed" && allSettled);
            if (st === "completed") expect(chip!.short).toBe(`${done}/${steps.length}`);
          }
          for (const s of steps) {
            const view = planStepView(s.status, st);
            const pulses = view.cls === "in_progress";
            expect(pulses).toBe(s.status === "in_progress" && st === "executing");
          }
        }),
      );
    }
  });

});

// --- scope, risks and decisions: one point per line -------------------------

const WORDS = ["reads", "the", "effect", "sample", "model", "weak", "data", "signal", "cells", "dose", "are", "may", "miss"];
const CAPITALS = ["Effect", "Samples", "The", "Weak", "Cells", "HeLa", "Batch", "Results", "Smith", "Census"];
const word = fc.constantFrom(...WORDS);
const decimal = fc
  .tuple(fc.integer({ min: 0, max: 99 }), fc.integer({ min: 0, max: 999 }), fc.constantFrom("", "%", "-fold"))
  .map(([a, b, unit]) => `${a}.${b}${unit}`);
/** Tokens with a period inside a sentence that end no sentence. */
const abbreviation = fc
  .tuple(
    fc.constantFrom("e.g.", "i.e.", "et al.", "cf.", "vs.", "approx.", "Fig.", "Figs.", "Eq.", "Ref.", "Suppl.", "Sec.", "Dr.", "Prof.", "J.", "U.S."),
    fc.oneof(fc.constantFrom(...CAPITALS), fc.integer({ min: 1990, max: 2030 }).map((y) => `(${y})`)),
  )
  .map(([abbr, next]) => `${abbr} ${next}`);
const inner = fc.array(fc.oneof({ weight: 4, arbitrary: word }, { weight: 2, arbitrary: decimal }, { weight: 1, arbitrary: abbreviation }), {
  minLength: 1,
  maxLength: 8,
});
/** One sentence: a capitalised start, words, numbers and abbreviations, a closing period. */
const sentence = fc
  .tuple(fc.constantFrom(...CAPITALS), inner, word)
  .map(([first, middle, last]) => `${first} ${middle.join(" ")} ${last}.`);
/** A point as a list item: it may open with a number such as 0.5 or 12.25, which is not a list marker. */
const listItem = fc
  .tuple(fc.oneof(decimal, fc.constantFrom(...CAPITALS)), inner)
  .map(([first, rest]) => `${first} ${rest.join(" ")}`);

describe("a plan's scope and risk points", () => {
  // Rule: points given as a list keep their text, a leading decimal included
  // (0.5 is a number, not the list marker "0."); a one-paragraph text is cut
  // after each sentence and nowhere else -- not after "et al.", "e.g.",
  // "Fig." or an initial.
  // Generalises: eedabdfa5, 5b2a0aa75
  it("keeps every point's words and numbers and cuts only between sentences", async () => {
    await fc.assert(
      fc.property(fc.array(listItem, { minLength: 1, maxLength: 6 }), fc.array(sentence, { minLength: 1, maxLength: 6 }), (items, sentences) => {
        expect(planPoints(items)).toEqual(items.map((item) => item.trim()));
        expect(planPoints(sentences.join(" "))).toEqual(sentences);
        expect(planPoints(sentences.join("\n"))).toEqual(sentences);
      }),
    );
  });
});

describe("a plan's confidence badge", () => {
  const confidenceArb = fc.oneof(
    fc.double({ min: -1, max: 2, noNaN: true }),
    fc.double({ min: 0, max: 1, noNaN: true }).map((n) => String(n)),
    fc
      .tuple(fc.constantFrom("high", "medium", "low"), fc.constantFrom("", " ", "  "), fc.boolean())
      .map(([w, pad, upper]) => pad + (upper ? w.toUpperCase() : w) + pad),
  );

  // Rule: a stored level (any case, any padding) or a number is worded in the
  // page's language, and the words name the same level as the badge's colour.
  // Generalises: b8220cdf9
  it("words a level or a number in the page's language, as the badge's level", async () => {
    for (const lang of LANGS) {
      await setLang(lang);
      await fc.assert(
        fc.property(confidenceArb, (c) => {
          const text = planConfText(c);
          expect(text).toBe(planT("plan.conf." + planConfLevel(c)));
          if (lang === "zh") expect(text).not.toMatch(/[A-Za-z]/);
        }),
      );
    }
  });
});
