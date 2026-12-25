import { describe, expect, it } from "vitest";

import { projectNotebookCells, similarCode } from "../features/notebook/cells";
import type { NotebookCell } from "../features/notebook/types";
import { fc } from "./fc";

/** Properties of the Notebook's cell list (`features/notebook/cells.ts`). */

const IDENTS = ["df", "x", "y", "plot", "read_csv", "fit", "model", "np", "pd", "mean", "result", "1", "42", "path"];
const tokens = fc.array(fc.constantFrom(...IDENTS), { minLength: 0, maxLength: 10 });
const layouts = [" ", "\n", "(", ", ", " = ", ".", ";\n", "  "];

/** Source text from tokens, joined by punctuation and spacing that are not tokens. */
const asSource = (parts: readonly string[], seed: number) =>
  parts.map((part, i) => part + (layouts[(seed + i) % layouts.length] as string)).join("");

describe("telling a retry from the next step", () => {
  /**
   * Rule: two cells' code is similar by the identifiers and numbers they
   * share, whatever the spacing and punctuation: a cell is similar to
   * itself and to a one-token edit of it, similarity is symmetric, and two
   * cells sharing no identifier are not similar; an agent cell after a
   * failed agent cell on the same kernel is grouped as its retry exactly
   * when their code is similar and it is not a draft, and no cell is lost.
   * Generalises: 23a35e77a
   */
  it("groups a cell as a retry only when its code is similar", async () => {
    await fc.assert(
      fc.property(tokens, tokens, fc.nat(), fc.nat(), (a, b, s, t) => {
        const left = asSource(a, s);
        expect(similarCode(left, asSource(a, t))).toBe(true);
        expect(similarCode(left, asSource(b, t))).toBe(similarCode(asSource(b, t), left));
        if (a.length >= 3) {
          const edited = a.slice();
          edited[s % a.length] = "renamed_token";
          expect(similarCode(left, asSource(edited, t))).toBe(true);
        }
        if (a.length && b.length && !a.some((x) => b.includes(x))) expect(similarCode(left, asSource(b, t))).toBe(false);
      }),
    );

    const cell = fc.record({
      origin: fc.constantFrom("agent", "agent", "user"),
      status: fc.constantFrom("ok", "error", "failed", "running"),
      kernel_id: fc.constantFrom("python", "python", "r"),
      parts: tokens,
      edit: fc.boolean(),
      draft: fc.constantFrom(false, false, false, true),
    });
    await fc.assert(
      fc.property(fc.array(cell, { maxLength: 10 }), (specs) => {
        const raw: NotebookCell[] = [];
        specs.forEach((spec, i) => {
          // Half the time a cell rewrites the one before it.
          const before = raw[i - 1];
          const source = spec.edit && before ? String(before.source) + " retry" : asSource(spec.parts, i);
          raw.push({
            cell_id: "c" + i,
            origin: spec.origin,
            status: spec.status,
            kernel_id: spec.kernel_id,
            language: spec.kernel_id === "r" ? "r" : "python",
            source,
            draft: spec.draft,
          } as NotebookCell);
        });
        const expected: string[][] = [];
        raw.forEach((c, i) => {
          const prev = raw[i - 1];
          const retry =
            !!prev &&
            ["error", "failed"].includes(String(prev.status)) &&
            prev.origin === "agent" &&
            c.origin === "agent" &&
            prev.kernel_id === c.kernel_id &&
            !c.draft &&
            similarCode(String(prev.source), String(c.source));
          if (retry) (expected[expected.length - 1] as string[]).push(String(c.cell_id));
          else expected.push([String(c.cell_id)]);
        });
        const shown = projectNotebookCells(raw).map((c) => [
          ...((c as { _revisions?: NotebookCell[] })._revisions || []).map((r) => String(r.cell_id)),
          String(c.cell_id),
        ]);
        expect(shown).toEqual(expected);
      }),
    );
  });
});
