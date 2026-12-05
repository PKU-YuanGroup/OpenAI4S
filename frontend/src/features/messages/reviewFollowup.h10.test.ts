/**
 * H-10: a review follow-up row shows its label and the findings it handed
 * back, expandable, and never the prompt's protocol words -- on reopen and
 * live, in both UI languages.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { renderStored, showLiveUserMessage } from "./list";

/** The fake's text view of markup: what lies outside its tags. */
function outsideTags(html: string): string {
  let text = "";
  let at = 0;
  for (let open = html.indexOf("<"); open !== -1; open = html.indexOf("<", at)) {
    const close = html.indexOf(">", open);
    if (close === -1) break;
    text += html.slice(at, open);
    at = close + 1;
  }
  return text + html.slice(at);
}

class Classes {
  readonly tokens = new Set<string>();
  add(...names: string[]): void {
    for (const n of names) this.tokens.add(n);
  }
  remove(...names: string[]): void {
    for (const n of names) this.tokens.delete(n);
  }
  contains(name: string): boolean {
    return this.tokens.has(name);
  }
  toggle(name: string, force?: boolean): boolean {
    const on = force === undefined ? !this.tokens.has(name) : force;
    if (on) this.tokens.add(name);
    else this.tokens.delete(name);
    return on;
  }
}

class Node_ {
  tagName: string;
  id = "";
  title = "";
  classList = new Classes();
  children: Node_[] = [];
  parentNode: Node_ | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  attrs: Record<string, string> = {};
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  get className(): string {
    return [...this.classList.tokens].join(" ");
  }
  set className(value: string) {
    this.classList = new Classes();
    for (const t of String(value).split(/\s+/).filter(Boolean)) this.classList.add(t);
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = value == null ? "" : String(value);
  }
  set innerHTML(value: string) {
    this.textContent = outsideTags(String(value));
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = String(value);
  }
  getAttribute(name: string): string | null {
    return this.attrs[name] ?? null;
  }
  appendChild<T extends Node_>(child: T): T {
    child.parentNode?.removeChild(child);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore<T extends Node_>(child: T, ref: Node_ | null): T {
    if (!ref) return this.appendChild(child);
    child.parentNode?.removeChild(child);
    child.parentNode = this;
    this.children.splice(this.children.indexOf(ref), 0, child);
    return child;
  }
  removeChild(child: Node_): void {
    this.children = this.children.filter((c) => c !== child);
    child.parentNode = null;
  }
  remove(): void {
    this.parentNode?.removeChild(this);
  }
  querySelector(sel: string): Node_ | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): Node_[] {
    const direct = sel.startsWith(":scope > ");
    const want = direct ? sel.slice(":scope > ".length) : sel;
    const out: Node_[] = [];
    const walk = (node: Node_): void => {
      for (const child of node.children) {
        if (matches(child, want)) out.push(child);
        if (!direct) walk(child);
      }
    };
    walk(this);
    return out;
  }
}

function matches(node: Node_, sel: string): boolean {
  if (sel.startsWith("#")) return node.id === sel.slice(1);
  if (sel.startsWith(".")) return sel.slice(1).split(".").every((c) => node.classList.contains(c));
  return node.tagName === sel.toUpperCase();
}

const all = (node: Node_): Node_[] => [node, ...node.children.flatMap(all)];

let messages: Node_;

