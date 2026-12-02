/**
 * R1-UIC-1: H-74 made a sub-agent's frame a read-only page, but only the
 * composer, Send and the title were locked. In the browser, on a child's page
 * the session options button opened the full menu and its Memory row sent
 * `PATCH /frames/<child>/review-settings {"memory_enabled":false}`; attach,
 * the model picker, the send menu and voice input stayed live, and a file
 * dropped on the composer uploaded into the child. Those controls are now
 * disabled while the page is up, and a drop on the composer is refused.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class El {
  tagName: string;
  id = "";
  classes = new Set<string>();
  children: El[] = [];
  parentNode: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = {};
  title = "";
  href = "";
  disabled = false;
  readOnly = false;
  placeholder = "";
  attrs: Record<string, string> = {};
  onclick: ((event?: unknown) => unknown) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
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
  appendChild(child: El): El {
    child.remove();
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: El, ref: El | null): El {
    child.remove();
    child.parentNode = this;
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at < 0) this.children.push(child);
    else this.children.splice(at, 0, child);
    return child;
  }
  remove(): void {
    if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
    this.parentNode = null;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
  closest(selector: string): El | null {
    const want = selector.slice(1);
    for (let node: El | null = this; node; node = node.parentNode) if (node.classes.has(want)) return node;
    return null;
  }
  querySelectorAll(sel: string): El[] {
    const want = sel.slice(1);
    const out: El[] = [];
    const walk = (node: El): void => {
      for (const child of node.children) {
        if (child.classes.has(want)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel: string): El | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
}

const dom = vi.hoisted(() => ({ nodes: new Map<string, unknown>() }));
vi.mock("./dom", () => ({
  $: (selector: string) => dom.nodes.get(selector) ?? null,
  el: (tag: string, className?: string | null, text?: string | null) => {
    const node = document.createElement(tag) as unknown as El;
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  },
  enableComposer: vi.fn(),
  setTitle: vi.fn(),
  framePath: (fid: string, pid?: string | null) => `/projects/${pid || "default"}/frames/${fid}`,
}));
vi.mock("./icon", () => ({ iconEl: () => document.createElement("svg") }));
vi.mock("../artifacts/ui", () => ({ applyArtifactDeepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { checkSubagentPage, subagentPageShown, type SubagentPage } from "./subagent";

const PAGE: SubagentPage = {
  frame_id: "f-child",
  project_id: "p-1",
  title: "seed 7",
  parent: { frame_id: "f-root", title: "Power study", is_session: true },
  brief: "Simulate seed 7.",
};

const CONTROLS = ["#attach-btn", "#session-options-btn", "#mic-btn", "#send-menu-btn", "#model-select"];

/** Document-level listeners, kept across the per-test `document` stubs. */
const listeners: Array<{ type: string; fn: (event: unknown) => void; capture: unknown }> = [];

let column: El;
let wrap: El;
let controls: Record<string, El>;

beforeEach(async () => {
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    addEventListener: (type: string, fn: (event: unknown) => void, capture: unknown) =>
      listeners.push({ type, fn, capture }),
  });
  await setLang("en");
  resetStoreFields();
  column = new El("div");
  const messages = new El("div");
  column.appendChild(messages);
  wrap = new El("div");
  wrap.className = "composer-wrap";
  dom.nodes.clear();
  dom.nodes.set("#messages", messages);
  dom.nodes.set("#composer", new El("textarea"));
  dom.nodes.set("#send-btn", new El("button"));
  dom.nodes.set("#conv-title", new El("input"));
  controls = {};
  for (const selector of CONTROLS) {
    const button = new El("button");
    wrap.appendChild(button);
    controls[selector] = button;
    dom.nodes.set(selector, button);
  }
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function open(fid: string, status: number, body: unknown): Promise<void> {
  currentId.value = fid;
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify(body), { status }));
  await checkSubagentPage(fid);
}

function drop(target: El): { prevented: boolean; stopped: boolean } {
  const seen = { prevented: false, stopped: false };
  const event = {
    target,
    preventDefault: () => (seen.prevented = true),
    stopPropagation: () => (seen.stopped = true),
  };
  for (const entry of listeners) if (entry.type === "drop" && entry.capture === true) entry.fn(event);
  return seen;
}

describe("nothing on a sub-agent's page writes to the child (R1-UIC-1)", () => {
  it("disables attach, session options, voice, the send menu and the model picker, then gives them back", async () => {
    await open("f-child", 200, PAGE);
    expect(subagentPageShown("f-child")).toBe(true);
    for (const selector of CONTROLS) expect([selector, controls[selector]!.disabled]).toEqual([selector, true]);

    await open("f-root", 404, { code: "not_a_subagent_frame" });
    expect(subagentPageShown("f-root")).toBe(false);
    expect(subagentPageShown("f-child")).toBe(false);
    for (const selector of CONTROLS) expect([selector, controls[selector]!.disabled]).toEqual([selector, false]);
  });

  it("puts the lock back when something re-enables one of them", async () => {
    const observers: { callback: () => void; targets: unknown[]; live: boolean }[] = [];
    class FakeObserver {
      private entry: { callback: () => void; targets: unknown[]; live: boolean };
      constructor(callback: () => void) {
        this.entry = { callback, targets: [], live: true };
        observers.push(this.entry);
      }
      observe(target: unknown): void {
        this.entry.targets.push(target);
      }
      disconnect(): void {
        this.entry.live = false;
      }
    }
    vi.stubGlobal("MutationObserver", FakeObserver);
    await open("f-child", 200, PAGE);
    const options = controls["#session-options-btn"]!;
    options.disabled = false;
    for (const entry of observers) if (entry.live && entry.targets.includes(options)) entry.callback();
    expect(options.disabled).toBe(true);
  });

  it("refuses a file dropped on the composer while the child's page is up, and only then", async () => {
    await open("f-child", 200, PAGE);
    const onComposer = new El("div");
    wrap.appendChild(onComposer);
    expect(drop(onComposer)).toEqual({ prevented: true, stopped: true });
    // Elsewhere on the page (the right panel's own drag and drop) is left alone.
    expect(drop(new El("div"))).toEqual({ prevented: false, stopped: false });

    await open("f-root", 404, { code: "not_a_subagent_frame" });
    expect(drop(onComposer)).toEqual({ prevented: false, stopped: false });
  });
});
