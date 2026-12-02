/**
 * H-12: a finding the reviewer could not check from the evidence says "Could
 * not verify" on the card; one that says the answer is wrong does not.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { reviewIssuesBody } from "./reviewCard";

class FakeNode {
  children: FakeNode[] = [];
  className = "";
  textContent = "";
  title = "";
  constructor(readonly tagName = "div") {}
  appendChild(child: FakeNode): FakeNode {
    this.children.push(child);
    return child;
  }
}

const walk = (node: FakeNode): FakeNode[] => [node, ...node.children.flatMap(walk)];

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
  await setLang("zh");
});

describe("H-12 wrong versus could not verify", () => {
  it("marks only the unverified finding, in the UI language", async () => {
    const out = {
      verdict: "issues",
      issues: [
        { kind: "wrong", severity: "high", title: "IC50 contradicts the table", detail: "3.2 vs 32" },
        { kind: "unverified", severity: "medium", title: "Timing not recorded", detail: "no trace" },
      ],
    };
    const box = reviewIssuesBody(out, new FakeNode() as unknown as HTMLElement) as unknown as FakeNode;
    const rows = box.children as [FakeNode, FakeNode];
    expect(rows).toHaveLength(2);
    expect(rows[0].className).toContain("wrong");
    expect(walk(rows[0]).some((n) => n.className === "review-unverified")).toBe(false);
    const chip = walk(rows[1]).find((n) => n.className === "review-unverified");
    expect(chip?.textContent).toBe("Could not verify");
    expect(rows[1].className).toContain("unverified");
    await setLang("zh");
    const zh = reviewIssuesBody(out, new FakeNode() as unknown as HTMLElement) as unknown as FakeNode;
    expect(walk(zh).find((n) => n.className === "review-unverified")?.textContent).toBe("未能核实");
  });

  it("leaves a record from before the field as it was", () => {
    const box = reviewIssuesBody(
      { verdict: "issues", issues: [{ severity: "low", title: "Old", detail: "d" }] },
      new FakeNode() as unknown as HTMLElement,
    ) as unknown as FakeNode;
    expect(walk(box).some((n) => n.className === "review-unverified")).toBe(false);
  });
});
