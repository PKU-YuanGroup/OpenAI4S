import { describe, expect, it } from "vitest";

import { cellIoFiles } from "../features/notebook/Notebook";
import type { NotebookCell } from "../features/notebook/types";
import { fc } from "./fc";

/** Properties of what the Notebook shows under a cell (`features/notebook/Notebook.tsx`). */

describe("a cell's file chips", () => {
  /**
   * Rule: under any cell, every file it read or wrote gets exactly one chip
   * -- a file both read and written shows once, as written, and is marked so
   * -- and the written files keep the order the cell reported them in.
   * Generalises: 24a68fe6e
   */
  it("shows each file the cell touched exactly once", async () => {
    const name = fc.constantFrom(
      "volcano.png",
      "data.csv",
      "out/fit.rds",
      "a b.txt",
      "",
      "图.png",
    );
    await fc.assert(
      fc.property(
        fc.array(name, { maxLength: 8 }),
        fc.array(name, { maxLength: 8 }),
        (written, read) => {
          const cell = {
            files_written: written,
            files_read: read,
          } as NotebookCell;
          const chips = cellIoFiles(cell);
          const shown = [...chips.written, ...chips.read];
          expect(new Set(shown).size).toBe(shown.length);
          expect(new Set(shown)).toEqual(
            new Set([...written, ...read].filter(Boolean)),
          );
          expect(chips.written).toEqual([...new Set(written.filter(Boolean))]);
          for (const f of chips.readAndWritten) {
            expect(chips.written).toContain(f);
            expect(read).toContain(f);
          }
          for (const f of read.filter(Boolean)) {
            expect(chips.readAndWritten.has(f)).toBe(written.includes(f));
          }
        },
      ),
    );
  });
});
