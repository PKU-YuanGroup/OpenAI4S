import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

// R1-UIA-18: at 375px a step row's status ("已停止：运行期间应用重启了") was cut
// to "已停止：运行期间应…" beside a short title: style.css gives the status
// `flex: 1 1 0` (whatever the title leaves) and the title `flex: 0 1 auto`.
// The layout itself was measured in Chromium; this pins the rules that set it.
describe("a step row's title gives way before its status (R1-UIA-18)", () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "messages.css"), "utf8").replace(/\s+/g, " ");
  const rule = (selector: string): string => {
    const at = css.lastIndexOf(selector + " {");
    return at < 0 ? "" : css.slice(at, css.indexOf("}", at));
  };
  /** Class selectors in a compound selector: style.css's `.step .s-meta` has two. */
  const classes = (selector: string): number => (selector.match(/\./g) || []).length;

  it("the status keeps its width and the title shrinks", () => {
    expect(rule(".step > .s-head > .s-meta")).toContain("flex: 0 0 auto");
    expect(rule(".step > .s-head > .s-lbl")).toContain("flex: 0 1 auto");
  });

  it("the chevron stays at the row's right edge once the status stops growing", () => {
    expect(rule(".step > .s-head > .s-chev")).toContain("margin-left: auto");
  });

  it("outranks style.css's rules whatever order the two sheets load in", () => {
    for (const selector of [".step > .s-head > .s-meta", ".step > .s-head > .s-lbl"]) {
      expect(rule(selector), selector).not.toBe("");
      expect(classes(selector)).toBeGreaterThan(classes(".step .s-meta"));
    }
  });
});
