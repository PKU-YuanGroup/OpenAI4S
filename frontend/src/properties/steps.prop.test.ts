import { afterAll, describe, expect, it } from "vitest";

import { setLang } from "../i18n/runtime";
import { declinedCell, declinedStep } from "../features/messages/declined";
import { restartedMeta, restartedStep } from "../features/send/restarted";
import { stepSummaryFromParts, stepSummaryText, stepTitleText } from "../features/send/step-title";
import { fc } from "./fc";

afterAll(async () => {
  await setLang("en");
});

/** `host_dispatch._plural`: "1 result", "2 results". */
function plural(n: number, word: string): string {
  return `${n} ${word}` + (n === 1 ? "" : "s");
}

/** English left in a Chinese line, other than the names it quotes. */
function english(text: string, allowed: readonly string[] = []): string[] {
  let rest = text;
  for (const name of allowed) rest = rest.split(name).join(" ");
  return rest.match(/[A-Za-z]{2,}/g) || [];
}

const countArb = fc.oneof(fc.constantFrom(0, 1, 2), fc.nat({ max: 5_000_000 }));

describe("step card titles and summaries in a Chinese UI", () => {
  // Rule: every count the host words with `_plural` -- in a title or a
  // summary, singular or plural, with or without thousands separators -- and
  // a paged read's line range read in Chinese on a Chinese page.
  // Generalises: 946258ea5, 6a3bab755, 7755bc92b, ba31053a6
  it("leaves no English in a counted title or summary, whatever the count", async () => {
    await setLang("zh");
    await fc.assert(
      fc.property(countArb, countArb, countArb, fc.boolean(), (n, a, b, grouped) => {
        const num = (x: number): string => (grouped ? x.toLocaleString("en-US") : String(x));
        for (const title of [`Checking ${plural(n, "DOI")}`, `Reading ${plural(n, "document")}`, `Asking you ${plural(n, "question")}`]) {
          expect(english(stepTitleText(title), ["DOI"]), title).toEqual([]);
        }
        for (const unit of ["result", "database", "change", "item", "step", "suggestion", "version", "env"]) {
          const summary = plural(n, unit).replace(String(n), num(n));
          expect(english(stepSummaryText(summary)), summary).toEqual([]);
        }
        for (const summary of [
          plural(n, "char").replace(String(n), num(n)) + " read",
          "helpers limited to " + plural(n, "domain"),
          `lines ${num(Math.min(a, b))}–${num(Math.max(a, b))} of ${num(Math.max(a, b, n))}`,
          `past the end (${plural(n, "line").replace(String(n), num(n))})`,
        ]) {
          expect(english(stepSummaryText(summary)), summary).toEqual([]);
        }
        for (const unit of ["result", "char", "database", "change", "item", "step", "suggestion", "version", "line", "env", "domain"]) {
          expect(english(stepSummaryFromParts([{ key: "count", n, unit }]) || "English"), unit).toEqual([]);
        }
      }),
    );
  });
});

// --- steps a restart or a Stop settled ---------------------------------------

const KINDS = ["cell", "code", "bash", "fetch", "search", "delegate", "read", "write", "plan", "skill", "env", "review", "question", "subagent-probe"];
const stepArb = fc.record(
  {
    kind: fc.oneof(
      { weight: 3, arbitrary: fc.constantFrom("review", "question") },
      { weight: 3, arbitrary: fc.constantFrom(...KINDS) },
      { weight: 1, arbitrary: fc.string({ maxLength: 8 }) },
    ),
    status: fc.constantFrom("cancelled", "error", "done", "failed", "running", undefined),
    output: fc.oneof(
      {
        weight: 6,
        arbitrary: fc.record(
          {
            reason: fc.oneof(
              { weight: 3, arbitrary: fc.constantFrom("daemon_restart", "turn_stopped") },
              { weight: 1, arbitrary: fc.constantFrom("user", undefined) },
            ),
            verdict: fc.constantFrom("unavailable", "fail", "pass", undefined),
            answers: fc.oneof(fc.constant(undefined), fc.array(fc.string({ maxLength: 4 }), { maxLength: 2 })),
            error: fc.constantFrom("The daemon restarted.", undefined),
          },
          { requiredKeys: ["reason"] },
        ),
      },
      { weight: 1, arbitrary: fc.constantFrom(null, "daemon_restart", 7) },
    ),
  },
  { requiredKeys: ["output"] },
);

