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

  // The first cut of this fix refused every `$` a letter follows, which also
  // refused the notation a scientist writes most: a unit, an element or an
  // ordinal set straight after a formula.
  it("still renders a formula that a unit, an element or an ordinal follows", () => {
    for (const [text, formulas] of [
      ["Add 10 $\\mu$M inhibitor.", ["\\mu"]],
      ["Incubate at 37$^\\circ$C overnight.", ["^\\circ"]],
      ["H$_2$O and CO$_2$ levels", ["_2", "_2"]],
      ["IC$_{50}$ values, and $\\Delta$Ct per gene", ["_{50}", "\\Delta"]],
      ["the $i$th row and the $j$th column", ["i", "j"]],
      ["R$^2$ = 0.98", ["^2"]],
    ] as const) {
      const html = renderMd(text);
      const found = [...html.matchAll(/<span class="md-math" data-display="0">(.*?)<\/span>/g)].map((m) => m[1]);
      expect(found, text).toEqual([...formulas]);
    }
  });

  it("keeps R's accessor and shell concatenation as text even beside TeX's own characters", () => {
    for (const text of [
      "sqrt(df$x^2 + df$y^2)",
      "paste0(df1$a, df2$b)",
      "summary(fit)$r.squared and summary(fit)$adj.r.squared",
      "x[[1]]$name and x[[2]]$name",
      "echo $a$b",
      "the $n$thing is not an ordinal: $n$th is",
    ]) {
      const html = renderMd(text);
      const wanted = text.includes("$n$th is") ? 1 : 0;
      expect((html.match(/md-math/g) || []).length, text).toBe(wanted);
    }
  });
});
