import { describe, expect, it } from "vitest";
import { renderMd } from "./render";

/**
 * R1-UIA-1: a single `$` opened inline math and the scan ran on, past other
 * dollars it had refused, to any later `$` that passed Pandoc's closer rule.
 * "It costs $5 … set $HOME/$USER" became one red formula that swallowed the
 * price's dollar, and R's `df$pvalue and df$padj` became italic maths with its
 * spaces gone. Inline math now neither runs over a dollar it refused nor
 * closes on a `$` that a letter or digit follows.
 */
describe("dollars in conversation prose (R1-UIA-1)", () => {
  it("keeps prices, shell variables and R's $ accessor as text", () => {
    for (const text of [
      "It costs $5 and $10, or $5-$10 per sample. Shell: set $HOME/$USER and go.",
      "export PATH=$HOME/bin:$PATH",
      "Shell: $HOME/$USER",
      "R columns: df$pvalue and df$padj.",
      "Filter res$padj < 0.05 then plot res$log2FoldChange.",
      "Budget is $5 per sample; the total, $40, is in $TOTAL.",
    ]) {
      const html = renderMd(text);
      expect(html, text).not.toContain("md-math");
      expect((html.match(/\$/g) || []).length, text).toBe((text.match(/\$/g) || []).length);
    }
  });

  it("still renders inline maths, next to punctuation and CJK text", () => {
    for (const [text, tex] of [
      ["The energy is $E = mc^2$, so", "E = mc^2"],
      ["the $p$-value", "p"],
      ["设 $x$为变量", "x"],
      ["($a+b$)", "a+b"],
      ["it costs $5 and $x^2$ holds", "x^2"],
    ] as const) {
      expect(renderMd(text), text).toContain('<span class="md-math" data-display="0">' + tex + "</span>");
    }
  });
});
