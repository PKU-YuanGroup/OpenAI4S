/**
 * Round-1 review (lane UIA) of the memory line under an answer (H-51).
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

function rule(css: string, selector: string): string {
  const at = css.indexOf(selector + "{");
  return at < 0 ? "" : css.slice(at, css.indexOf("}", at) + 1);
}

describe("a memory row shows its whole wording (R1-UIA-2)", () => {
  // The fact a person keeps or dismisses was one clipped line with the rest in
  // a `title`: about 20 characters on a 375 px phone (no tooltip there), and
  // a 53-character Chinese fact cut at 1280 px. Measured in a browser in the
  // commit; the fake DOM has no layout, so this pins the rule itself.
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "memoryNote.css"), "utf8").replace(
    /\s+/g,
    " ",
  );

  it("wraps the text instead of cutting it to one line", () => {
    const text = rule(css, ".mem-note-text");
    expect(text).not.toBe("");
    expect(text).not.toMatch(/white-space:\s*nowrap/);
    expect(text).not.toMatch(/text-overflow:\s*ellipsis/);
    expect(text).not.toMatch(/overflow:\s*hidden/);
    expect(text).toMatch(/overflow-wrap:\s*anywhere/);
  });
});
