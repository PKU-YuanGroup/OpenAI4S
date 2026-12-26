import { afterAll, describe, expect, it } from "vitest";

import { planModePayload, setLang } from "../i18n/runtime";
import { chatCells, type StoredCell } from "../features/messages/cellCard";
import { messages, setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { interleaveHistory, renderStored, type StoredMessage } from "../features/messages/list";
import { fc } from "./fc";

afterAll(async () => {
  await setLang("en");
});

type Shown = { cell: StoredCell; restarted: boolean };

/**
 * The Cells an agent turn ran, in order, each with the kernel generation it
 * ran in; `restarted` is whether that language's kernel was restarted since
 * the previous Cell of the same language.
 */
const shownArb = fc
  .array(
    fc.record({
      origin: fc.constantFrom("agent", "example"),
      language: fc.constantFrom("python", "r"),
      restart: fc.boolean(),
      id: fc.constantFrom("c-", "exec-"),
    }),
    { maxLength: 10 },
  )
  .map((runs) => {
    const generation: Record<string, number> = {};
    const seen = new Set<string>();
    return runs.map((run, i): Shown => {
      const restarted = run.restart && seen.has(run.language);
      if (restarted || !(run.language in generation)) generation[run.language] = (generation[run.language] ?? 0) + 1;
      seen.add(run.language);
      return {
        cell: {
          origin: run.origin,
          producing_cell_id: `${run.id}${i}`,
          started_at: 1000 + i,
          language: run.language,
          kernel_id: `k-${run.language}`,
          generation_id: `${run.language}-g${generation[run.language]}`,
        },
        restarted,
      };
    });
  });

/** Rows the conversation never drew a card for, each from its own kernel generation. */
const noiseArb = fc.oneof(
  // A background job: its own kernel, an exec- id.
  fc.record({
    origin: fc.constant("agent"),
    producing_cell_id: fc.stringMatching(/^exec-bg[0-9]{1,3}$/),
    started_at: fc.integer({ min: 1, max: 5000 }),
    language: fc.constant("python"),
    kernel_id: fc.constantFrom("python-background", "k-background"),
    generation_id: fc.stringMatching(/^bg-[a-z]{3}$/),
    status: fc.constantFrom("running", "ok", "error", "interrupted"),
  }),
  // A Notebook REPL cell, or a row whose origin is unknown.
  fc.record({
    origin: fc.constantFrom("repl", "user", undefined, ""),
    producing_cell_id: fc.stringMatching(/^c-n[0-9]{1,3}$/),
    started_at: fc.integer({ min: 1, max: 5000 }),
    language: fc.constantFrom("python", "r"),
    generation_id: fc.stringMatching(/^n-[a-z]{3}$/),
  }),
  // An agent cell a daemon recorded without a start time or an id.
  fc.record({
    origin: fc.constant("agent"),
    producing_cell_id: fc.constantFrom("c-old", undefined, 7),
    started_at: fc.constantFrom(0, undefined, -1, "never"),
    language: fc.constant("python"),
    generation_id: fc.stringMatching(/^o-[a-z]{3}$/),
  }),
  fc.constantFrom(null, 3, "cell"),
);

/** `shown` with each noise row inserted at its chosen position. */
function withNoise(shown: Shown[], noise: Array<[unknown, number]>): unknown[] {
  const out: unknown[] = shown.map((s) => s.cell);
  for (const [row, at] of noise) out.splice(at % (out.length + 1), 0, row);
  return out;
}

describe("the Cells a reopened conversation shows", () => {
  // Rule: the conversation shows a card for exactly the agent's and the
  // example's timed Cells, in the order they ran -- never a background job, a
  // Notebook cell or an unplaceable row -- and marks a card "kernel
  // restarted" exactly when its language's kernel restarted since the
  // previous card of that language.
  // Generalises: 50a1b575d, 02f1f407d, 1ece7957b
  it("shows the agent's and the example's Cells once each, marking each restart", async () => {
    await fc.assert(
      fc.property(shownArb, fc.array(fc.tuple(noiseArb, fc.nat()), { maxLength: 6 }), (shown, noise) => {
        const cells = chatCells(withNoise(shown, noise));
        expect(cells.map((c) => c.producing_cell_id)).toEqual(shown.map((s) => s.cell.producing_cell_id));
        expect(cells.map((c) => !!c.kernel_restarted)).toEqual(shown.map((s) => s.restarted));
      }),
    );
  });
});

describe("a reopened transcript's order", () => {
  // Rule: a reopened transcript holds every stored message, step, approval
  // and chat Cell exactly once, in time order; on a tie a Cell comes first,
  // then the step, then the approval it asked for, then the prose, and rows
  // of one kind keep their stored order.
  // Generalises: 22216b49b
  it("keeps every message, step, approval and Cell once, in time order", async () => {
    const at = fc.integer({ min: 1, max: 4 }).map((s) => s * 1000);
    const iso = (ms: number) => new Date(ms).toISOString();
    await fc.assert(
      fc.property(
        fc.array(at, { maxLength: 6 }),
        fc.array(at, { maxLength: 6 }),
        fc.array(at, { maxLength: 4 }),
        fc.array(at, { maxLength: 4 }),
        (msgAt, stepAt, approvalAt, cellAt) => {
          const msgs = msgAt.map((ms, i): StoredMessage => ({ role: i % 2 ? "assistant" : "user", content: `m${i}`, created_at: iso(ms) }));
          const steps = stepAt.map((ms, i) => ({ created_at: ms, seq: i + 1, id: `s${i}` }));
          const approvals = approvalAt.map((ms, i) => ({ created_at: iso(ms), decision_id: `d${i}` }));
          const cells = cellAt.map((ms, i) => ({ origin: "agent", producing_cell_id: `c-${i}`, started_at: ms }));
          const items = interleaveHistory(msgs, steps, approvals, cells);
          const rank: Record<string, number> = { cell: 0, step: 1, perm: 2, msg: 3 };
          const expected = [
            ...cells.map((v, i) => ({ t: v.started_at, kind: "cell", v, i })),
            ...steps.map((v, i) => ({ t: v.created_at, kind: "step", v, i })),
            ...approvals.map((v, i) => ({ t: approvalAt[i]!, kind: "perm", v, i })),
            ...msgs.map((v, i) => ({ t: msgAt[i]!, kind: "msg", v, i })),
          ].sort((a, b) => a.t - b.t || rank[a.kind]! - rank[b.kind]! || a.i - b.i);
          expect(items.map((item) => [item.kind, item.v])).toEqual(expected.map((e) => [e.kind, e.v]));
        },
      ),
    );
  });
});

describe("a stored user row, reopened", () => {
  // Rule: a stored user row reopens as the words the user typed: the
  // plan-mode prompt (written in either language, read in either) and the
  // annotation instructions older rows carry after the user's words are not
  // shown as the user's message.
  // Generalises: f74d2f9b6, b786fcdef
  it("shows the typed words, not the plan prompt or the annotation instructions", async () => {
    const word = fc.stringMatching(/^[A-Za-z0-9一-丯]{1,8}$/);
    const taskArb = fc
      .array(fc.tuple(word, fc.constantFrom(" ", "\n", "\n\n", ", ", "? ")), { minLength: 1, maxLength: 8 })
      .map((parts) => parts.map(([w, sep]) => w + sep).join("").trim());
    const annotationArb = fc
      .tuple(fc.constantFrom("图像", "Workbench "), fc.string({ maxLength: 30 }))
      .map(([kind, body]) => `\n\n【${kind}标注反馈】\n${body}`);
    await setupTranscript();
    try {
      for (const writtenIn of ["en", "zh"] as const) {
        for (const readIn of ["en", "zh"] as const) {
          await fc.assert(
            fc.asyncProperty(taskArb, fc.boolean(), fc.option(annotationArb, { nil: undefined }), async (task, plan, annotation) => {
              // Rows of earlier examples would stay in the page, and switching
              // the language repaints every one of them.
              messages().replaceChildren();
              await setLang(writtenIn);
              const sent = task + (annotation ?? "");
              const stored = plan ? planModePayload(sent) : sent;
              await setLang(readIn);
              const row = renderStored({ role: "user", content: stored }, messages());
              const bubble = row?.querySelector(".bubble");
              expect(bubble?.textContent).toBe(task);
            }),
          );
        }
      }
    } finally {
      teardownTranscript();
    }
  });
});