beforeEach(async () => {
  const body = new Node_("body");
  messages = body.appendChild(new Node_("div"));
  messages.id = "messages";
  vi.stubGlobal("document", {
    body,
    createElement: (tag: string) => new Node_(tag),
    createDocumentFragment: () => new Node_("#fragment"),
    getElementById: (id: string) => body.querySelector("#" + id),
    querySelector: (sel: string) => body.querySelector(sel),
    querySelectorAll: (sel: string) => body.querySelectorAll(sel),
  });
  await setLang("en");
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

const PROMPT =
  "Review findings on your last answer. An automatic review checked it ... Then finish with " +
  "finalize_response and include `review_outcomes`: one entry per finding with its `finding` " +
  "number, `outcome` (`fixed`, `not_reproduced` or `unresolved`) and a one-line `note`.\n\n" +
  "Finding 1 (high): Reported IC50 does not match the table";

const LABEL = {
  review_step_id: "review-1",
  findings: 2,
  items: [
    { id: 1, severity: "high", title: "Reported IC50 does not match the table", detail: "3.2 uM vs 32 uM in row 4." },
    { id: 3, severity: "medium", title: "n is not stated", detail: "replicates" },
  ],
};

/** Every word a reader could see: text and tooltips. */
function visible(node: Node_): string {
  return all(node)
    .map((n) => `${n.children.length ? "" : n.textContent} ${n.title}`)
    .join(" ");
}

function expectNoProtocol(node: Node_): void {
  const words = visible(node);
  for (const word of ["finalize_response", "review_outcomes", "not_reproduced", "unresolved", "on your last answer"]) {
    expect(words).not.toContain(word);
  }
  expect(node.querySelector(".bubble")).toBeNull();
}

describe("H-10 the review follow-up row", () => {
  it("shows the label and the findings, expandable, never the prompt", () => {
    const row = renderStored({
      role: "user",
      content: PROMPT,
      message_id: "m-followup",
      review_followup: LABEL,
    }) as unknown as Node_;
    expect(row.classList.contains("review-followup")).toBe(true);
    expect(row.classList.contains("user")).toBe(true);
    expect(row.dataset.messageId).toBe("m-followup");
    expectNoProtocol(row);
    const details = row.querySelector("details")!;
    expect(details).not.toBeNull();
    expect(details.querySelector("summary")!.textContent).toBe("Review findings · 2 to check");
    const items = details.querySelectorAll(".review-followup-item");
    expect(items).toHaveLength(2);
    expect(items[0]!.classList.contains("high")).toBe(true);
    expect(items[0]!.textContent).toContain("Reported IC50 does not match the table");
    expect(items[0]!.textContent).toContain("3.2 uM vs 32 uM in row 4.");
    expect(items[1]!.textContent).toContain("n is not stated");
  });

  it("speaks the UI language", async () => {
    await setLang("zh");
    const row = renderStored({ role: "user", content: PROMPT, review_followup: LABEL }) as unknown as Node_;
    expect(row.querySelector("summary")!.textContent).toBe("审核发现 · 待核实 2 条");
    expectNoProtocol(row);
  });

  it("a row stored before H-10 shows the label line alone", () => {
    const row = renderStored({
      role: "user",
      content: PROMPT,
      review_followup: { review_step_id: "review-1", findings: 2 },
    }) as unknown as Node_;
    expect(row.querySelector("details")).toBeNull();
    expect(row.textContent).toBe("Review findings · 2 to check");
    expectNoProtocol(row);
  });

  it("the live event draws the same row and replaces the queued preview", () => {
    const preview = messages.appendChild(new Node_("div"));
    preview.className = "msg user queued";
    preview.dataset.requestId = "req-f";
    preview.dataset.queuePreview = "1";
    preview.appendChild(new Node_("div")).textContent = PROMPT.slice(0, 160);
    const row = showLiveUserMessage(
      {
        message_id: "m-live",
        request_id: "req-f",
        role: "user",
        content: PROMPT,
        review_followup: LABEL,
      },
      messages as unknown as ParentNode,
    ) as unknown as Node_;
    expect(messages.children).toEqual([row]);
    expect(row.classList.contains("review-followup")).toBe(true);
    expect(row.querySelectorAll(".review-followup-item")).toHaveLength(2);
    expectNoProtocol(row);
    // The same message again (a reload's REST read already drew it): kept.
    expect(showLiveUserMessage({ message_id: "m-live", content: PROMPT, review_followup: LABEL }, messages as unknown as ParentNode)).toBeNull();
  });

  it("an ordinary user message is still a bubble", () => {
    const row = renderStored({ role: "user", content: "Fit the IC50 curves" }) as unknown as Node_;
    expect(row.querySelector(".bubble")!.textContent).toBe("Fit the IC50 curves");
    expect(row.classList.contains("review-followup")).toBe(false);
  });
});
