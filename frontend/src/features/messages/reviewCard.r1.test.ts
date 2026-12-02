/**
 * Round-1 review (lane UIA) of the review card's findings (`reviewCard.ts`).
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { reviewIssuesBody } from "./reviewCard";
import { reviewFollowupMarker } from "./reviewFollowup";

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

describe("a finding's severity is said in the UI language (R1-UIA-7)", () => {
  // The chip printed the stored value ("high") and CSS upper-cased it, so the
  // Chinese review card read "HIGH" beside "已修复" (scripted RVFAIL run in
  // the browser, 中文). The handed-back list under a follow-up did the same.
  class FakeNode {
    children: FakeNode[] = [];
    className = "";
    textContent = "";
    title = "";
    dataset: Record<string, string> = {};
    constructor(readonly tagName = "div") {}
    appendChild(child: FakeNode): FakeNode {
      this.children.push(child);
      return child;
    }
  }
  const walk = (node: FakeNode): FakeNode[] => [node, ...node.children.flatMap(walk)];
  const chips = (node: FakeNode): string[] =>
    walk(node)
      .filter((n) => n.className === "review-severity")
      .map((n) => n.textContent);
  const issues = [
    { kind: "wrong", severity: "high", title: "IC50 contradicts the table", detail: "3.2 vs 32" },
    { kind: "wrong", severity: "medium", title: "Units missing", detail: "nM or uM" },
    { kind: "wrong", severity: "critical", title: "A level the card does not know", detail: "d" },
  ];
  const resolution = { items: [{ finding: 1, outcome: "fixed" }, { finding: 2, outcome: "fixed" }, { finding: 3, outcome: "fixed" }] };
  const card = () =>
    reviewIssuesBody({ verdict: "issues", issues, resolution }, new FakeNode() as unknown as HTMLElement) as unknown as FakeNode;
  const followup = () =>
    reviewFollowupMarker({
      findings: 2,
      items: [
        { id: 1, severity: "high", title: "t1", detail: "" },
        { id: 2, severity: "low", title: "t2", detail: "" },
      ],
    }) as unknown as FakeNode;

  beforeEach(async () => {
    vi.stubGlobal("document", {
      createElement: (tag: string) => new FakeNode(tag),
      querySelector: () => null,
      querySelectorAll: () => [],
    });
    await setLang("en");
  });

  afterEach(async () => {
    vi.unstubAllGlobals();
    await setLang("en");
  });

  it("reads 高 / 中 / 低 in Chinese, and a level it does not know as stored", async () => {
    await setLang("zh");
    expect(chips(card())).toEqual(["高", "中", "critical"]);
    expect(chips(followup())).toEqual(["高", "低"]);
  });

  it("reads as before in English (the stylesheet upper-cases it)", () => {
    expect(chips(card())).toEqual(["high", "medium", "critical"]);
    expect(chips(followup())).toEqual(["high", "low"]);
  });
});
