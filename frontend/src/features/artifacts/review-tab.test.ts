import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setArtifactsFetch } from "./api";
import { jsonResponse } from "./http-stub";
import { paintVersionReview, renderReviewTab, validateVersionReview } from "./review-tab";

class FakeNode {
  children: FakeNode[] = [];
  className: string;
  textContent = "";
  open = false;
  isConnected = true;
  dataset: Record<string, string> = {};
  attrs: Record<string, string> = {};
  onclick: (() => void) | null = null;
  constructor(readonly tagName = "div") {
    this.className = "";
  }
  set innerHTML(_value: string) {
    this.children = [];
  }
  appendChild(child: FakeNode): FakeNode {
    this.children.push(child);
    return child;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
}

const walk = (node: FakeNode): FakeNode[] => [node, ...node.children.flatMap(walk)];
const byClass = (root: FakeNode, cls: string) => walk(root).filter((n) => n.className.split(" ").includes(cls));
const text = (root: FakeNode) => walk(root).map((n) => n.textContent).join(" | ");

const VIEW = {
  artifact_id: "a-growth",
  version_id: "v-1",
  filename: "growth.csv",
  ordinal: 1,
  reviews: [
    {
      step_id: "review-1",
      mode: "auto",
      created_at: Date.now() - 60_000,
      verdict: "issues",
      summary: "2 issues found",
      reviewed_version_id: "v-1",
      reviewed_ordinal: 1,
      resolution: "fixed",
      findings: [
        { number: 1, severity: "high", title: "Wrong window", detail: "growth.csv covers 2 h", evidence: "one row", about_file: true, outcome: "fixed", note: "window corrected" },
        { number: 2, severity: "medium", title: "Uncomputed p-value", detail: "", evidence: "", about_file: false, outcome: "not_reproduced", note: "" },
      ],
    },
  ],
  earlier: [],
};

beforeEach(() => {
  vi.stubGlobal("document", { createElement: (tag: string) => new FakeNode(tag) });
});

afterEach(() => {
  setArtifactsFetch(null);
  vi.unstubAllGlobals();
});

describe("G-109 Provenance -> Review", () => {
  it("shows the findings about this file first, with their outcome, and folds the rest", () => {
    const body = new FakeNode();
    paintVersionReview(body as unknown as HTMLElement, validateVersionReview(VIEW));
    const cards = byClass(body, "rv-card");
    expect(cards).toHaveLength(1);
    expect(cards[0]!.dataset.reviewStep).toBe("review-1");
    expect(text(cards[0]!)).toContain("Automatic review");
    expect(text(cards[0]!)).toContain("Issues found");
    expect(text(cards[0]!)).toContain("Findings: Fixed");
    const top = cards[0]!.children.filter((n) => n.className === "rv-finding");
    expect(top).toHaveLength(1);
    expect(text(top[0]!)).toContain("Wrong window");
    expect(text(top[0]!)).toContain("Fixed");
    expect(text(top[0]!)).toContain("window corrected");
    const fold = byClass(body, "rv-others")[0]!;
    expect(fold.tagName).toBe("details");
    expect(fold.open).toBe(false);
    expect(text(fold)).toContain("Other findings in the same review (1)");
    expect(text(fold)).toContain("Not reproduced");
    expect(text(body)).toContain("not a verification");
  });

  it("says when no review looked at this version, and names reviews of earlier ones", () => {
    const body = new FakeNode();
    paintVersionReview(
      body as unknown as HTMLElement,
      validateVersionReview({
        ...VIEW,
        version_id: "v-2",
        reviews: [],
        earlier: [{ ...VIEW.reviews[0], findings: undefined, finding_count: 2, about_file_count: 1 }],
      }),
    );
    expect(text(body)).toContain("No review has looked at this version of the file.");
    const row = byClass(body, "rv-earlier-row")[0]!;
    expect(row.textContent).toContain("Version 1");
    expect(row.textContent).toContain("1 finding(s) on this file");
    expect(row.textContent).toContain("Findings: Fixed");
  });

  it("reads the exact version's reviews and offers Retry when the read fails", async () => {
    const urls: string[] = [];
    let fail = true;
    setArtifactsFetch(async (url) => {
      urls.push(url);
      return fail ? jsonResponse({ error: "boom" }, 500) : jsonResponse(VIEW);
    });
    const body = new FakeNode();
    await renderReviewTab(body as unknown as HTMLElement, { id: "a-growth", version_id: "v-1" });
    expect(urls[0]).toBe("/api/v1/artifacts/a-growth/review?version=v-1");
    const retry = byClass(body, "prov-retry")[0]!;
    expect(retry.tagName).toBe("button");
    fail = false;
    retry.onclick?.();
    await vi.waitFor(() => expect(byClass(body, "rv-card")).toHaveLength(1));
    expect(urls).toHaveLength(2);
  });

  it("drops a late answer once the tab moved on", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    setArtifactsFetch(async () => { await gate; return jsonResponse(VIEW); });
    const body = new FakeNode();
    let current = true;
    const pending = renderReviewTab(body as unknown as HTMLElement, { id: "a-growth", version_id: "v-1" }, () => current);
    current = false;
    release();
    await pending;
    expect(byClass(body, "rv-card")).toHaveLength(0);
  });

  it("refuses a malformed answer rather than painting an empty review", () => {
    expect(() => validateVersionReview({ artifact_id: "a", version_id: "v", reviews: "x", earlier: [] })).toThrow();
    expect(() => validateVersionReview(null)).toThrow();
  });
});
