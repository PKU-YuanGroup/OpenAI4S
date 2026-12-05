/**
 * H-17: a review finding's evidence is links to the step card and answer
 * sentence it names; the raw fragment sits behind "View evidence".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const reveal = vi.fn();
const hint = vi.fn();
vi.mock("../artifacts/locate", () => ({ revealInTranscript: reveal }));
vi.mock("../sessions/chrome", () => ({ hint }));

const { setLang } = await import("../../i18n/runtime");
const { reviewIssuesBody } = await import("./reviewCard");

class Node_ {
  children: Node_[] = [];
  parentNode: Node_ | null = null;
  className = "";
  title = "";
  type = "";
  dataset: Record<string, string> = {};
  onclick: ((event?: unknown) => void) | null = null;
  private text = "";
  constructor(readonly tagName = "div") {}
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  appendChild(child: Node_): Node_ {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  querySelector(sel: string): Node_ | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): Node_[] {
    const out: Node_[] = [];
    const walk = (node: Node_): void => {
      for (const child of node.children) {
        if (sel.split(",").some((one) => matchesPath(child, one.trim().split(/\s+/), this))) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

function matchesOne(node: Node_, compound: string): boolean {
  const [tag, ...classes] = compound.split(".");
  const own = node.className.split(/\s+/);
  return (!tag || node.tagName === tag) && classes.every((c) => own.includes(c));
}

/** A descendant selector, matched right to left within `root`. */
function matchesPath(node: Node_, parts: string[], root: Node_): boolean {
  if (!matchesOne(node, parts[parts.length - 1]!)) return false;
  let rest = parts.slice(0, -1);
  let up = node.parentNode;
  while (rest.length && up && up !== root) {
    if (matchesOne(up, rest[rest.length - 1]!)) rest = rest.slice(0, -1);
    up = up.parentNode;
  }
  return rest.length === 0;
}

const walk = (node: Node_): Node_[] => [node, ...node.children.flatMap(walk)];
const byClass = (node: Node_, cls: string): Node_[] => walk(node).filter((n) => n.className.split(" ").includes(cls));

function make(tag: string, cls: string, text?: string): Node_ {
  const node = new Node_(tag);
  node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

let messages: Node_;

beforeEach(async () => {
  messages = new Node_("div");
  const body = new Node_("body");
  body.appendChild(messages);
  vi.stubGlobal("document", {
    createElement: (tag: string) => new Node_(tag),
    getElementById: (id: string) => (id === "messages" ? messages : null),
    querySelector: (sel: string) => (sel === "#messages" ? messages : null),
    querySelectorAll: () => [],
  });
  reveal.mockClear();
  hint.mockClear();
  await setLang("en");
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

/** A step card on screen, as `cellCard.ts` builds it. */
function card(index: number, title: string): Node_ {
  const node = make("div", "activity");
  node.dataset.cellIndex = String(index);
  const head = node.appendChild(make("div", "a-head"));
  head.appendChild(make("span", "lbl", title));
  return messages.appendChild(node);
}

/** An answer on screen with one paragraph per sentence. */
function answer(...sentences: string[]): Node_[] {
  const msg = messages.appendChild(make("div", "msg assistant"));
  const md = msg.appendChild(make("div", "md"));
  return sentences.map((s) => md.appendChild(make("p", "", s)));
}

const ISSUE = {
  kind: "wrong",
  severity: "high",
  title: "IC50 contradicts the fit",
  detail: "The answer says 3.2 uM; the fit printed 32 uM.",
  evidence: 'cell 43 stdout: "IC50 = 32 uM" | findings[3]: The IC50 is 3.2 uM.',
  refs: [
    { kind: "cell", cell_index: 43, label: "Fit IC50 curves" },
    { kind: "cell", cell_index: 7, label: "Running analysis · cell 7" },
    { kind: "answer", path: "findings[3]", text: "The IC50 is 3.2 uM for drug A.", label: "The IC50 is 3.2 uM for drug A." },
  ],
};

const render = (issue: Record<string, unknown>): Node_ =>
  reviewIssuesBody({ verdict: "issues", issues: [issue] }, new Node_() as unknown as HTMLElement) as unknown as Node_;

describe("H-17 evidence as references", () => {
  it("shows links named for what the reader sees, and the raw fragment behind View evidence", async () => {
    card(43, "Fit IC50 curves (refit)");
    const box = render(ISSUE);
    const links = byClass(box, "review-ref");
    expect(links.map((l) => l.textContent)).toEqual([
      // The title on the card on screen wins over the server's.
      "Step: Fit IC50 curves (refit)",
      // A generated title reads as the ended card does, not as a bare number.
      "Step: Analysis · cell 7",
      "In the answer: “The IC50 is 3.2 uM for drug A.”",
    ]);
    const raw = byClass(box, "review-evidence-raw")[0]!;
    expect(raw.tagName).toBe("details");
    expect(raw.children[0]!.tagName).toBe("summary");
    expect(raw.children[0]!.textContent).toBe("View evidence");
    expect(raw.children[1]!.textContent).toContain("cell 43 stdout");
    // Nothing raw outside it.
    const outside = walk(box).filter((n) => !walk(raw).includes(n) && !n.children.length);
    expect(outside.map((n) => n.textContent).join(" ")).not.toContain("stdout");

    await setLang("zh");
    const zh = render(ISSUE);
    expect(byClass(zh, "review-ref").map((l) => l.textContent)).toEqual([
      "步骤：Fit IC50 curves (refit)",
      "步骤：分析 · 单元 7",
      "回答中：“The IC50 is 3.2 uM for drug A.”",
    ]);
    expect(byClass(zh, "review-evidence-raw")[0]!.children[0]!.textContent).toBe("查看证据");
  });

  it("follows a link to the step card and to the answer sentence", async () => {
    const target = card(43, "Fit IC50 curves");
    const [, sentence] = answer("Curves converged.", "The IC50 is **3.2 uM** for drug A. It is potent.");
    const links = byClass(render(ISSUE), "review-ref");
    const stop = vi.fn();
    links[0]!.onclick!({ stopPropagation: stop });
    links[2]!.onclick!({ stopPropagation: stop });
    await vi.waitFor(() => expect(reveal).toHaveBeenCalledTimes(2));
    expect(reveal.mock.calls[0]![0]).toBe(target);
    expect(reveal.mock.calls[1]![0]).toBe(sentence);
    expect(stop).toHaveBeenCalledTimes(2);
  });

  it("says so when the step or sentence is not on screen", () => {
    const links = byClass(render(ISSUE), "review-ref");
    links[1]!.onclick!({});
    links[2]!.onclick!({});
    expect(reveal).not.toHaveBeenCalled();
    expect(hint.mock.calls.map((c) => c[0])).toEqual([
      "That step is not on screen; load earlier messages to see it.",
      "That sentence is not in the answer on screen.",
    ]);
  });

  it("a finding with no refs keeps only its raw evidence, folded", () => {
    const box = render({ severity: "high", title: "Old", detail: "d", evidence: "ic50.csv:4" });
    expect(byClass(box, "review-refs")).toHaveLength(0);
    expect(byClass(box, "review-evidence-raw")).toHaveLength(1);
  });
});
