/**
 * H-83: the plan card's scope-and-risks block was one paragraph -- five
 * points run together, risks and the choices the user had to make mixed in
 * one text. It is now one line per point, with the risks and the decisions
 * for the user under their own headings.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { planPoints, planScopeSection } from "./plan";

type FakeNode = { tag: string; className: string; textContent: string; children: FakeNode[]; appendChild: (c: FakeNode) => FakeNode };

function fake(tag: string): FakeNode {
  const node: FakeNode = {
    tag,
    className: "",
    textContent: "",
    children: [],
    appendChild(child) {
      node.children.push(child);
      return child;
    },
  };
  return node;
}

function byClass(root: FakeNode, cls: string): FakeNode[] {
  const out: FakeNode[] = [];
  const walk = (n: FakeNode) =>
    n.children.forEach((c) => {
      if (c.className.split(/\s+/).includes(cls)) out.push(c);
      walk(c);
    });
  walk(root);
  return out;
}

beforeEach(async () => {
  await setLang("en");
  vi.stubGlobal("document", { createElement: (tag: string) => fake(tag) });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the plan card's scope and risks (H-83)", () => {
  it("lists risks and the decisions for the user apart, one point per line", () => {
    const box = planScopeSection({
      scope_and_risks: "Covers the simulation only.",
      risks: ["MC SE about 0.002 at 500 replicates", "Assumes equicorrelation"],
      decisions: ["Pick the block size", "Choose 500 or 2000 replicates"],
    }) as unknown as FakeNode;
    const heads = byClass(box, "pc-scope-h").map((n) => n.textContent);
    expect(heads).toEqual(["Scope", "Risks", "Decisions for you"]);
    const lists = byClass(box, "pc-scope-l");
    expect(lists.map((l) => l.tag)).toEqual(["ul", "ul"]);
    expect(lists[0]!.children.map((li) => li.textContent)).toEqual([
      "MC SE about 0.002 at 500 replicates",
      "Assumes equicorrelation",
    ]);
    expect(lists[1]!.className).toContain("decisions");
    expect(lists[1]!.children).toHaveLength(2);
  });

  it("splits a one-paragraph block of points into lines", () => {
    const paragraph =
      "1) Only simulated data. 2) MC SE is about 0.002. 3) Power depends on n. 4) Blocks of 5 assumed. 5) No real cohort.";
    expect(planPoints(paragraph)).toHaveLength(5);
    expect(planPoints("覆盖模拟；不含真实数据；功效依赖样本量。")).toEqual(["覆盖模拟；", "不含真实数据；", "功效依赖样本量。"]);
    expect(planPoints("- a\n- b\n- c")).toEqual(["a", "b", "c"]);
    const box = planScopeSection({ scope_and_risks: paragraph }) as unknown as FakeNode;
    expect(byClass(box, "pc-scope-i")).toHaveLength(5);
    // One sentence stays one line, as before.
    const one = planScopeSection({ scope_and_risks: "MC SE ~0.002 at 500 replicates." }) as unknown as FakeNode;
    expect(byClass(one, "pc-scope-t").map((n) => n.textContent)).toEqual(["MC SE ~0.002 at 500 replicates."]);
  });
});
