import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { reviewerText } from "./review-copy";
import { buildStepCard, relabelStepCards } from "./step";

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

/** Just enough DOM for a review card (no jsdom here). */
class El {
  tagName: string;
  classes = new Set<string>();
  children: El[] = [];
  parent: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty: () => {} };
  title = "";
  onclick: (() => unknown) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  get parentElement(): El | null {
    return this.parent;
  }
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.classes.add(n)),
    remove: (...names: string[]) => names.forEach((n) => this.classes.delete(n)),
    contains: (name: string) => this.classes.has(name),
    toggle: (name: string, on?: boolean) => {
      const next = on === undefined ? !this.classes.has(name) : on;
      if (next) this.classes.add(name);
      else this.classes.delete(name);
      return next;
    },
  };
  set className(value: string) {
    this.classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get className(): string {
    return [...this.classes].join(" ");
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  get innerHTML(): string {
    return this.text;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.text = outsideTags(String(value));
  }
  get firstChild(): El | null {
    return this.children[0] ?? null;
  }
  get isConnected(): boolean {
    let node: El = this;
    while (node.parent) node = node.parent;
    return node.tagName === "BODY";
  }
  appendChild(child: El): El {
    child.remove();
    child.parent = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: El, ref: El | null): El {
    if (!ref) return this.appendChild(child);
    child.remove();
    child.parent = this;
    this.children.splice(this.children.indexOf(ref), 0, child);
    return child;
  }
  remove(): void {
    if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  replaceWith(node: El): void {
    const parent = this.parent;
    if (!parent) return;
    node.remove();
    parent.children.splice(parent.children.indexOf(this), 1, node);
    node.parent = parent;
    this.parent = null;
  }
  contains(node: El | null): boolean {
    for (let cur = node; cur; cur = cur.parent) if (cur === this) return true;
    return false;
  }
  setAttribute(): void {}
  removeAttribute(): void {}
  querySelector(sel: string): El | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): El[] {
    const out: El[] = [];
    const want = sel.startsWith(".") ? sel.slice(1).split(".") : null;
    const walk = (node: El): void => {
      for (const child of node.children) {
        if (want ? want.every((c) => child.classes.has(c)) : child.tagName === sel.toUpperCase()) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  const body = new El("body");
  const messages = body.appendChild(new El("div"));
  const byId: Record<string, El> = { messages };
  vi.stubGlobal("requestAnimationFrame", () => 1);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    createTextNode: (text: string) => {
      const node = new El("#text");
      node.textContent = text;
      return node;
    },
    getElementById: (id: string) => byId[id] ?? null,
    querySelector: (sel: string) => (sel.startsWith("#") ? (byId[sel.slice(1)] ?? null) : null),
    querySelectorAll: () => [],
  });
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

describe("H-13: the review card says who reviewed", () => {
  it("names a second reviewer model", () => {
    const card = buildStepCard({
      step_id: "r-second",
      kind: "review",
      title: "Reviewer",
      status: "done",
      summary: "No issues found",
      input: { mode: "auto", model: "second-model" },
      output: {
        verdict: "pass",
        issues: [],
        reviewer: { model: "second-model", choice: "second_model", same_model_as_agent: false },
      },
    }).card as unknown as El;
    expect(card.querySelector(".review-by")!.textContent).toBe("Reviewed by second-model");
    // Under the head: a collapsed passing card still shows it.
    expect(card.classes.has("open")).toBe(false);
  });

  it("says when the model that answered reviewed itself, in the UI language", async () => {
    const step = {
      step_id: "r-same",
      kind: "review",
      title: "Reviewer",
      status: "running",
      input: {
        mode: "auto",
        model: "worker-model",
        reviewer: { model: "worker-model", choice: "agent", same_model_as_agent: true },
      },
    };
    const handle = buildStepCard(step);
    const card = handle.card as unknown as El;
    expect(card.querySelector(".review-by")!.textContent).toBe(
      "Reviewed by the same model that wrote the answer (worker-model)",
    );
    await setLang("zh");
    expect(reviewerText(step.input.reviewer)).toBe("由写出回答的同一模型审阅（worker-model）");
    relabelStepCards();
  });

  it("adds nothing to a review recorded before the reviewer was kept", () => {
    const card = buildStepCard({
      step_id: "r-old",
      kind: "review",
      title: "Reviewer",
      status: "done",
      input: { mode: "auto", model: "worker-model" },
      output: { verdict: "pass", issues: [] },
    }).card as unknown as El;
    expect(card.querySelector(".review-by")).toBeNull();
    expect(reviewerText(undefined)).toBe("");
    expect(reviewerText({ model: "" })).toBe("");
  });
});
