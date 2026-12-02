/**
 * H-11: low findings that were not handed back fold into one expandable line
 * on the review card; handed-back and higher findings stay as rows.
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

const body = (out: Record<string, unknown>): FakeNode =>
  reviewIssuesBody(out, new FakeNode() as unknown as HTMLElement) as unknown as FakeNode;

const ISSUES = [
  { severity: "high", title: "IC50 contradicts the table", detail: "3.2 vs 32" },
  { severity: "low", title: "“Triple evidence” overstates it", detail: "wording" },
  { severity: "low", title: "UTI string misspelled", detail: "public.ppt" },
  { severity: "low", title: "Compatibility not checked", detail: "untested" },
];

describe("H-11 minor suggestions fold into one line", () => {
  it("folds the low findings under the others, in the UI language", async () => {
    const box = body({ verdict: "issues", issues: ISSUES });
    const [first, fold] = box.children as [FakeNode, FakeNode];
    expect(box.children).toHaveLength(2);
    expect(first.className).toContain("review-issue high");
    expect(fold.tagName).toBe("details");
    expect(fold.className).toBe("review-minor");
    const [summary, ...rows] = fold.children as [FakeNode, ...FakeNode[]];
    expect(summary.tagName).toBe("summary");
    expect(summary.textContent).toBe("3 more minor suggestions");
    expect(rows.map((row) => row.className)).toEqual(Array(3).fill("review-issue low"));
    await setLang("zh");
    const zh = body({ verdict: "issues", issues: ISSUES });
    expect((zh.children[1] as FakeNode).children[0]!.textContent).toBe("另有 3 条次要建议");
  });

  it("says how many when only minor findings remain, singular too", () => {
    const only = body({ verdict: "issues", issues: ISSUES.slice(1) });
    expect(only.children).toHaveLength(1);
    expect(only.children[0]!.children[0]!.textContent).toBe("3 minor suggestions");
    const one = body({ verdict: "issues", issues: ISSUES.slice(0, 2) });
    expect(one.children[1]!.children[0]!.textContent).toBe("1 more minor suggestion");
  });

  it("keeps a low finding that was handed back as its own row", () => {
    const box = body({
      verdict: "issues",
      issues: ISSUES.slice(0, 3),
      resolution: {
        status: "fixed",
        items: [
          { finding: 1, outcome: "fixed", note: "v2" },
          { finding: 2, outcome: "fixed", note: "reworded" },
        ],
      },
    });
    const classes = box.children.map((child) => child.className);
    expect(classes).toEqual(["review-issue high", "review-issue low", "review-minor"]);
    expect(box.children[2]!.children[0]!.textContent).toBe("1 more minor suggestion");
  });

  it("draws nothing to fold when there is no low finding", () => {
    const box = body({ verdict: "issues", issues: ISSUES.slice(0, 1) });
    expect(box.children.map((child) => child.className)).toEqual(["review-issue high"]);
  });
});
