/**
 * Round-1 review (lane UIA) of the review card's findings (`reviewCard.ts`).
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

describe("a finding head's chips keep their one line (R1-UIA-5)", () => {
  // The head is a flex row (severity, title, chips) and the chips could
  // shrink: at 375 px in Chinese "未能核实" measured 22-25 px by 46 px, one
  // character per line, and "未解决" 23 by 36 px. Measured in a browser in the
  // commit; the fake DOM has no layout, so this pins the rules themselves.
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "reviewCard.css"), "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/\s+/g, " ");

  function rulesFor(selector: string): string {
    const found: string[] = [];
    for (const match of css.matchAll(/([^{}]+)\{([^}]*)\}/g)) {
      const selectors = (match[1] || "").split(",").map((part) => part.trim());
      if (selectors.includes(selector)) found.push(match[2] || "");
    }
    return found.join(";");
  }

  it("the unverified and outcome chips do not shrink or wrap", () => {
    for (const chip of [".review-issue-head>.review-unverified", ".review-issue-head>.review-outcome"]) {
      const body = rulesFor(chip);
      expect(body, chip).toMatch(/flex:\s*none/);
      expect(body, chip).toMatch(/white-space:\s*nowrap/);
    }
  });

  it("the title is what wraps", () => {
    const body = rulesFor(".review-issue-head>strong");
    expect(body).toMatch(/min-width:\s*0/);
    expect(body).toMatch(/overflow-wrap:\s*anywhere/);
  });
});
