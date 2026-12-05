/**
 * H-74: the frame id on a sub-agent's card was a dead label. It is now a link
 * to that child's own page: its address is the child frame's, and a plain
 * click opens it in place.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { binds } from "../sessions/binds";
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

function oneChild(): Record<string, unknown> {
  return {
    step_id: "d-74",
    kind: "delegate",
    status: "done",
    title: "Delegating",
    input: { children: [{ title: "seed 7" }] },
    output: {
      raw: "[]",
      children: [{ child_id: "c-7", title: "seed 7", task_status: "completed", frame_id: "f-child-7" }],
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

function openCard(): El {
  const card = buildStepCard(oneChild()).card as unknown as El;
  if (!card.classes.has("open")) card.querySelector(".s-head")!.onclick!();
  return card;
}

describe("a sub-agent card's frame id (H-74)", () => {
  it("is a link to that child's own page", () => {
    project.value = "p-1";
    const ref = openCard().querySelector(".dlg-frame-ref")!;
    expect(ref.tagName).toBe("A");
    expect(ref.href).toBe("/projects/p-1/frames/f-child-7");
    expect(ref.title).toContain("f-child-7");
  });

  it("opens the child page in place on a plain click, and leaves a modified click to the browser", () => {
    project.value = "p-1";
    const opened: Array<[string, string | null | undefined]> = [];
    const original = binds.openConversation;
    binds.openConversation = (fid, pid) => {
      opened.push([fid, pid]);
    };
    try {
      const ref = openCard().querySelector(".dlg-frame-ref")!;
      let prevented = false;
      ref.onclick!({ preventDefault: () => (prevented = true), stopPropagation: () => {}, button: 0 });
      expect(prevented).toBe(true);
      expect(opened).toEqual([["f-child-7", "p-1"]]);
      ref.onclick!({ metaKey: true, preventDefault: () => (prevented = false), button: 0 });
      expect(opened.length).toBe(1);
    } finally {
      binds.openConversation = original;
    }
  });
});
