/**
 * H-76: three sub-agents each wrote a CSV and every card read
 * `"artifacts": []`. The envelope now carries `files_written` (what the
 * child's own kernel wrote; those become its Artifacts at the parent Cell's
 * capture), and the card lists them with its artifacts.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { childDetailRows, childFiles } from "./delegationCard";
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
  addEventListener(): void {}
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

function fanOut(): Record<string, unknown> {
  return {
    step_id: "d-76",
    kind: "delegate",
    status: "done",
    title: "Delegating",
    input: { children: [{ title: "seed 1" }, { title: "seed 2" }] },
    output: {
      raw: "[]",
      children: [
        { child_id: "c-1", title: "seed 1", task_status: "completed", artifacts: [], files_written: ["seed1.csv"] },
        { child_id: "c-2", title: "seed 2", task_status: "completed", artifacts: [], files_written: ["seed2.csv"] },
      ],
    },
  };
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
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
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a sub-agent's own files (H-76)", () => {
  it("are listed on its card even before they are its Artifacts", () => {
    const card = buildStepCard(fanOut()).card as unknown as El;
    if (!card.classes.has("open")) card.querySelector(".s-head")!.onclick!();
    const meta = card.querySelectorAll(".dlg-meta").map((node) => node.textContent);
    expect(meta.some((line) => line.includes("seed1.csv"))).toBe(true);
    expect(meta.some((line) => line.includes("seed2.csv"))).toBe(true);
  });

  it("are counted once beside its registered artifacts", () => {
    const child = { artifacts: ["seed1.csv"], files_written: ["seed1.csv", "notes.txt"] };
    expect(childFiles(child)).toEqual(["seed1.csv", "notes.txt"]);
    const files = childDetailRows(child).find(([key]) => key === "kvFiles");
    expect(files?.[1]).toBe("seed1.csv, notes.txt");
  });
});
