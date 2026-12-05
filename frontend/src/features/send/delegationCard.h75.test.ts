/**
 * H-75: a delegation card's "Show details" was one line of raw JSON
 * (`child_id`, `stop_reason`, `request_id`…) and the card showed
 * `turns 2/64`. Details are now a label/value table per child; the raw
 * envelope is only behind "Copy raw data".
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { childDetailRows } from "./delegationCard";
import { buildStepCard } from "./step";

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

/** Just enough DOM for a step card (no jsdom here). */
class El {
  tagName: string;
  classes = new Set<string>();
  children: El[] = [];
  parent: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty: () => {} };
  title = "";
  href = "";
  attrs: Record<string, string> = {};
  onclick: ((event?: unknown) => unknown) | null = null;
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
  set innerHTML(value: string) {
    this.children = [];
    this.text = outsideTags(String(value));
  }
  get innerHTML(): string {
    return this.text;
  }
  get firstChild(): El | null {
    return this.children[0] ?? null;
  }
  get isConnected(): boolean {
    return false;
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
  contains(node: El | null): boolean {
    for (let cur = node; cur; cur = cur.parent) if (cur === this) return true;
    return false;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
  getAttribute(name: string): string | null {
    return this.attrs[name] ?? null;
  }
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

const RAW = JSON.stringify([{ child_id: "c-1", request_id: "req-1", attempt_id: "att-1", stop_reason: "submitted" }]);

function fanOut(): Record<string, unknown> {
  return {
    step_id: "d-1",
    kind: "delegate",
    status: "done",
    title: "Delegating",
    input: { children: [{ title: "Independent" }, { title: "Correlated" }] },
    output: {
      raw: RAW,
      children: [
        {
          child_id: "c-1",
          title: "Independent",
          task_status: "completed",
          turns: 2,
          max_turns: 64,
          frame_id: "f-child-1",
          summary: "Type-I error 0.049 over 2000 runs.",
          limitations: ["single seed"],
          artifacts: ["independent.csv"],
          duration_s: 72,
          usage: { input_tokens: 41200, output_tokens: 1800 },
        },
        {
          child_id: "c-2",
          title: "Correlated",
          task_status: "failed",
          turns: 64,
          max_turns: 64,
          error: "max_turns exhausted before completion",
        },
      ],
    },
  };
}

let clipboard: string[] = [];

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  clipboard = [];
  vi.stubGlobal("requestAnimationFrame", () => 1);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    createTextNode: (text: string) => {
      const node = new El("#text");
      node.textContent = text;
      return node;
    },
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  });
  vi.stubGlobal("navigator", { clipboard: { writeText: async (text: string) => void clipboard.push(text) } });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function openCard(): El {
  const card = buildStepCard(fanOut()).card as unknown as El;
  if (!card.classes.has("open")) card.querySelector(".s-head")!.onclick!();
  return card;
}

describe("a delegation card's details (H-75)", () => {
  it("are a label/value table, never the raw envelope or the turn counter", () => {
    const card = openCard();
    const text = card.textContent;
    expect(text).not.toContain("turns 2/64");
    expect(text).not.toContain("request_id");
    expect(text).not.toContain('"child_id"');
    expect(card.querySelectorAll(".s-json").length).toBe(0);
    const toggle = card.querySelector(".dlg-details")!.querySelector(".s-out-tgl")!;
    expect(toggle.textContent).toBe("Show details");
    toggle.onclick!();
    const labels = card.querySelectorAll("dt").map((node) => node.textContent);
    expect(labels).toContain("Conclusion");
    expect(labels).toContain("Limitations");
    expect(labels).toContain("Files");
    expect(labels).toContain("Duration");
    expect(labels).toContain("Tokens");
    const values = card.querySelectorAll("dd").map((node) => node.textContent);
    expect(values).toContain("Type-I error 0.049 over 2000 runs.");
    expect(values).toContain("independent.csv");
    expect(values).toContain("41k in · 1.8k out");
    expect(values).toContain("max_turns exhausted before completion");
  });

  it("put the raw envelope on the clipboard, not on the card", async () => {
    const card = openCard();
    const copy = card.querySelector(".dlg-copy-raw")!;
    expect(copy.textContent).toBe("Copy raw data");
    copy.onclick!();
    for (let i = 0; i < 5; i++) await Promise.resolve();
    expect(clipboard).toEqual([RAW]);
    expect(card.textContent).not.toContain("req-1");
  });

  it("word every label in Chinese", async () => {
    await setLang("zh");
    const rows = childDetailRows({ task_status: "completed", summary: "完成", duration_s: 5, usage: { input_tokens: 10, output_tokens: 2 } });
    expect(rows.map(([key]) => key)).toEqual(["kvStatus", "kvConclusion", "kvDuration", "kvTokens"]);
    const card = openCard();
    card.querySelector(".dlg-details")!.querySelector(".s-out-tgl")!.onclick!();
    const labels = card.querySelectorAll("dt").map((node) => node.textContent);
    expect(labels).toContain("结论");
    expect(card.querySelector(".dlg-copy-raw")!.textContent).toBe("复制原始数据");
  });
});
