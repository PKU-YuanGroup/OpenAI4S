import { afterAll, afterEach, beforeEach, describe, expect, it } from "vitest";

import { setLang } from "../i18n/runtime";
import { setupTranscript, teardownTranscript } from "../features/messages/fakeDom.testkit";
import { buildStepCard } from "../features/send/step";
import { fc } from "./fc";

afterAll(async () => {
  await setLang("en");
});
beforeEach(async () => {
  await setupTranscript();
});
afterEach(() => {
  teardownTranscript();
});

type Rec = Record<string, unknown>;

/** Every sub-agent here is a GENERAL one: the role alone tells none of them apart. */
const ROLE = "GENERAL";
const word = fc.stringMatching(/^[a-z]{3,8}$/);

/**
 * One delegation step whose task is `task-<k>`: named by its children (as the
 * begin input names them, the end view repeats or omits the titles), or, as a
 * row stored before children were named, by its request's first sentence.
 */
function delegationArb(k: number): fc.Arbitrary<Rec> {
  const title = (i: number) => word.map((w) => `task-${k}.${i} ${w}`);
  const children = fc.integer({ min: 1, max: 3 }).chain((n) => fc.tuple(...Array.from({ length: n }, (_, i) => title(i))));
  const byChildren = fc
    .tuple(children, fc.constantFrom("running", "ended", "ended-untitled", "single-output"), fc.constantFrom("completed", "failed", "partial"))
    .map(([titles, phase, outcome]): Rec => {
      const input = { request: JSON.stringify(titles.map((t) => ({ name: ROLE, request: t }))), children: titles.map((t) => ({ name: ROLE, role: ROLE, title: t })) };
      const ended = titles.map((t, i) => ({ child_id: `ch-${k}${i}`, task_status: outcome, ...(phase === "ended" ? { title: t } : {}) }));
      const output =
        phase === "running"
          ? {}
          : phase === "single-output" && titles.length === 1
            ? ended[0]!
            : { children: ended };
      return { kind: "delegate", title: `Delegating to ${ROLE}`, status: phase === "running" ? "running" : "completed", input, output };
    });
  const byRequest = fc
    .tuple(word, fc.string({ maxLength: 30 }))
    .map(([w, rest]): Rec => ({
      kind: "delegate",
      title: `Delegating to ${ROLE}`,
      status: "completed",
      input: { request: `Compute task-${k} ${w}. ${rest}` },
      output: {},
    }));
  return fc.oneof(byChildren, byRequest);
}

function label(step: Rec): string {
  const handle = buildStepCard(step as Parameters<typeof buildStepCard>[0]);
  return (handle.card.querySelector(".s-lbl")?.textContent || "").trim();
}

function childTag(step: Rec): string {
  const handle = buildStepCard(step as Parameters<typeof buildStepCard>[0]);
  return (handle.card.querySelector(".s-child-tag")?.textContent || "").trim();
}

describe("sub-agents of one kind", () => {
  // Rule: delegations to sub-agents of one kind are told apart by their
  // tasks: a delegation card names each child it started (by the begin
  // input's title when the end view omits it), or a stored row's first
  // sentence of its request, never only the role and never the raw spec;
  // and a sub-agent's relayed step carries its own title or id.
  // Generalises: d89434b17, cb989db7e
  it("are named by their tasks on their cards and their steps", async () => {
    for (const lang of ["en", "zh"] as const) {
      await setLang(lang);
      await fc.assert(
        fc.property(
          fc.integer({ min: 2, max: 4 }).chain((n) => fc.tuple(...Array.from({ length: n }, (_, k) => delegationArb(k)))),
          (steps) => {
            const labels = steps.map(label);
            labels.forEach((text, k) => {
              expect(text).toContain(`task-${k}`);
              expect(text).not.toMatch(/[[{]"/);
              const titles = ((steps[k]!.input as Rec).children as Rec[] | undefined) || [];
              for (const child of titles) expect(text).toContain(String(child.title));
            });
            expect(new Set(labels).size).toBe(labels.length);
          },
        ),
      );
      await fc.assert(
        fc.property(
          fc.uniqueArray(fc.stringMatching(/^ch-[0-9a-f]{5}$/), { minLength: 2, maxLength: 4 }),
          fc.boolean(),
          (ids, titled) => {
            const tags = ids.map((id, i) =>
              childTag({
                kind: "code",
                title: "Run code",
                status: "completed",
                input: { delegation: { delegation_child_id: id, child_name: ROLE, depth: 1, ...(titled ? { child_title: `task-${i}` } : {}) } },
              }),
            );
            expect(new Set(tags).size).toBe(tags.length);
          },
        ),
      );
    }
  });
});
