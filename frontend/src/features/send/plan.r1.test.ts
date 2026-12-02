/**
 * R1-UIC-3: H-83 turned a plan's scope, risks and decisions into one line
 * per point, and in doing so changed what the points say. A point starting
 * with a decimal lost its integer part to the bullet stripper ("0.5% of
 * reads unmapped" became "5% of reads unmapped"), and a period after an
 * abbreviation ended a point mid-sentence ("Smith et al." / "(2020) and
 * ...", "Fig." / "S2 ...").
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

describe("plan points keep what they say (R1-UIC-3)", () => {
  it("a point that starts with a decimal keeps its number", () => {
    expect(planPoints(["0.5% of reads unmapped", "1.5-fold threshold may miss weak effects"])).toEqual([
      "0.5% of reads unmapped",
      "1.5-fold threshold may miss weak effects",
    ]);
    expect(planPoints("2.5 µM is the top dose.\n10.5 GB of disk is needed.")).toEqual([
      "2.5 µM is the top dose.",
      "10.5 GB of disk is needed.",
    ]);
    const box = planScopeSection({ risks: ["0.5% of reads unmapped"] }) as unknown as FakeNode;
    expect(byClass(box, "pc-scope-i").map((n) => n.textContent)).toEqual(["0.5% of reads unmapped"]);
  });

  it("an abbreviation or an initial does not end a point", () => {
    expect(planPoints("Effect sizes follow Smith et al. (2020) and are not re-estimated.")).toHaveLength(1);
    expect(planPoints("Cell lines only, e.g. HeLa and A549.")).toHaveLength(1);
    expect(planPoints("See Fig. S2 for the U.S. Census cohort. Power is limited.")).toEqual([
      "See Fig. S2 for the U.S. Census cohort.",
      "Power is limited.",
    ]);
    const one = planScopeSection({
      scope_and_risks: "Effect sizes follow Smith et al. (2020) and are not re-estimated.",
    }) as unknown as FakeNode;
    expect(byClass(one, "pc-scope-t").map((n) => n.textContent)).toEqual([
      "Effect sizes follow Smith et al. (2020) and are not re-estimated.",
    ]);
  });

  it("numbered and bulleted points are still split and unmarked", () => {
    expect(planPoints("1) Use plan A. 2) Check B. 3) Stop.")).toEqual(["Use plan A.", "Check B.", "Stop."]);
    expect(planPoints("1. First\n2. Second\n- third\n(4) fourth")).toEqual(["First", "Second", "third", "fourth"]);
  });
});