describe("a step a restart or a Stop closed", () => {
  // Rule: any step a restart closed -- whatever its kind -- reads as closed by
  // the restart: a review that could not give its verdict, an unanswered
  // question, and every other step alike; an unanswered question a Stop
  // ended reads as stopped; nothing else, and nothing still running, does.
  // Generalises: c366a70dd, 4e1bc39b7, 14f21bde1
  it("names every step the restart closed, and only those", async () => {
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      await fc.assert(
        fc.property(stepArb, (step) => {
          const out = step.output && typeof step.output === "object" ? (step.output as Record<string, unknown>) : {};
          const answered = Array.isArray(out.answers) && out.answers.length > 0;
          let expected: string | null = null;
          if (step.status !== "running") {
            if (step.kind === "question" && out.reason === "turn_stopped" && !answered) expected = "stopped";
            else if (out.reason === "daemon_restart") {
              if (step.kind === "review") expected = out.verdict === "unavailable" ? "review" : null;
              else if (step.kind === "question") expected = Array.isArray(out.answers) ? null : "question";
              else expected = "step";
            }
          }
          const kind = restartedStep(step);
          expect(kind).toBe(expected);
          if (kind) {
            const meta = restartedMeta(kind);
            expect(meta).not.toMatch(/^restart\./);
            if (lang === "zh") expect(english(meta)).toEqual([]);
          }
        }),
      );
    }
  });
});

// --- a refusal is not a failure --------------------------------------------

const reasonArb = fc.oneof(
  fc.constantFrom("", "denied by user", "turn cancelled", "approval timed out", "use the copy.", "Blocked by rule: no network", "不行。"),
  // A reason ending in two periods ("wait..") is left out: the bash path drops
  // one closing period and the step keeps one, by design of both ends.
  fc
    .string({ unit: fc.constantFrom("a", "Z", " ", ":", "/", "-", "图", "."), maxLength: 30 })
    .filter((s) => !/[.。]\s*[.。]\s*$/.test(s)),
);

describe("a refused Host call", () => {
  // Rule: the same refusal reads the same on a step card and on the Cell
  // that raised it (the bash path drops a closing period, a Cell may carry a
  // traceback above it), and an operating-system PermissionError is never
  // taken for a refusal.
  // Generalises: 3f13dbaaf
  it("reads the same on a step and on the Cell that raised it", async () => {
    await fc.assert(
      fc.property(
        reasonArb,
        fc.constantFrom("RuntimeError: bash: ", "bash: ", "host.fetch error: ", "RuntimeError: host.web.search error: "),
        fc.boolean(),
        fc.boolean(),
        (reason, prefix, executed, traced) => {
          const step = declinedStep({ error: "Permission denied: " + reason });
          expect(step).not.toBeNull();
          const cellReason = reason.trim().replace(/[.。]\s*$/, "");
          const last = prefix + "Permission denied: " + cellReason + (executed ? "; command was not executed" : "");
          const cell = declinedCell((traced ? 'Traceback (most recent call last):\n  File "<cell 2>", line 1\n' : "") + last);
          expect(cell).toEqual(step);
          expect(declinedCell(`PermissionError: [Errno 13] Permission denied: '/data/${reason}'`)).toBeNull();
          expect(declinedStep({ error: `[Errno 13] Permission denied: '${reason}'` })).toBeNull();
        },
      ),
    );
  });
});
