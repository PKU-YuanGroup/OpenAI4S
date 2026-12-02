/**
 * H-74: a child frame's address showed an empty "Start a new analysis" screen
 * with a live composer under the child's role ("SCIENTIST"). While the open
 * frame is a sub-agent, its own page is shown read-only -- the brief, result,
 * Cells and files -- with a way back to the parent; the composer, Send and the
 * title field cannot be used; any other frame keeps the ordinary view.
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

const dom = vi.hoisted(() => ({ nodes: new Map<string, unknown>(), titles: [] as string[] }));
vi.mock("./dom", () => ({
  $: (selector: string) => dom.nodes.get(selector) ?? null,
  el: (tag: string, className?: string | null, text?: string | null) => {
    const node = document.createElement(tag) as unknown as El;
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  },
  enableComposer: vi.fn(),
  setTitle: (name: string) => dom.titles.push(name),
  framePath: (fid: string, pid?: string | null) => `/projects/${pid || "default"}/frames/${fid}`,
}));
vi.mock("./icon", () => ({ iconEl: () => document.createElement("svg") }));
const artifacts = vi.hoisted(() => ({ applyArtifactDeepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));
vi.mock("../artifacts/ui", () => artifacts);

import { setLang } from "../../i18n/runtime";
import { _titleName, currentId, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { binds } from "./binds";
import { enableComposer } from "./dom";
import { checkSubagentPage, subagentT, type SubagentPage } from "./subagent";

const PAGE: SubagentPage = {
  frame_id: "f-child",
  project_id: "p-1",
  title: "seed 7",
  role: "GENERAL",
  status: "done",
  task_status: "completed",
  parent: { frame_id: "f-root", title: "Power study", is_session: true },
  brief: "Simulate seed 7 and write seed7.csv.",
  result: { summary: "Wrote one row for seed 7.", limitations: ["single seed"] },
  usage: { input_tokens: 41200, output_tokens: 1800 },
  duration_s: 72,
  cells: [{ cell_index: 1, code: "open('seed7.csv', 'w')", stdout: "rows written: 1", status: "ok" }],
  steps: [],
  artifacts: [{ artifact_id: "a-1", version_id: "v-1", filename: "seed7.csv" }],
};

let column: El;
let messages: El;
let composer: El;
let send: El;
let titleInput: El;

function view(): El | undefined {
  return column.children.find((child) => child.id === "subagent-view");
}

function answer(status: number, body: unknown): void {
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify(body), { status }));
}

beforeEach(async () => {
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
  });
  await setLang("en");
  resetStoreFields();
  vi.mocked(enableComposer).mockClear();
  column = new El("div");
  messages = new El("div");
  column.appendChild(messages);
  composer = new El("textarea");
  send = new El("button");
  titleInput = new El("input");
  dom.nodes.clear();
  dom.titles.length = 0;
  dom.nodes.set("#messages", messages);
  dom.nodes.set("#composer", composer);
  dom.nodes.set("#send-btn", send);
  dom.nodes.set("#conv-title", titleInput);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function open(fid: string, status: number, body: unknown): Promise<void> {
  currentId.value = fid;
  answer(status, body);
  await checkSubagentPage(fid);
  const shown = view();
  dom.nodes.set("#subagent-view", shown);
}

describe("a sub-agent's own page (H-74)", () => {
  it("shows its brief, result, Cells and files in place of the empty session", async () => {
    await open("f-child", 200, PAGE);
    const page = view();
    expect(page).toBeDefined();
    const text = page!.textContent;
    expect(text).toContain(subagentT("subagentPage.banner", "Power study"));
    expect(text).toContain("Simulate seed 7 and write seed7.csv.");
    expect(text).toContain("Wrote one row for seed 7.");
    expect(text).toContain("single seed");
    expect(text).toContain("open('seed7.csv', 'w')");
    expect(text).toContain("rows written: 1");
    expect(text).toContain("seed7.csv");
    expect(text).toContain("43k tokens");
    expect(messages.classes.has("subagent-hidden")).toBe(true);
    expect(_titleName.value).toBe("seed 7");
    expect(dom.titles).toContain("seed 7");
  });

  it("cannot be written to, and offers the way back to the parent", async () => {
    project.value = "p-1";
    const opened: string[] = [];
    const original = binds.openConversation;
    binds.openConversation = (fid) => {
      opened.push(fid);
    };
    try {
      await open("f-child", 200, PAGE);
      expect(composer.disabled).toBe(true);
      expect(composer.placeholder).toBe(subagentT("subagentPage.placeholder"));
      expect(send.disabled).toBe(true);
      expect(titleInput.readOnly).toBe(true);
      view()!.querySelector(".subagent-back")!.onclick!();
      expect(opened).toEqual(["f-root"]);
      view()!.querySelector(".subagent-file")!.onclick!();
      expect(artifacts.applyArtifactDeepLink).toHaveBeenCalledWith({ artifactId: "a-1", versionId: "v-1" });
    } finally {
      binds.openConversation = original;
    }
  });

  it("leaves an ordinary session alone and gives everything back after a child", async () => {
    await open("f-root", 404, { code: "not_a_subagent_frame" });
    expect(view()).toBeUndefined();
    expect(composer.disabled).toBe(false);

    await open("f-child", 200, PAGE);
    expect(view()).toBeDefined();
    await open("f-root", 404, { code: "not_a_subagent_frame" });
    expect(view()).toBeUndefined();
    expect(messages.classes.has("subagent-hidden")).toBe(false);
    expect(titleInput.readOnly).toBe(false);
    expect(send.disabled).toBe(false);
    expect(enableComposer).toHaveBeenCalled();
  });

  it("stays read-only when the session open re-enables the composer after it", async () => {
    // The browser: open.ts's enableComposer ran after the page was up and
    // the textarea came back. Stand in for the attribute observer.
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
    const fire = (target: unknown): void => {
      for (const entry of observers) if (entry.live && entry.targets.includes(target)) entry.callback();
    };
    vi.stubGlobal("MutationObserver", FakeObserver);
    await open("f-child", 200, PAGE);
    composer.disabled = false;
    composer.placeholder = "Ask anything";
    send.disabled = false;
    fire(composer);
    expect(composer.disabled).toBe(true);
    expect(composer.placeholder).toBe(subagentT("subagentPage.placeholder"));
    expect(send.disabled).toBe(true);

    await open("f-root", 404, { code: "not_a_subagent_frame" });
    composer.disabled = false;
    fire(composer);
    expect(composer.disabled).toBe(false);
  });

  it("words the page in Chinese", async () => {
    await setLang("zh");
    await open("f-child", 200, PAGE);
    const text = view()!.textContent;
    expect(text).toContain("任务书");
    expect(text).toContain("返回父会话");
  });
});
