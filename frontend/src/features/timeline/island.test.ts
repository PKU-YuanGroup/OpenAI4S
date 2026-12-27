/**
 * Behaviour of the imperative Timeline island against a small fake DOM.
 *
 * Vitest runs in node, so this file carries its own element double: enough
 * of the DOM for the island to build, re-render and reconcile — a selector
 * matcher for the `#id` / `.class` / `tag` / `[attr]` / descendant forms the
 * island uses, focus that is lost when an element leaves the document (as a
 * browser blurs a detached node), and listener bookkeeping so leaks show up.
 */

import { effect } from "@preact/signals";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// M-45: confirmations are the workbench's own dialog; a test answers through dialogMock.
const dialogMock = vi.hoisted(() => ({ answer: (_text: string): boolean => false, text: null as string | null }));
vi.mock("../chrome/dialog", () => ({
  askConfirm: async (text: string) => dialogMock.answer(text),
  askText: async () => dialogMock.text,
  showNotice: async () => undefined,
}));
import { resetStoreFields } from "../../stores/signal-field";
import { artifacts, artifactsFrameGeneration, artifactsFrameId } from "../../stores/artifacts";
import { _kc, pendingReplIdentity } from "../../stores/notebook";
import { delegationState, executionQueue } from "../../stores/timeline";
import { activeTab, dock } from "../../stores/ui";
import { setNotebookRenderImpl } from "../notebook/scroll";
import { kernelView } from "../notebook/kernel";
import { nbT } from "../notebook/copy";
import { scheduleWorkbenchRefresh as notebookScheduleWorkbenchRefresh } from "../notebook/kernel";
import { onEvent } from "../ws/registry";
import {
  activateSessionBranch,
  loadWorkbenchState,
  mergeDelegationChildEvent,
  resetComputeTasks,
  scheduleWorkbenchRefresh,
  rememberExecutionState,
  renderActionTimeline,
  renderBranchPanel,
  renderContextPanel,
  renderDelegationPanel,
  renderSecurityPanel,
} from "./island";
import { timelineLocalClock, timelineOverviewExactTime } from "./model";
import { actionErrorText, queueT, timelineT, workbenchT } from "./copy";
import { noteQueuedTurnStarted, noteSteeringDelivered, queuedFollowUpCount, renderQueueStrip } from "./queue";
import { installTimeline } from "./index";
import { S } from "./s";
import {
  sanitizeActionTimeline,
  sanitizeBranches,
  sanitizeContext,
  sanitizeRecoveryActions,
  sanitizeRevertPreview,
  sanitizeSecurity,
} from "./sanitize";
import { queueRefusalText } from "../chrome/queue-refusal";
import { branchT, provenanceT } from "../execution/copy";
import { restoreBranchKernel } from "../execution/branch";
import { LANG, setLang, t } from "../../i18n/runtime";
import { _openGen, sessions } from "../../stores/session";
import { isChildFrame } from "../sessions/frameKind";

type Listener = (event: FakeEvent) => void;
type FakeEvent = { type: string; target?: FakeElement; key?: string; [key: string]: unknown };

const kebab = (name: string) => name.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());

class FakeClassList {
  constructor(private owner: FakeElement) {}
  private get list(): string[] {
    return this.owner.className.split(/\s+/).filter(Boolean);
  }
  add(...names: string[]): void {
    const next = this.list;
    names.forEach((name) => {
      if (!next.includes(name)) next.push(name);
    });
    this.owner.className = next.join(" ");
  }
  remove(...names: string[]): void {
    this.owner.className = this.list.filter((name) => !names.includes(name)).join(" ");
  }
  contains(name: string): boolean {
    return this.list.includes(name);
  }
  toggle(name: string, force?: boolean): boolean {
    const on = force === undefined ? !this.contains(name) : force;
    if (on) this.add(name);
    else this.remove(name);
    return on;
  }
}

class FakeElement {
  [key: string]: unknown;
  tagName: string;
  id = "";
  className = "";
  attrs = new Map<string, string>();
  kids: FakeElement[] = [];
  parentNode: FakeElement | null = null;
  ownerDocument: FakeDocument;
  listeners = new Map<string, Set<Listener>>();
  classList = new FakeClassList(this);
  style: Record<string, unknown> & { setProperty: (k: string, v: string) => void; getPropertyValue: (k: string) => string };
  dataset: Record<string, string>;
  scrollTop = 0;
  scrollLeft = 0;
  scrollHeight = 0;
  clientHeight = 0;
  offsetHeight = 0;
  offsetWidth = 0;
  disabled = false;
  value = "";
  private text = "";

  constructor(doc: FakeDocument, tag: string) {
    this.ownerDocument = doc;
    this.tagName = tag.toUpperCase();
    const props: Record<string, string> = {};
    this.style = Object.assign(Object.create(null), {
      setProperty: (k: string, v: string) => {
        props[k] = v;
      },
      getPropertyValue: (k: string) => props[k] || "",
    });
    const attrs = this.attrs;
    this.dataset = new Proxy({} as Record<string, string>, {
      get: (_t, key) => (typeof key === "string" ? attrs.get("data-" + kebab(key)) : undefined),
      set: (_t, key, value) => {
        attrs.set("data-" + kebab(String(key)), String(value));
        return true;
      },
      deleteProperty: (_t, key) => {
        attrs.delete("data-" + kebab(String(key)));
        return true;
      },
      has: (_t, key) => typeof key === "string" && attrs.has("data-" + kebab(key)),
    });
  }

  get children(): FakeElement[] {
    return this.kids;
  }
  get childNodes(): FakeElement[] {
    return this.kids;
  }
  get firstChild(): FakeElement | null {
    return this.kids[0] || null;
  }
  get lastChild(): FakeElement | null {
    return this.kids[this.kids.length - 1] || null;
  }
  get firstElementChild(): FakeElement | null {
    return this.firstChild;
  }
  get lastElementChild(): FakeElement | null {
    return this.lastChild;
  }
  get parentElement(): FakeElement | null {
    return this.parentNode;
  }
  get isConnected(): boolean {
    let node: FakeElement | null = this;
    while (node) {
      if (node === this.ownerDocument.documentElement) return true;
      node = node.parentNode;
    }
    return false;
  }
  get textContent(): string {
    return this.kids.length ? this.kids.map((kid) => kid.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.detachAll();
    this.text = value == null ? "" : String(value);
  }
  set innerHTML(value: string) {
    this.detachAll();
    this.text = "";
    this.html = String(value);
  }
  get innerHTML(): string {
    return String(this.html || "");
  }

  setAttribute(name: string, value: string): void {
    if (name === "class") this.className = String(value);
    else if (name === "id") this.id = String(value);
    else this.attrs.set(name, String(value));
  }
  getAttribute(name: string): string | null {
    if (name === "class") return this.className;
    if (name === "id") return this.id || null;
    return this.attrs.has(name) ? (this.attrs.get(name) as string) : null;
  }
  hasAttribute(name: string): boolean {
    return this.getAttribute(name) != null;
  }
  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }

  private dropFocusWithin(node: FakeElement): void {
    // A browser blurs a focused element the moment it leaves the document,
    // even when it is only being moved; model that so moves are visible.
    const focused = this.ownerDocument.focused;
    if (focused && node.contains(focused)) {
      this.ownerDocument.focused = null;
      this.ownerDocument.blurs += 1;
    }
  }
  private detachAll(): void {
    this.kids.forEach((kid) => {
      this.dropFocusWithin(kid);
      kid.parentNode = null;
    });
    // Emptied, the box has nothing to scroll: a browser clamps it to the top.
    if (this.kids.length) this.scrollTop = 0;
    this.kids = [];
  }
  private adopt(node: FakeElement): FakeElement[] {
    if (node.tagName === "#FRAGMENT") {
      const moved = node.kids.slice();
      node.detachAll();
      return moved;
    }
    if (node.parentNode) node.remove();
    return [node];
  }
  appendChild<T extends FakeElement>(node: T): T {
    this.adopt(node).forEach((kid) => {
      kid.parentNode = this;
      this.kids.push(kid);
    });
    this.text = "";
    return node;
  }
  append(...nodes: FakeElement[]): void {
    nodes.forEach((node) => this.appendChild(node));
  }
  insertBefore<T extends FakeElement>(node: T, ref: FakeElement | null): T {
    if (!ref) return this.appendChild(node);
    const moved = this.adopt(node);
    const at = this.kids.indexOf(ref);
    moved.forEach((kid) => {
      kid.parentNode = this;
    });
    this.kids.splice(at < 0 ? this.kids.length : at, 0, ...moved);
    return node;
  }
  replaceChildren(...nodes: FakeElement[]): void {
    this.detachAll();
    this.text = "";
    nodes.forEach((node) => this.appendChild(node));
  }
  remove(): void {
    if (!this.parentNode) return;
    this.dropFocusWithin(this);
    const parent = this.parentNode;
    parent.kids = parent.kids.filter((kid) => kid !== this);
    this.parentNode = null;
  }
  replaceWith(node: FakeElement): void {
    const parent = this.parentNode;
    if (!parent) return;
    parent.insertBefore(node, this);
    this.remove();
  }
  contains(node: unknown): boolean {
    let current = node as FakeElement | null;
    while (current) {
      if (current === this) return true;
      current = current.parentNode;
    }
    return false;
  }
  matches(selector: string): boolean {
    return matchesSelector(this, selector);
  }
  closest(selector: string): FakeElement | null {
    let node: FakeElement | null = this;
    while (node) {
      if (node.tagName !== "#FRAGMENT" && node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  querySelectorAll(selector: string): FakeElement[] {
    const found: FakeElement[] = [];
    const walk = (node: FakeElement) => {
      node.kids.forEach((kid) => {
        if (kid.matches(selector)) found.push(kid);
        walk(kid);
      });
    };
    walk(this);
    return found;
  }
  querySelector(selector: string): FakeElement | null {
    return this.querySelectorAll(selector)[0] || null;
  }
  addEventListener(type: string, listener: Listener): void {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }
  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }
  dispatchEvent(event: FakeEvent): boolean {
    event.target = event.target || this;
    let node: FakeElement | null = this;
    while (node) {
      node.listeners.get(event.type)?.forEach((listener) => listener(event));
      const handler = node["on" + event.type];
      if (typeof handler === "function") (handler as (e: FakeEvent) => void).call(node, event);
      node = node.parentNode;
    }
    return true;
  }
  click(): void {
    if (this.disabled) return;
    this.dispatchEvent({ type: "click" });
  }
  focus(): void {
    if (this.disabled || !this.isConnected) return;
    this.ownerDocument.focused = this;
  }
  blur(): void {
    if (this.ownerDocument.focused === this) this.ownerDocument.focused = null;
  }
  getBoundingClientRect() {
    return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };
  }
  setSelectionRange(start: number, end: number): void {
    this.selectionStart = start;
    this.selectionEnd = end;
  }
}

function matchesCompound(node: FakeElement, compound: string): boolean {
  const parts = compound.match(/(^[a-zA-Z][\w-]*)|(#[\w-]+)|(\.[\w-]+)|(\[[^\]]+\])/g) || [];
  if (parts.join("") !== compound) throw new Error(`fake DOM cannot match selector part: ${compound}`);
  return parts.every((part) => {
    if (part[0] === "#") return node.id === part.slice(1);
    if (part[0] === ".") return node.classList.contains(part.slice(1));
    if (part[0] === "[") {
      const [, name, value] = part.match(/^\[([\w-]+)(?:=["']?([^"'\]]*)["']?)?\]$/) || [];
      if (!name) return false;
      const actual = node.getAttribute(name);
      return value === undefined ? actual != null : actual === value;
    }
    return node.tagName === part.toUpperCase();
  });
}

function matchesSelector(node: FakeElement, selector: string): boolean {
  const chain = selector.trim().split(/\s+/);
  if (!matchesCompound(node, chain[chain.length - 1] as string)) return false;
  let ancestor = node.parentNode;
  for (let index = chain.length - 2; index >= 0; index -= 1) {
    while (ancestor && !matchesCompound(ancestor, chain[index] as string)) ancestor = ancestor.parentNode;
    if (!ancestor) return false;
    ancestor = ancestor.parentNode;
  }
  return true;
}

class FakeDocument {
  focused: FakeElement | null = null;
  /** Focus lost because the focused element left the document. */
  blurs = 0;
  listeners = new Map<string, Set<Listener>>();
  documentElement: FakeElement;
  body: FakeElement;
  constructor() {
    this.documentElement = new FakeElement(this, "html");
    this.body = new FakeElement(this, "body");
    this.documentElement.appendChild(this.body);
  }
  get activeElement(): FakeElement {
    return this.focused && this.focused.isConnected ? this.focused : this.body;
  }
  createElement(tag: string): FakeElement {
    return new FakeElement(this, tag);
  }
  createElementNS(_ns: string, tag: string): FakeElement {
    return new FakeElement(this, tag);
  }
  createDocumentFragment(): FakeElement {
    return new FakeElement(this, "#fragment");
  }
  querySelectorAll(selector: string): FakeElement[] {
    return this.documentElement.querySelectorAll(selector);
  }
  querySelector(selector: string): FakeElement | null {
    return this.documentElement.querySelector(selector);
  }
  getElementById(id: string): FakeElement | null {
    return this.querySelector("#" + id);
  }
  addEventListener(type: string, listener: Listener): void {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }
  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }
  listenerCount(type: string): number {
    return this.listeners.get(type)?.size || 0;
  }
  /** Deliver an event to document-level listeners, as if it bubbled up from `target`. */
  fire(type: string, target: FakeElement | null = null): void {
    this.listeners.get(type)?.forEach((listener) => listener({ type, target: target || undefined }));
  }
}

let mountedDocument: FakeDocument | null = null;

function mountDocument(): FakeDocument {
  const doc = new FakeDocument();
  mountedDocument = doc;
  for (const id of ["dock-timeline", "queue-strip"]) {
    const node = doc.createElement("div");
    node.id = id;
    doc.body.appendChild(node);
  }
  vi.stubGlobal("document", doc);
  return doc;
}

type Route = { path: string; method: string; body: unknown };

function stubApi(respond: (path: string, method: string) => unknown = () => ({ ok: true })): Route[] {
  const calls: Route[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
      const path = String(url).replace(/^.*\/api\/v1/, "");
      const method = init?.method || "GET";
      calls.push({ path, method, body: init?.body ? JSON.parse(init.body) : undefined });
      const payload = respond(path, method);
      return {
        ok: payload !== undefined,
        status: payload === undefined ? 404 : 200,
        text: async () => JSON.stringify(payload === undefined ? { error: "missing" } : payload),
      };
    }),
  );
  return calls;
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

let stubbedFrames: { run: () => void } | null = null;

/** requestAnimationFrame that runs only when a test says a frame has passed. */
function stubFrames(): { run: () => void; pending: () => number } {
  let queue = new Map<number, () => void>();
  let next = 1;
  vi.stubGlobal("requestAnimationFrame", (callback: () => void) => {
    const id = next++;
    queue.set(id, callback);
    return id;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => {
    queue.delete(id);
  });
  const frames = {
    run: () => {
      const due = queue;
      queue = new Map();
      due.forEach((callback) => callback());
    },
    pending: () => queue.size,
  };
  stubbedFrames = frames;
  return frames;
}

type Observer = { observed: unknown[]; disconnected: boolean };

function stubResizeObserver(): Observer[] {
  const made: Observer[] = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      record: Observer = { observed: [], disconnected: false };
      constructor() {
        made.push(this.record);
      }
      observe(node: unknown) {
        this.record.observed.push(node);
      }
      disconnect() {
        this.record.disconnected = true;
      }
    },
  );
  return made;
}

function group(id: string, ordinal: number, overrides: Record<string, unknown> = {}) {
  return {
    group_id: id,
    ordinal,
    turn_id: "turn-1",
    kind: "code",
    title: "Action " + ordinal,
    status: "completed",
    attempts: [
      { attempt_ordinal: 1, allocated_at: 1000 + ordinal, started_at: 1100 + ordinal, finished_at: 1200 + ordinal },
    ],
    events: [],
    ...overrides,
  };
}

function showTimeline(frameId: string, groups: unknown[], branchId = "branch-" + frameId): void {
  S.currentId = frameId;
  S.activeTab = "timeline";
  S.actionTimeline = sanitizeActionTimeline({ root_frame_id: frameId, branch_id: branchId, groups });
}

function queued(executionId: string, preview = "follow-up") {
  return {
    execution_id: executionId,
    status: "queued",
    owner: { kind: "agent", id: "turn-" + executionId },
    queue_position: 1,
    metadata: { preview },
  };
}

beforeEach(() => {
  resetStoreFields();
  resetComputeTasks();
});

afterEach(() => {
  dialogMock.answer = () => false;
  // The island keeps its repaint scheduler in module state: end any press or
  // composition a failed test left open and let queued frames run, so the
  // next test's repaints are neither held nor already "queued".
  mountedDocument?.fire("pointerup");
  mountedDocument?.fire("compositionend");
  stubbedFrames?.run();
  stubbedFrames?.run();
  mountedDocument = null;
  stubbedFrames = null;
  // Cancel a refresh or resync a test left scheduled, on the clock that
  // scheduled it. resetStoreFields drops the handle without clearing it, so a
  // real-timer test's refresh used to fire ~180ms later inside whatever test
  // was running then -- on a slow CI runner, a full re-read recorded by the
  // delegation-only test.
  clearTimeout(S._workbenchTimer);
  clearTimeout(S._branchConversationTimer);
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("queue strip", () => {
  it("is published for the session lane, which clears the previous session's strip", () => {
    const doc = mountDocument();
    const target: Record<string, unknown> = {};
    installTimeline(target);
    expect(typeof target.renderQueueStrip).toBe("function");

    S.currentId = "frame-a";
    S.executionQueue = { owner: null, queue: [queued("exec-a")] };
    renderQueueStrip();
    const strip = doc.getElementById("queue-strip")!;
    expect(strip.querySelectorAll(".queue-row")).toHaveLength(1);

    // What openConversation does on a switch: reset session state, then
    // enableComposer(true) -> callLane("renderQueueStrip").
    S.currentId = "frame-b";
    S.executionQueue = null;
    (target.renderQueueStrip as () => void)();
    expect(strip.querySelectorAll(".queue-row")).toHaveLength(0);
    expect(strip.classList.contains("hidden")).toBe(true);
  });

  it("offers to stop the running turn so the queued message starts now (TURN-5)", () => {
    const doc = mountDocument();
    const stop = doc.createElement("button");
    stop.id = "cancel-btn";
    doc.body.appendChild(stop);
    const pressed = vi.fn();
    stop.onclick = pressed;
    S.currentId = "frame-a";
    S.executionQueue = { owner: null, queue: [queued("exec-a")] };
    renderQueueStrip();
    const now = doc.querySelector("#queue-strip .queue-send-now")!;
    expect(now.textContent).toBe("Stop and send now");
    now.click();
    // The one Stop path, once: a second press would stop the message that just started.
    expect(pressed).toHaveBeenCalledTimes(1);
    now.click();
    expect(pressed).toHaveBeenCalledTimes(1);
    // A stop already in flight hides Stop; the strip's button then does nothing.
    stop.classList.add("hidden");
    renderQueueStrip();
    doc.querySelector("#queue-strip .queue-send-now")!.click();
    expect(pressed).toHaveBeenCalledTimes(1);
  });

  it("every tab shows a queued message as a queued bubble, and a drop made elsewhere (M-21, SYNC-1)", () => {
    const doc = mountDocument();
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
    const hintLine = doc.createElement("div");
    hintLine.id = "composer-hint";
    doc.body.appendChild(hintLine);
    const said = vi.fn((text: string) => {
      hintLine.textContent = text;
    });
    vi.stubGlobal("hint", said);
    // This tab sent "alpha" (its 202 has not named the execution yet); another tab sent "beta".
    const own = doc.createElement("div");
    own.className = "msg user queued";
    own.dataset.requestId = "web-a";
    host.appendChild(own);
    const alpha = { ...queued("exec-a", "alpha"), metadata: { preview: "alpha", request_id: "web-a" } };
    const beta = { ...queued("exec-b", "beta"), metadata: { preview: "beta", request_id: "web-b" } };
    const running = { ...queued("exec-run"), status: "running" };
    S.currentId = "frame-a";
    S.executionQueue = { owner: running, queue: [alpha, beta] };
    renderQueueStrip();
    renderQueueStrip();
    const rows = () => (host.querySelectorAll(".msg.user") as unknown as HTMLElement[]).map((row) => row);
    // Its own bubble is recognised by the request id; "beta" is drawn once, from the preview.
    expect(rows()).toHaveLength(2);
    expect(own.dataset.executionId).toBe("exec-a");
    const drawn = rows()[1]!;
    expect(drawn.dataset.executionId).toBe("exec-b");
    expect(drawn.dataset.queuePreview).toBe("1");
    expect(drawn.classList.contains("queued")).toBe(true);
    expect(drawn.querySelector(".bubble")!.textContent).toBe("beta");
    expect(drawn.querySelector(".msg-queued")!.textContent).toBe("Queued · not sent yet");

    // "beta" is dropped in another tab; "alpha" starts. Only "beta" reads as dropped.
    hintLine.textContent = t("queue.accepted");
    S.executionQueue = { owner: { ...alpha, status: "running" }, queue: [] };
    renderQueueStrip();
    expect(drawn.classList.contains("cancelled")).toBe(true);
    expect(own.classList.contains("cancelled")).toBe(false);
    expect(said.mock.calls.at(-1)?.[0]).toBe(t("queue.cancelled"));
  });

  it("after a failed turn asks before the held messages run, and runs them on request (M-31)", async () => {
    const doc = mountDocument();
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
    const calls = stubApi(() => ({ ok: true, released: 2 }));
    S.currentId = "frame-a";
    S.executionQueue = {
      owner: null,
      queue: [{ ...queued("exec-h1", "KM by EGFR"), held: true }, { ...queued("exec-h2", "and by TP53"), held: true }],
    };
    renderQueueStrip();
    expect(doc.querySelector("#queue-strip .queue-head-t")!.textContent).toBe(
      "The last turn failed. Run the 2 queued messages?",
    );
    // Nothing is running, so "stop and send now" has nothing to stop.
    expect(doc.querySelector("#queue-strip .queue-send-now")).toBeNull();
    // Each one can still be dropped, and its bubble says it is on hold.
    expect(doc.querySelectorAll("#queue-strip .queue-cancel")).toHaveLength(2);
    expect(host.querySelector(".msg.user .msg-queued")!.textContent).toBe("On hold · the last turn failed");
    // Stop would hand the session to none of them.
    expect(queuedFollowUpCount()).toBe(0);
    const run = doc.querySelector("#queue-strip .queue-resume") as unknown as HTMLButtonElement;
    expect(run.textContent).toBe("Run them");
    run.click();
    run.click();
    await flush();
    expect(calls.map((call) => [call.method, call.path])).toEqual([
      ["POST", "/frames/frame-a/execution-queue/resume"],
    ]);
    // One held message: the question counts it as one.
    S.executionQueue = { owner: null, queue: [{ ...queued("exec-h1", "KM by EGFR"), held: true }] };
    renderQueueStrip();
    expect(doc.querySelector("#queue-strip .queue-head-t")!.textContent).toBe(
      "The last turn failed. Run the queued message?",
    );
    expect(doc.querySelector("#queue-strip .queue-resume")!.textContent).toBe("Run it");
  });

  it("a queued bubble whose execution started is not marked dropped by a late queue event", () => {
    const doc = mountDocument();
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
    S.currentId = "frame-a";
    S.executionQueue = { owner: null, queue: [queued("exec-c", "gamma")] };
    renderQueueStrip();
    const drawn = host.querySelector(".msg.user")!;
    // Started, and already finished, before the queue event that drops it arrived.
    rememberExecutionState({ execution_id: "exec-c", owner: { kind: "agent", id: "turn-exec-c" }, status: "running" });
    S.executionQueue = { owner: null, queue: [] };
    renderQueueStrip();
    expect(drawn.classList.contains("cancelled")).toBe(false);
  });

  it("does not offer to edit a queued message from a cut preview it drew", () => {
    const doc = mountDocument();
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
    S.currentId = "frame-a";
    S.executionQueue = { owner: null, queue: [queued("exec-d", "x".repeat(159) + "…")] };
    renderQueueStrip();
    expect(host.querySelector(".msg.user")!.dataset.queuePreview).toBe("1");
    expect((doc.querySelector("#queue-strip .queue-edit") as unknown as HTMLButtonElement).disabled).toBe(true);
  });

  it("cancels a queued row in the session that queued it, not the one now open", async () => {
    const doc = mountDocument();
    const calls = stubApi(() => ({ ok: true }));
    vi.stubGlobal("hint", vi.fn());
    S.currentId = "frame-a";
    S.executionQueue = { owner: null, queue: [queued("exec-a")] };
    renderQueueStrip();
    S.currentId = "frame-b";
    doc.querySelector("#queue-strip .queue-cancel")!.click();
    await flush();
    expect(calls.map((call) => call.path)).toEqual(["/frames/frame-a/cancel"]);
  });

  it("sends one cancel however often the ✕ is pressed while it is pending", async () => {
    const doc = mountDocument();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        posts.push(String(url));
        await gate;
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true }) };
      }),
    );
    vi.stubGlobal("hint", vi.fn());
    S.currentId = "frame-c";
    S.executionQueue = { owner: null, queue: [queued("exec-c")] };
    renderQueueStrip();
    const first = doc.querySelector("#queue-strip .queue-cancel")!;
    first.click();
    first.click();
    // A queue update re-renders the row while the request is still out.
    renderQueueStrip();
    const again = doc.querySelector("#queue-strip .queue-cancel")!;
    expect(again.disabled).toBe(true);
    (again.onclick as () => void)();
    release();
    await flush();
    await flush();
    expect(posts).toHaveLength(1);
    // Accepted: until the queue stops listing it, the row cannot be sent again.
    expect(doc.querySelector("#queue-strip .queue-cancel")!.disabled).toBe(true);
  });

  it("shows what the user wrote, never the ticket's branch, execution or profile ids", () => {
    const doc = mountDocument();
    S.currentId = "frame-ids";
    S.executionQueue = {
      owner: null,
      queue: [
        {
          ...queued("exec-1a024afbd38943d1adff57c92774b6ca", "再画一张箱线图"),
          branch_id: "f-7b6633dadc1a",
          metadata: { preview: "再画一张箱线图", model_profile_id: "prof-9", model_profile_revision: 3 },
        },
      ],
    };
    renderQueueStrip();
    const text = doc.getElementById("queue-strip")!.textContent;
    expect(text).toContain("再画一张箱线图");
    for (const internal of ["exec-1a024afbd", "f-7b6633dadc1a", "prof-9"]) {
      expect(text).not.toContain(internal);
    }
  });

  it("Edit takes the queued message out of the queue and back into the composer, in full", async () => {
    const doc = mountDocument();
    const calls = stubApi(() => ({ ok: true }));
    const hints: string[] = [];
    vi.stubGlobal("hint", (message: string) => hints.push(message));
    const messages = doc.createElement("div");
    messages.id = "messages";
    doc.body.appendChild(messages);
    const bubbleRow = doc.createElement("div");
    bubbleRow.className = "msg user queued";
    bubbleRow.dataset.executionId = "exec-e";
    const bubble = doc.createElement("div");
    bubble.className = "bubble";
    const full = "第一行\n第二行：" + "很长的说明".repeat(60);
    bubble.textContent = full;
    bubbleRow.appendChild(bubble);
    messages.appendChild(bubbleRow);
    const composer = doc.createElement("textarea");
    composer.id = "composer";
    doc.body.appendChild(composer);
    S.currentId = "frame-e";
    S.executionQueue = { owner: null, queue: [queued("exec-e", full.replace(/\s+/g, " ").slice(0, 159) + "…")] };
    renderQueueStrip();
    const edit = doc.querySelector("#queue-strip .queue-edit")!;
    expect(edit.disabled).toBe(false);
    edit.click();
    await flush();
    await flush();
    expect(calls).toHaveLength(1);
    expect(calls[0]!.path).toBe("/frames/frame-e/cancel");
    expect((calls[0]!.body as { execution_id: string; reason: string }).execution_id).toBe("exec-e");
    expect((calls[0]!.body as { reason: string }).reason).toContain("edit");
    expect(composer.value).toBe(full);
    expect(bubbleRow.isConnected).toBe(false);
    expect(doc.activeElement).toBe(composer);
    expect(hints.at(-1)).toBe(queueT("queueRow.editing"));
  });

  it("Edit keeps a draft already in the composer and takes nothing out of the queue", async () => {
    const doc = mountDocument();
    const calls = stubApi(() => ({ ok: true }));
    const hints: string[] = [];
    vi.stubGlobal("hint", (message: string) => hints.push(message));
    const composer = doc.createElement("textarea");
    composer.id = "composer";
    composer.value = "my unsent draft";
    doc.body.appendChild(composer);
    S.currentId = "frame-f";
    S.executionQueue = { owner: null, queue: [queued("exec-f", "short follow-up")] };
    renderQueueStrip();
    doc.querySelector("#queue-strip .queue-edit")!.click();
    await flush();
    expect(calls).toHaveLength(0);
    expect(composer.value).toBe("my unsent draft");
    expect(hints.at(-1)).toBe(queueT("queueRow.editBusy"));
  });

  it("does not offer Edit when this tab has only the cut-off start of the message", () => {
    const doc = mountDocument();
    S.currentId = "frame-g";
    S.executionQueue = { owner: null, queue: [queued("exec-g", "x".repeat(159) + "…")] };
    renderQueueStrip();
    const edit = doc.querySelector("#queue-strip .queue-edit")!;
    expect(edit.disabled).toBe(true);
    expect(edit.title).toBe(queueT("queueRow.editUnavailable"));
  });

  it("says when a message this tab queued starts running", () => {
    const doc = mountDocument();
    const hints: string[] = [];
    vi.stubGlobal("hint", (message: string) => hints.push(message));
    const messages = doc.createElement("div");
    messages.id = "messages";
    doc.body.appendChild(messages);
    const row = doc.createElement("div");
    row.className = "msg user queued";
    row.dataset.executionId = "exec-next";
    const bubble = doc.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = "然后把结果画出来";
    row.appendChild(bubble);
    messages.appendChild(row);
    expect(noteQueuedTurnStarted("exec-other")).toBe(false);
    expect(hints).toEqual([]);
    expect(noteQueuedTurnStarted("exec-next")).toBe(true);
    expect(hints).toEqual([queueT("queueRow.started", "然后把结果画出来")]);
    // After a Stop that also stopped background cells, the line keeps saying so.
    noteQueuedTurnStarted("exec-next", "已停止，并停止了本回合启动的 1 个后台任务");
    expect(hints.at(-1)).toBe(
      "已停止，并停止了本回合启动的 1 个后台任务；" + queueT("queueRow.started", "然后把结果画出来"),
    );
  });

  it("counts the queued follow-ups a Stop hands the session to", () => {
    S.executionQueue = {
      owner: null,
      queue: [queued("exec-1"), queued("exec-2"), { ...queued("exec-3"), owner: { kind: "user_repl", id: "r" } }],
    };
    expect(queuedFollowUpCount()).toBe(2);
    S.executionQueue = null;
    expect(queuedFollowUpCount()).toBe(0);
  });

  it("offers the ✕ again when the cancel was refused", async () => {
    const doc = mountDocument();
    const calls = stubApi(() => ({ ok: false, reason: "not queued" }));
    vi.stubGlobal("hint", vi.fn());
    S.currentId = "frame-d";
    S.executionQueue = { owner: null, queue: [queued("exec-d")] };
    renderQueueStrip();
    doc.querySelector("#queue-strip .queue-cancel")!.click();
    await flush();
    await flush();
    const retry = doc.querySelector("#queue-strip .queue-cancel")!;
    expect(retry.disabled).toBe(false);
    retry.click();
    await flush();
    expect(calls).toHaveLength(2);
  });
});

describe("timeline view lifetime", () => {
  it("is destroyed through the window lane after the session reset cleared S._timelineView", () => {
    const doc = mountDocument();
    stubFrames();
    const observers = stubResizeObserver();
    const target: Record<string, unknown> = {};
    installTimeline(target);
    showTimeline("frame-a", [group("g-1", 1)]);
    renderActionTimeline();
    expect(doc.listenerCount("keydown")).toBe(1);
    expect(observers).toHaveLength(1);

    // messages/open.ts: resetSessionScoped() nulls the view, then
    // callLane("destroyActionTimelineView").
    S._timelineView = null;
    expect(typeof target.destroyActionTimelineView).toBe("function");
    (target.destroyActionTimelineView as () => void)();
    expect(doc.listenerCount("keydown")).toBe(0);
    expect(observers[0]!.disconnected).toBe(true);
  });

  it("releases the previous view when a new one replaces it, even if nobody destroyed it", () => {
    const doc = mountDocument();
    stubFrames();
    const observers = stubResizeObserver();
    for (const frame of ["frame-a", "frame-b", "frame-c"]) {
      S._timelineView = null;
      showTimeline(frame, [group("g-" + frame, 1)]);
      renderActionTimeline();
    }
    expect(doc.listenerCount("keydown")).toBe(1);
    expect(observers.map((observer) => observer.disconnected)).toEqual([true, true, false]);
  });
});

describe("revert preview", () => {
  const branches = (head: string) => ({
    root_frame_id: "frame-r",
    branch_id: "main",
    capabilities: { revert: true, revert_preview: true },
    branches: [
      {
        branch_id: "main",
        head_checkpoint_id: head,
        checkpoints: [{ checkpoint_id: "cp-target" }, { checkpoint_id: "cp-head" }, { checkpoint_id: "cp-next" }],
      },
    ],
  });
  const preview = {
    branch_id: "main",
    current_checkpoint_id: "cp-head",
    target_checkpoint_id: "cp-target",
    can_apply: true,
    messages: { delta: -2 },
    notebook: { delta: -1 },
    workspace: { writes_count: 0, deletes_count: 0, conflicts_count: 0 },
    artifacts: { added_count: 0, removed_count: 0 },
  };
  const revertButton = () => renderBranchPanel().querySelector(".revert-preview button");

  function previewed(): void {
    mountDocument();
    S.currentId = "frame-r";
    S.activeTab = "notebook";
    S.branchState = { ...branches("cp-head"), revert_preview: preview };
  }

  it("survives a workbench refresh while the branch head has not moved", async () => {
    previewed();
    stubApi((path) => (path === "/frames/frame-r/branches" ? branches("cp-head") : undefined));
    await loadWorkbenchState("frame-r", true);
    expect(S.branchState.revert_preview).toEqual(preview);
    expect(revertButton()).not.toBeNull();
  });

  it("survives a branch projection pushed over the socket", () => {
    previewed();
    installTimeline({});
    onEvent({ type: "branch_state", frame_id: "frame-r", ...branches("cp-head") });
    expect(S.branchState.revert_preview).toEqual(preview);
  });

  it("is dropped once the head moved, because its diff no longer describes the branch", async () => {
    previewed();
    stubApi((path) => (path === "/frames/frame-r/branches" ? branches("cp-next") : undefined));
    await loadWorkbenchState("frame-r", true);
    expect(S.branchState.revert_preview).toBeNull();
    expect(revertButton()).toBeNull();
  });
});

describe("notebook-driven workbench refresh", () => {
  it("reaches the timeline once installTimeline has run", async () => {
    vi.useFakeTimers();
    mountDocument();
    const calls = stubApi(() => undefined);
    installTimeline({});
    S.currentId = "frame-w";
    // notebook_cell_finished / kernel_status call the notebook's scheduler.
    notebookScheduleWorkbenchRefresh(0);
    await vi.advanceTimersByTimeAsync(5);
    expect(calls.map((call) => call.path)).toContain("/frames/frame-w/branches");
  });
});

describe("shared notebook helpers", () => {
  it("invalidating the kernel cache repaints the notebook's kernel chips", () => {
    mountDocument();
    vi.stubGlobal("loadExecutionLog", undefined);
    S.currentId = "frame-k";
    pendingReplIdentity.value = {
      frame_id: "frame-k",
      execution_id: "exec-k",
      owner: { kind: "user_repl", id: "repl-1" },
    };
    _kc.value = { ..._kc.value, id: "frame-k", st: { repl_enabled: true }, stAt: 1 };
    const before = _kc.value;
    rememberExecutionState({ execution_id: "exec-k", status: "completed" });
    expect(pendingReplIdentity.value).toBeNull();
    // The notebook's KernelSync re-reads the kernel when `_kc` is replaced, so
    // the invalidation must publish a new, emptied cache rather than edit it.
    expect(_kc.value).not.toBe(before);
    expect(_kc.value.st).toBeNull();
  });

  it("a finished REPL run repaints an open Notebook", () => {
    vi.useFakeTimers();
    mountDocument();
    vi.stubGlobal("loadExecutionLog", undefined);
    S.currentId = "frame-r";
    dock.value = { open: true, tab: "notebook" };
    activeTab.value = "notebook";
    let painted = 0;
    setNotebookRenderImpl(() => {
      painted += 1;
    });
    try {
      pendingReplIdentity.value = {
        frame_id: "frame-r",
        execution_id: "exec-r",
        owner: { kind: "user_repl", id: "repl-1" },
      };
      rememberExecutionState({ execution_id: "exec-r", status: "completed" });
      vi.runAllTimers();
      expect(painted).toBe(1);
    } finally {
      setNotebookRenderImpl(null);
      vi.useRealTimers();
    }
  });
});

describe("signal writes publish new objects", () => {
  /** Every value a subscriber was notified with. */
  function watch<T>(read: () => T): { seen: T[]; stop: () => void } {
    const seen: T[] = [];
    const stop = effect(() => {
      seen.push(read());
    });
    return { seen, stop };
  }

  it("an execution_owner event notifies executionQueue subscribers", () => {
    vi.useFakeTimers();
    mountDocument();
    stubApi(() => undefined);
    installTimeline({});
    S.currentId = "frame-o";
    S.executionQueue = { owner: null, queue: [], queued_count: 0 };
    const { seen, stop } = watch(() => executionQueue.value as { owner: unknown } | null);
    onEvent({
      type: "execution_owner",
      frame_id: "frame-o",
      execution_id: "exec-o",
      owner: { kind: "agent", id: "turn-o" },
    });
    stop();
    expect(seen).toHaveLength(2);
    expect((seen[1] as { owner: { owner: { kind: string } } }).owner.owner.kind).toBe("agent");
  });

  it("merging a delegation child event notifies delegationState subscribers", () => {
    const initial = {
      root_frame_id: "frame-d",
      initialized: true,
      budget: null,
      stats: { total: 1, pending: 0, running: 1, done: 0, failed: 0, stopped: 0 },
      children: [{ child_id: "c-1", status: "running" }],
    };
    S.delegationState = initial;
    const { seen, stop } = watch(() => delegationState.value);
    mergeDelegationChildEvent({ child: { child_id: "c-1", status: "done" } });
    mergeDelegationChildEvent({ child: { child_id: "c-2", status: "running" } });
    stop();
    expect(seen).toHaveLength(3);
    expect(S.delegationState.stats).toMatchObject({ total: 2, done: 1, running: 1 });
    // The object subscribers already hold is left as it was.
    expect(initial.children).toEqual([{ child_id: "c-1", status: "running" }]);
  });

  it("a socket child without evidence does not erase evidence already loaded", () => {
    const sha = "ab".repeat(32);
    S.delegationState = {
      root_frame_id: "frame-d",
      initialized: true,
      budget: null,
      stats: { total: 1, pending: 0, running: 0, done: 1, failed: 0, stopped: 0 },
      children: [
        {
          child_id: "c-1",
          status: "done",
          artifact_evidence: {
            scope: "version_and_producer",
            items: [
              {
                filename: "kept.csv",
                artifact_id: "a-kept",
                version_id: "v-kept",
                checksum: sha,
                size_bytes: 4,
                capture_kind: null,
                producing_cell_id: null,
                cell_status: null,
                verdict: "verified_version_and_producer",
                reasons: ["no_cell_receipt"],
              },
            ],
            total: 1,
            truncated: false,
          },
        },
      ],
    };
    mergeDelegationChildEvent({ child: { child_id: "c-1", status: "done", name: "scout" } });
    expect(S.delegationState.children[0].artifact_evidence.items[0].version_id).toBe("v-kept");
  });
});

describe("delegation evidence panel", () => {
  const scope =
    "仅核对版本记录、sha256 记录、快照文件存在与大小，以及生产者为该子智能体。若记录了生产单元，则要求该单元成功；没有单元回执的版本仍可能通过。核对发生在子智能体完成时，面板打开期间不会重新核对。未重新计算内容哈希；不代表科学结论或统计有效性。";

  it("renders both verdicts, truncation, unavailable, and the scope note once", async () => {
    mountDocument();
    const original = LANG;
    const sha = "cd".repeat(32);
    try {
      await setLang("en");
      expect(provenanceT("evidenceScope")).toContain("not recomputed");
      expect(provenanceT("evidenceScope")).toContain("without a Cell receipt can still pass");
      await setLang("zh");
      expect(provenanceT("evidenceScope")).toBe(scope);
      S.delegationState = {
        root_frame_id: "frame-e",
        initialized: true,
        budget: null,
        stats: { total: 3, pending: 0, running: 0, done: 3, failed: 0, stopped: 0 },
        children: [
          {
            child_id: "c-checked",
            name: "checked",
            status: "done",
            artifact_evidence: {
              scope: "version_and_producer",
              total: 13,
              truncated: true,
              items: [
                {
                  filename: "ok.csv",
                  artifact_id: "a-ok",
                  version_id: "v-ok",
                  checksum: sha,
                  size_bytes: 8,
                  capture_kind: "head_checksum_reused",
                  producing_cell_id: "cell-ok",
                  cell_status: "ok",
                  verdict: "verified_version_and_producer",
                  reasons: ["no_cell_receipt"],
                },
                {
                  filename: "bad.csv",
                  artifact_id: "a-bad",
                  version_id: "v-bad",
                  checksum: null,
                  size_bytes: null,
                  capture_kind: null,
                  producing_cell_id: null,
                  cell_status: null,
                  verdict: "insufficient_evidence",
                  reasons: ["no_checksum"],
                },
              ],
            },
          },
          {
            child_id: "c-down",
            name: "down",
            status: "done",
            artifact_evidence: {
              scope: "version_and_producer",
              items: [],
              total: 0,
              truncated: false,
              unavailable: true,
            },
          },
          { child_id: "c-plain", name: "plain", status: "done" },
        ],
      };
      const panel = renderDelegationPanel();
      const text = panel.textContent ?? "";
      expect(panel.querySelectorAll(".delegation-evidence-scope")).toHaveLength(1);
      expect(panel.querySelector(".delegation-evidence-scope")?.textContent).toBe(scope);
      expect(text.split(scope).length - 1).toBe(1);
      expect(panel.querySelectorAll(".delegation-evidence")).toHaveLength(2);
      expect(text).toContain("版本与归属已核对 1 · 证据不足 1");
      expect(text).toContain("仅显示前 2 项 / 共 13 项");
      expect(text).toContain("复用已有版本");
      expect(text).toContain("单元成功");
      expect(panel.querySelector(".delegation-evidence-list")?.getAttribute("data-details-key")).toBe(
        "delegation-evidence:c-checked",
      );
      expect(
        panel.querySelector(".delegation-evidence-list summary")?.getAttribute("data-focus-key"),
      ).toBe("summary:delegation-evidence:c-checked");
      expect(text).toContain("证据不可用");
      expect(text).toContain("ok.csv");
      expect(text).toContain("v-ok");
      expect(text).toContain("sha256 " + sha.slice(0, 12));
      expect(text).toContain("版本与归属已核对");
      expect(text).toContain("证据不足");
      expect(text).toContain("无 sha256 记录");
      expect(text).toContain("无单元回执");
      expect(text).not.toContain("原生写入");
      const unavailable = panel.querySelectorAll(".delegation-evidence")[1];
      expect(unavailable?.textContent).toContain("证据不可用");
      expect(unavailable?.querySelectorAll(".delegation-evidence-row")).toHaveLength(0);
      expect(unavailable?.textContent).not.toContain("版本与归属已核对 0");
    } finally {
      await setLang(original);
    }
  });
});

describe("workbench refresh", () => {
  function serve(frameId: string, groups: unknown[]) {
    const base = "/frames/" + frameId;
    const payloads: Record<string, unknown> = {
      [base + "/action-timeline?limit=500"]: { root_frame_id: frameId, branch_id: "main", groups },
      [base + "/branches"]: { branch_id: "main", branches: [{ branch_id: "main", checkpoints: [] }] },
      [base + "/context"]: { token_count: 12, layers: [{ name: "system", token_count: 12 }] },
      [base + "/security"]: { sandbox: { state: "active", enforced: true } },
      [base + "/delegations"]: { children: [] },
      [base + "/recovery"]: { status: "none" },
      [base + "/recovery/actions"]: { actions: [] },
      [base + "/compute/tasks"]: { tasks: [] },
      [base + "/execution-queue"]: { owner: null, queue: [] },
    };
    return stubApi((path) => payloads[path]);
  }

  it("that brings nothing new keeps every state object and ledger row", async () => {
    const doc = mountDocument();
    const frames = stubFrames();
    showTimeline("frame-s", [group("g-1", 1)]);
    serve("frame-s", [group("g-1", 1)]);
    await loadWorkbenchState("frame-s", true);
    frames.run();
    const held = ["actionTimeline", "branchState", "contextState", "securityState", "executionQueue"].map(
      (name) => S[name],
    );
    const button = doc.querySelector('.timeline-ledger-row[data-group-id="g-1"] .timeline-row-button');
    expect(button).not.toBeNull();
    await loadWorkbenchState("frame-s", true);
    frames.run();
    ["actionTimeline", "branchState", "contextState", "securityState", "executionQueue"].forEach(
      (name, index) => expect(S[name]).toBe(held[index]),
    );
    expect(doc.querySelector('.timeline-ledger-row[data-group-id="g-1"] .timeline-row-button')).toBe(button);
  });
});


describe("socket-driven repaint", () => {
  const checkpoints = (extra: string[] = []) => ({
    branch_id: "main",
    capabilities: { checkpoint: true, fork: true, revert_preview: true },
    branches: [
      {
        branch_id: "main",
        head_checkpoint_id: "cp-1",
        checkpoints: [
          { checkpoint_id: "cp-1", reason: "manual" },
          ...extra.map((id) => ({ checkpoint_id: id, reason: "manual" })),
          { checkpoint_id: "cp-auto", reason: "cell", internal: true },
        ],
      },
    ],
  });

  function shown(doc: FakeDocument): void {
    installTimeline({});
    showTimeline("frame-p", [group("g-1", 1), group("g-2", 2)]);
    S.branchState = sanitizeBranches(checkpoints());
    S.contextState = sanitizeContext({
      layers: [{ name: "system" }],
      compaction_history: [{ archive_id: "arc-1", tokens_before: 90, tokens_after: 30 }],
    });
    renderActionTimeline();
    expect(doc.querySelector("details.internal-checkpoints")).not.toBeNull();
  }

  it("keeps open details, the search box's focus and caret, the scroll position and the ledger", () => {
    const doc = mountDocument();
    const frames = stubFrames();
    stubApi(() => undefined);
    shown(doc);
    const dock = doc.getElementById("dock-timeline")!;
    dock.scrollTop = 120;
    doc.querySelector("details.internal-checkpoints")!.open = true;
    doc.querySelector("details.context-history")!.open = true;
    const input = doc.querySelector(".timeline-search-input")!;
    input.focus();
    input.selectionStart = 1;
    input.selectionEnd = 2;
    const blurs = doc.blurs;
    // One event rebuilds the branch panel (a new checkpoint), one leaves the
    // context panel as it was; both used to replace the whole Timeline.
    onEvent({ type: "branch_state", frame_id: "frame-p", ...checkpoints(["cp-2"]) });
    onEvent({ type: "delegation_state", frame_id: "frame-p" });
    frames.run();
    expect(doc.querySelectorAll(".checkpoint-row").length).toBeGreaterThan(2);
    expect(doc.querySelector("details.internal-checkpoints")!.open).toBe(true);
    expect(doc.querySelector("details.context-history")!.open).toBe(true);
    expect(doc.activeElement === input).toBe(true);
    expect(doc.blurs).toBe(blurs);
    expect([input.selectionStart, input.selectionEnd]).toEqual([1, 2]);
    expect(dock.scrollTop).toBe(120);
  });

  it("gives a rebuilt panel's button back its focus", () => {
    const doc = mountDocument();
    const frames = stubFrames();
    stubApi(() => undefined);
    shown(doc);
    const fork = () =>
      doc.querySelectorAll(".checkpoint-row button").find((node) => node.textContent === t("branch.fork"))!;
    const before = fork();
    before.focus();
    onEvent({ type: "branch_state", frame_id: "frame-p", ...checkpoints(["cp-2"]) });
    frames.run();
    expect(before.isConnected).toBe(false);
    expect(doc.activeElement === fork()).toBe(true);
  });

  it.each([
    ["a pointer press", "pointerdown", "pointerup"],
    ["an IME composition", "compositionstart", "compositionend"],
  ])("waits for %s to end", (_label, start, end) => {
    const doc = mountDocument();
    const frames = stubFrames();
    stubApi(() => undefined);
    shown(doc);
    const panel = doc.querySelector(".branch-panel")!;
    doc.fire(start, doc.querySelector(".checkpoint-row button"));
    onEvent({ type: "branch_state", frame_id: "frame-p", ...checkpoints(["cp-2"]) });
    frames.run();
    expect(panel.isConnected).toBe(true);
    doc.fire(end);
    // The repaint follows on the next frame, after the click this press ends in.
    expect(panel.isConnected).toBe(true);
    frames.run();
    frames.run();
    expect(panel.isConnected).toBe(false);
    expect(doc.querySelectorAll(".checkpoint-row").length).toBeGreaterThan(2);
  });
});

describe("language", () => {
  it("repaints the cached sections when the words change", async () => {
    const doc = mountDocument();
    const frames = stubFrames();
    stubApi(() => undefined);
    installTimeline({});
    showTimeline("frame-l", [group("g-1", 1)]);
    renderActionTimeline();
    const top = doc.querySelector(".timeline-top");
    const panel = doc.querySelector(".branch-panel");
    const original = LANG;
    try {
      await setLang(original === "en" ? "zh" : "en");
      frames.run();
      expect(doc.querySelector(".timeline-top")).not.toBe(top);
      expect(doc.querySelector(".branch-panel")).not.toBe(panel);
    } finally {
      await setLang(original);
    }
  });
});

describe("scheduled workbench refresh", () => {
  function recordReads(): { paths: string[]; release: () => void; hold: () => void } {
    const paths: string[] = [];
    let gate: Promise<void> | null = null;
    let open: () => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        paths.push(String(url).replace(/^.*\/api\/v1/, ""));
        if (gate) await gate;
        return { ok: true, status: 200, text: async () => "{}" };
      }),
    );
    return {
      paths,
      hold: () => {
        gate = new Promise((resolve) => {
          open = resolve;
        });
      },
      release: () => {
        gate = null;
        open();
      },
    };
  }

  beforeEach(() => {
    vi.useFakeTimers();
    mountDocument();
    installTimeline({});
    S.currentId = "frame-q";
  });

  it("re-reads only the delegation projection for a delegation event", async () => {
    const reads = recordReads();
    onEvent({ type: "delegation_progress", frame_id: "frame-q" });
    onEvent({ type: "delegation_state", frame_id: "frame-q" });
    await vi.advanceTimersByTimeAsync(100);
    expect(reads.paths).toEqual(["/frames/frame-q/delegations"]);
  });

  it("re-reads branches and recovery actions for a checkpoint", async () => {
    const reads = recordReads();
    onEvent({ type: "checkpoint_created", frame_id: "frame-q", checkpoint_id: "cp-9" });
    await vi.advanceTimersByTimeAsync(100);
    expect(reads.paths.sort()).toEqual(["/frames/frame-q/branches", "/frames/frame-q/recovery/actions"]);
  });

  it("does not start a read while one is in flight, and reads what was asked for after it", async () => {
    const reads = recordReads();
    reads.hold();
    scheduleWorkbenchRefresh(0);
    await vi.advanceTimersByTimeAsync(1);
    const first = reads.paths.length;
    expect(first).toBeGreaterThanOrEqual(9);
    onEvent({ type: "delegation_progress", frame_id: "frame-q" });
    await vi.advanceTimersByTimeAsync(100);
    expect(reads.paths).toHaveLength(first);
    reads.release();
    await vi.advanceTimersByTimeAsync(10);
    expect(reads.paths.slice(first)).toEqual(["/frames/frame-q/delegations"]);
  });
});

// I18N-1: the Timeline's titles, kinds and panel names were English in a
// Chinese UI ("Action Timeline", "Python Cell", "Branch · Checkpoint").
describe("timeline words", () => {
  it("are Chinese in a Chinese UI where the generated dictionary has English", async () => {
    const original = LANG;
    try {
      await setLang("zh");
      expect(timelineT("timeline.title")).toBe("行动时间线");
      expect(timelineT("timeline.kind.python")).toBe("Python 单元");
      expect(timelineT("branch.forkDefault", "x")).toBe("分叉 x");
      // Keys the table does not name are the dictionary's.
      expect(timelineT("timeline.refresh")).toBe(t("timeline.refresh"));
      await setLang("en");
      expect(timelineT("timeline.title")).toBe(t("timeline.title"));
    } finally {
      await setLang(original);
    }
  });
});

// VIEW-1: an install the user declined read "Permission Pause · failed ·
// env_create · —", while the chat said "Installing pydeseq2 · declined".
describe("tool rows in the chat's words", () => {
  const tool = (id: string, ordinal: number, overrides: Record<string, unknown>) => ({
    group_id: id,
    ordinal,
    turn_id: "turn-1",
    kind: "native_tools",
    attempts: [],
    ...overrides,
  });

  it("shows a declined request as declined, by its step title, with how long it took", async () => {
    const original = LANG;
    try {
      await setLang("zh");
      const doc = mountDocument();
      stubFrames();
      stubApi(() => undefined);
      installTimeline({});
      showTimeline("frame-v", [
        tool("g-install", 1, {
          title: "Installing pydeseq2",
          step_titles: ["Installing pydeseq2"],
          status: "denied",
          permission: { decision_id: "perm-1", state: "denied", scope: "once" },
          events: [
            { type: "proposed", name: "env_create", created_at: 1_000 },
            { type: "permission_pending", created_at: 1_010 },
            { type: "permission_resolved", created_at: 40_000 },
            { type: "result", name: "env_create", is_error: true, outcome: "error", created_at: 40_200 },
          ],
        }),
        tool("g-files", 2, {
          title: "Listing ., Searching in files",
          step_titles: ["Listing .", "Searching in files"],
          status: "completed",
          events: [
            { type: "proposed", name: "list_dir", created_at: 50_000 },
            { type: "proposed", name: "content_search", created_at: 50_000 },
            { type: "result", name: "list_dir", created_at: 50_120 },
            { type: "result", name: "content_search", created_at: 50_340 },
          ],
        }),
        tool("g-waiting", 3, {
          title: "Installing scanpy",
          step_titles: ["Installing scanpy"],
          status: "pending",
          permission: { decision_id: "perm-2", state: "pending" },
          events: [
            { type: "proposed", name: "env_create", created_at: 60_000 },
            { type: "permission_pending", created_at: 60_010 },
          ],
        }),
      ]);
      renderActionTimeline();
      const row = (id: string) => doc.querySelector(`.timeline-ledger-row[data-group-id="${id}"]`)!;

      const declined = row("g-install");
      expect(declined.dataset.actionKind).toBe("native_tool");
      expect(declined.querySelector(".timeline-kind-label")?.textContent).toBe(timelineT("timeline.kind.native_tool"));
      expect(declined.querySelector(".timeline-ledger-status")?.textContent).toBe("已拒绝");
      expect(declined.querySelector(".timeline-row-button")?.textContent).toBe("安装 pydeseq2");
      // Proposed at 1.0 s, its result at 40.2 s: the wait for the decision.
      expect(declined.querySelector(".timeline-ledger-duration")?.textContent).toBe("39 s");

      const files = row("g-files");
      expect(files.querySelector(".timeline-row-button")?.textContent).toBe("列出 . · 在文件中搜索");
      expect(files.querySelector(".timeline-ledger-duration")?.textContent).toBe("340 ms");
      expect(files.querySelector(".timeline-ledger-status")).toBeNull();

      // Still waiting: that one is an approval pause, and says so.
      const waiting = row("g-waiting");
      expect(waiting.dataset.actionKind).toBe("permission");
      expect(waiting.querySelector(".timeline-ledger-status")?.textContent).toBe("等待中");
      expect(waiting.querySelector(".timeline-ledger-duration")?.textContent).toBe("—");

      await setLang("en");
      renderActionTimeline();
      expect(row("g-install").querySelector(".timeline-ledger-status")?.textContent).toBe("Declined");
      expect(row("g-install").querySelector(".timeline-row-button")?.textContent).toBe("Installing pydeseq2");
    } finally {
      await setLang(original);
    }
  });

  // VIEW-1b: a decision made after a daemon restart read "Approval denied
  // after restart: env_setup" in a Chinese UI too.
  it("words a decision made after a restart in the UI language, with the tool's own name", async () => {
    const original = LANG;
    const decided = (id: string, ordinal: number, decision: unknown, title: string) => ({
      group_id: id,
      ordinal,
      turn_id: "permission-" + id,
      kind: "permission_resolution",
      status: "denied",
      title,
      restart_decision: decision,
      attempts: [],
      events: [{ type: "denied", created_at: 1_000 }],
    });
    try {
      await setLang("zh");
      const doc = mountDocument();
      stubFrames();
      stubApi(() => undefined);
      installTimeline({});
      showTimeline("frame-r", [
        decided("g-denied", 1, { decision: "denied", tool: "env_setup" }, "Approval denied after restart: env_setup"),
        decided("g-approved", 2, { decision: "approved", tool: "web_fetch" }, "Approval recorded after restart: web_fetch"),
        decided("g-unknown", 3, { decision: "denied", tool: "lab_robot" }, "Approval denied after restart: lab_robot"),
        decided("g-resolved", 4, { decision: "resolved", tool: null }, "Approval resolved after restart"),
      ]);
      renderActionTimeline();
      const title = (id: string) =>
        doc.querySelector(`.timeline-ledger-row[data-group-id="${id}"] .timeline-row-button`)?.textContent;

      expect(title("g-denied")).toBe("重启后已拒绝：往内核环境里安装包");
      expect(title("g-approved")).toBe("重启后已批准：读取网页（模式为域名）");
      // A tool the permission table does not know keeps its own name.
      expect(title("g-unknown")).toBe("重启后已拒绝：lab_robot");
      expect(title("g-resolved")).toBe("重启后已处理批准请求");
      // A decided request is a record, not a pause waiting for approval.
      const kindLabel = (id: string) =>
        doc.querySelector(`.timeline-ledger-row[data-group-id="${id}"] .timeline-kind-label`)?.textContent;
      expect(kindLabel("g-denied")).toBe("审批记录");

      await setLang("en");
      renderActionTimeline();
      expect(title("g-denied")).toBe("Declined after a restart: Install packages into the kernel environment");
      expect(title("g-resolved")).toBe("Approval request settled after a restart");
    } finally {
      await setLang(original);
    }
  });
});

// Follow-up A: only the Notebook badge stopped saying "Ended · view only" for
// a kernel that never started; the Timeline's runtime strip kept it.
describe("runtime strip", () => {
  it("says 'not started' for a kernel that never ran, and 'exited' for one that died", () => {
    const doc = mountDocument();
    const frames = stubFrames();
    stubApi(() => undefined);
    installTimeline({});
    showTimeline("frame-r", [group("g-1", 1)]);
    kernelView.value = { sid: "frame-r", st: { state: "none" }, envs: null, cur: null };
    renderActionTimeline();
    expect(doc.querySelector(".runtime-state")?.textContent).toBe(nbT("nb.kernel.notStarted"));
    // NAV-6: the branch / generation / revision ids are folded away.
    const ids = doc.querySelector(".runtime-summary details.runtime-ids") as unknown as FakeElement;
    expect(ids).toBeTruthy();
    expect(ids.open).toBeFalsy();
    kernelView.value = { sid: "frame-r", st: { state: "none", generation_id: "g-dead" }, envs: null, cur: null };
    renderActionTimeline();
    frames.run();
    expect(doc.querySelector(".runtime-state")?.textContent).toBe(nbT("nb.kernel.stateExited"));
  });
});

// NAV-6: a developer view -- raw sandbox self-test JSON, "durable-policy",
// token layers on view, and UTC times with no zone.
describe("side panels in a scientist's words", () => {
  /** Text of `node`, leaving out what sits inside a closed <details>. */
  function visibleText(node: FakeElement): string {
    if (node.tagName === "DETAILS" && !node.open) {
      const summary = node.kids.find((kid) => kid.tagName === "SUMMARY");
      return summary ? summary.textContent : "";
    }
    if (!node.kids.length) return node.textContent;
    return node.kids.map(visibleText).join(" ");
  }

  it("shows sandbox status in plain words and keeps the raw self-test under details", () => {
    mountDocument();
    S.securityState = sanitizeSecurity({
      sandbox: {
        state: "enforced",
        backend: "seatbelt",
        enforced: true,
        self_test_passed: true,
        network_policy: "blocked",
        detail: 'python: sandbox-exec detected; self-test passed: {"allowed_roots_readable": null}',
      },
      permission: { mode: "durable-policy", pending_count: 2 },
    });
    const panel = renderSecurityPanel() as unknown as FakeElement;
    const shown = visibleText(panel);
    expect(shown).not.toContain("{");
    expect(shown).not.toContain("durable-policy");
    expect(shown).toContain("macOS sandbox-exec");
    const raw = panel.querySelector("details.security-raw") as unknown as FakeElement;
    expect(raw).toBeTruthy();
    expect(raw.open).toBeFalsy();
    expect(raw.textContent).toContain("allowed_roots_readable");
  });

  it("keeps the model context's token layers in a closed diagnostics section", () => {
    mountDocument();
    S.contextState = sanitizeContext({
      token_count: 10592,
      layers: [{ name: "System prompt", kind: "system", token_count: 10592 }],
    });
    const panel = renderContextPanel() as unknown as FakeElement;
    const details = panel.querySelector("details.workbench-diagnostics") as unknown as FakeElement;
    expect(details).toBeTruthy();
    expect(details.open).toBeFalsy();
    expect(visibleText(panel)).not.toContain("10592");
  });

  it("names local times with their zone instead of UTC without one", () => {
    const ms = Date.UTC(2026, 10, 18, 12, 21, 56, 159);
    const local = new Date(ms);
    const exact = timelineOverviewExactTime(ms);
    expect(exact).not.toMatch(/Z$/);
    expect(exact).toMatch(/\(UTC[+-]\d{2}:\d{2}\)$/);
    expect(exact).toContain(
      `${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}:56.159`,
    );
    expect(timelineLocalClock(ms)).toBe(
      `${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}:56.159`,
    );
  });
});

// SET-4: the ledger sat below six panels of runtime, recovery, branch,
// sub-agent, remote compute, diagnostics and sandbox state.
describe("the timeline comes first; the technical panels share one disclosure", () => {
  function stubStorage(initial: Record<string, string> = {}): Map<string, string> {
    const store = new Map(Object.entries(initial));
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, String(value)),
    });
    return store;
  }

  function shown(): FakeDocument {
    const doc = mountDocument();
    stubFrames();
    stubResizeObserver();
    showTimeline("frame-t", [group("g-1", 1)]);
    renderActionTimeline();
    return doc;
  }

  it("puts the ledger before the panels and keeps the panels closed by default", () => {
    stubStorage();
    const doc = shown();
    const order = doc.getElementById("dock-timeline")!.children.map((node) => node.className);
    const ledger = order.findIndex((name) => name.includes("timeline-actions"));
    const technical = order.findIndex((name) => name.includes("timeline-technical"));
    expect(ledger).toBeGreaterThan(-1);
    expect(technical).toBeGreaterThan(ledger);

    const details = doc.querySelector("details.timeline-technical")!;
    expect(details.open).toBe(false);
    // Every panel is inside the disclosure, none beside the ledger.
    for (const panel of [".branch-panel", ".delegation-panel", ".context-panel", ".security-panel"]) {
      expect(details.querySelector(panel), panel).not.toBeNull();
      expect(doc.querySelector(".timeline-actions " + panel), panel).toBeNull();
    }
    expect(details.querySelector(".timeline-technical-label")!.textContent).toBe(workbenchT("wb.details"));
  });

  it("remembers what the viewer chose, and only that", () => {
    const store = stubStorage();
    const details = shown().querySelector("details.timeline-technical")!;
    details.querySelector("summary")!.click();
    details.open = true;
    details.dispatchEvent({ type: "toggle" });
    expect(store.get("os-timeline-technical")).toBe("open");
  });

  it("starts from the stored choice, and does not write back a toggle the viewer did not make", () => {
    const store = stubStorage({ "os-timeline-technical": "open" });
    const details = shown().querySelector("details.timeline-technical")!;
    expect(details.open).toBe(true);
    details.open = false;
    details.dispatchEvent({ type: "toggle" });
    expect(store.get("os-timeline-technical")).toBe("open");
  });

  it("opens for a recovery that stopped part-way, without storing that", () => {
    const store = stubStorage({ "os-timeline-technical": "closed" });
    const doc = mountDocument();
    stubFrames();
    stubResizeObserver();
    showTimeline("frame-t", [group("g-1", 1)]);
    S.recoveryState = { status: "partial", log: [] };
    renderActionTimeline();
    const details = doc.querySelector("details.timeline-technical")!;
    expect(details.open).toBe(true);
    expect(details.querySelector(".kind-recovery")).not.toBeNull();
    expect(store.get("os-timeline-technical")).toBe("closed");
  });

  it("works without storage", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    const details = shown().querySelector("details.timeline-technical")!;
    expect(details.open).toBe(false);
    details.querySelector("summary")!.click();
    expect(() => details.dispatchEvent({ type: "toggle" })).not.toThrow();
  });
});

// M-73: "Activate" dropped the kernel without asking, then said in red
// "error: … inspect Recovery" when its variables could not all be rebuilt.
describe("switching to another branch", () => {
  const projection = (current: string) => ({
    root_frame_id: "frame-b",
    branch_id: current,
    current_branch_id: current,
    capabilities: { activate: { enabled: true }, checkpoint: { enabled: true } },
    branches: [
      { branch_id: "frame-b", head_checkpoint_id: "cp-root", activatable: true, checkpoints: [] },
      {
        branch_id: "br-fork1234567890",
        name: "Fit the Cox model",
        head_checkpoint_id: "cp-q2",
        activatable: true,
        checkpoints: [],
      },
    ],
  });
  const partial = {
    ok: false,
    status: "partial",
    current_branch_id: "br-fork1234567890",
    dimensions: {
      namespace: { applied: false, status: "partial", issues: [{ type: "missing_symbols", names: ["df", "model"] }] },
    },
  };
  const button = (label: string) =>
    Array.from(renderBranchPanel().querySelectorAll("button")).find((node) => node.textContent === label) ||
    null;

  let lasting: () => string = () => "";
  function onRootBranch(answer: boolean): { hints: Array<[string, unknown]>; asked: string[] } {
    mountDocument();
    stubFrames();
    S.currentId = "frame-b";
    S.branchState = sanitizeBranches(projection("frame-b"));
    const hints: Array<[string, unknown]> = [];
    const asked: string[] = [];
    vi.stubGlobal("hint", (message: string, error?: boolean) => hints.push([message, error]));
    // The two that the re-read after a switch leaves in place.
    vi.stubGlobal("hintThroughReread", (say: () => string) => {
      lasting = say;
      hints.push([say(), undefined]);
    });
    vi.stubGlobal("hintRefusal", (say: () => string) => {
      lasting = say;
      hints.push([say(), true]);
    });
    dialogMock.answer = (message: string) => {
      asked.push(message);
      return answer;
    };
    return { hints, asked };
  }

  // The answer of a switch outlives a test: one that lost nothing takes its place, or
  // the next test would begin with a repaint, when the list of files is emptied.
  afterEach(async () => {
    S.currentId = "frame-b";
    stubApi(() => ({ ok: true, status: "active" }));
    await activateSessionBranch("frame-b", { confirmed: true });
  });

  it("asks first, saying the kernel's variables will be lost", async () => {
    const { asked } = onRootBranch(false);
    const calls = stubApi();
    button(t("branch.activate"))!.click();
    await flush();
    expect(asked).toEqual([branchT("branch.activateConfirm", "Fit the Cox model")]);
    expect(calls.filter((call) => call.method === "POST")).toEqual([]);
  });

  it("says which variables did not come back, as news rather than an error, and offers to restore", async () => {
    const { hints } = onRootBranch(true);
    const calls = stubApi((path, method) => {
      if (method === "POST" && path.endsWith("/activate")) return partial;
      if (method === "POST" && path.endsWith("/recovery/actions/restore")) return { ok: true, status: "active", results: [] };
      return undefined;
    });
    button(t("branch.activate"))!.click();
    await flush();
    await flush();
    expect(hints.at(-1)).toEqual([branchT("branch.switchedGap", "Fit the Cox model", "df, model"), undefined]);

    // The conversation reload brings the new branch's projection.
    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    const notice = renderBranchPanel().querySelector(".branch-kernel-gap")!;
    expect(notice.textContent).toContain(branchT("branch.kernelGap", "df, model"));

    button(branchT("branch.restoreKernel"))!.click();
    await flush();
    await flush();
    expect(calls.find((call) => call.path.endsWith("/recovery/actions/restore"))?.body).toEqual({
      branch_id: "br-fork1234567890",
      confirm: false,
    });
    expect(renderBranchPanel().querySelector(".branch-kernel-gap")!.textContent).toBe(branchT("branch.restored"));
    expect(button(branchT("branch.restoreKernel"))).toBeNull();
  });

  it("says why the kernel was not restored in a line that the next read leaves in place", async () => {
    const { hints } = onRootBranch(true);
    stubApi((path, method) => (method === "POST" && path.endsWith("/activate") ? partial : undefined));
    button(t("branch.activate"))!.click();
    await flush();
    await flush();
    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    button(branchT("branch.restoreKernel"))!.click();
    await flush();
    await flush();
    expect(hints.at(-1)).toEqual([branchT("branch.restoreFailed", timelineT("actionError.not_found")), true]);
    expect(lasting()).toBe(hints.at(-1)![0]);

    // Not in a session that was opened while the panel was read again.
    hints.length = 0;
    stubApi((_path, method) => {
      if (method === "GET") S.currentId = "frame-x";
      return undefined;
    });
    button(branchT("branch.restoreKernel"))!.click();
    await flush();
    await flush();
    expect([S.currentId, hints]).toEqual(["frame-x", []]);
  });

  it("names a deleted file that the branch had, in the hint and beside the branch", async () => {
    const { hints } = onRootBranch(true);
    stubApi((path, method) =>
      method === "POST" && path.endsWith("/activate")
        ? {
            ok: true,
            status: "active",
            current_branch_id: "br-fork1234567890",
            dimensions: {
              artifacts: { applied: true, missing: ["mine.txt"], missing_count: 1 },
              namespace: { applied: true, status: "active", issues: [] },
            },
          }
        : undefined,
    );
    button(t("branch.activate"))!.click();
    await flush();
    await flush();
    const gone = branchT("branch.deletedFiles", "mine.txt");
    expect(hints.at(-1)).toEqual([branchT("branch.switched", "Fit the Cox model") + " " + gone, undefined]);

    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    const panel = renderBranchPanel();
    expect(panel.querySelector(".branch-files-gone")!.textContent).toBe(gone);
    // The kernel lost nothing, so there is nothing to restore.
    expect(panel.querySelector(".branch-kernel-gap")).toBeNull();

    // Another branch did not lose it.
    S.branchState = sanitizeBranches(projection("frame-b"));
    expect(renderBranchPanel().querySelector(".branch-files-gone")).toBeNull();
  });

  /** Switch to the other branch, whose artifacts `missing` were deleted meanwhile. */
  async function switchWithout(missing: string[]): Promise<{ hints: Array<[string, unknown]> }> {
    const { hints } = onRootBranch(true);
    stubApi((path, method) =>
      method === "POST" && path.endsWith("/activate")
        ? { ok: true, status: "active", dimensions: { artifacts: { applied: true, missing, missing_count: missing.length } } }
        : undefined,
    );
    button(t("branch.activate"))!.click();
    await flush();
    await flush();
    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    return { hints };
  }

  it("names three of thirty deleted files on the status line and eight beside the branch, and says that there are thirty", async () => {
    const files = Array.from({ length: 30 }, (_, index) => `f${index}.txt`);
    const { hints } = await switchWithout(files);
    expect(hints.at(-1)![0]).toBe(
      branchT("branch.switched", "Fit the Cox model") + " " + branchT("branch.deletedFilesMore", 30, "f0.txt, f1.txt, f2.txt", 27),
    );
    expect(renderBranchPanel().querySelector(".branch-files-gone")!.textContent).toBe(
      branchT("branch.deletedFilesMore", 30, files.slice(0, 8).join(", "), 22),
    );
  });

  it("no longer calls a file deleted that was uploaded again, and redraws the panel when it is", async () => {
    await switchWithout(["again.csv", "gone.csv"]);
    const frames = stubbedFrames!;
    frames.run();
    const gone = () => mountedDocument!.querySelector("#dock-timeline .branch-files-gone")?.textContent ?? null;
    showTimeline("frame-b", [group("g-1", 1)]);
    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    renderActionTimeline();
    expect(gone()).toBe(branchT("branch.deletedFiles", "again.csv, gone.csv"));

    // The list that was read before the switch, and one of another session.
    artifactsFrameId.value = "frame-b";
    artifacts.value = [{ filename: "again.csv" }];
    frames.run();
    expect(gone()).toBe(branchT("branch.deletedFiles", "again.csv, gone.csv"));
    artifactsFrameGeneration.value = _openGen.value + 1;
    artifactsFrameId.value = "frame-x";
    artifacts.value = [{ filename: "again.csv" }];
    frames.run();
    expect(gone()).toBe(branchT("branch.deletedFiles", "again.csv, gone.csv"));

    artifactsFrameId.value = "frame-b";
    artifacts.value = [{ filename: "again.csv" }];
    frames.run();
    expect(gone()).toBe(branchT("branch.deletedFiles", "gone.csv"));
    artifacts.value = [{ filename: "again.csv" }, { filename: "gone.csv" }];
    frames.run();
    expect(gone()).toBeNull();
    // Deleted once more: true again.
    artifacts.value = [{ filename: "gone.csv" }];
    frames.run();
    expect(gone()).toBe(branchT("branch.deletedFiles", "again.csv"));
  });

  it("says something of the branch only until the next switch, whoever makes it", async () => {
    installTimeline({});
    vi.stubGlobal("openConversation", vi.fn(async () => undefined));
    await switchWithout(["gone.csv"]);
    const line = branchT("branch.switched", "Fit the Cox model") + " " + branchT("branch.deletedFiles", "gone.csv");
    expect(lasting()).toBe(line);
    // The event of this very switch, which every window gets.
    onEvent({ type: "branch_activation_state", frame_id: "frame-b", branch_id: "br-fork1234567890" });
    expect(lasting()).toBe(line);
    onEvent({ type: "branch_activation_state", frame_id: "another", branch_id: "br-other" });
    expect(lasting()).toBe(line);
    onEvent({ type: "branch_activation_state", frame_id: "frame-b", branch_id: "frame-b" });
    expect(lasting()).toBe("");
  });

  it("says on the status line as well why a switch was refused, for it may come from the sidebar", async () => {
    const { hints } = onRootBranch(true);
    const refused = { error: "the server's sentence", code: "execution_cancelled", status: 409, request_id: "r1" };
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify(refused), { status: 409 }));
    expect(await activateSessionBranch("br-fork1234567890")).toBe(false);
    const why = actionErrorText(refused);
    expect(why).toBe(queueRefusalText(refused));
    expect(S.workbenchErrors.branchAction()).toBe(why);
    expect(hints).toEqual([[t("branch.actionFailed", why), true]]);

    // Not in a session that was opened meanwhile.
    hints.length = 0;
    vi.stubGlobal("fetch", async () => {
      S.currentId = "frame-x";
      return new Response(JSON.stringify(refused), { status: 409 });
    });
    S.currentId = "frame-b";
    expect(await activateSessionBranch("br-fork1234567890")).toBe(false);
    expect(hints).toEqual([]);
  });

  it.each(["checkpoint", "fork", "preview", "revert", "undo"])("says there too why the panel's own action was refused, for the switch that refused it empties the panel: %s", async (action) => {
    const { hints } = onRootBranch(true);
    const enabled = { enabled: true };
    const { branches, ...rest } = projection("frame-b");
    S.branchState = {
      ...sanitizeBranches({
        ...rest,
        capabilities: { checkpoint: enabled, fork: enabled, revert: enabled, revert_preview: enabled },
        branches: [{ ...branches[0], checkpoints: [{ checkpoint_id: "cp-root", reason: "manual" }] }],
      }),
      revert_preview: sanitizeRevertPreview({ branch_id: "frame-b", target_checkpoint_id: "cp-old", can_apply: true }),
    };
    S.branchUndo = { branch_id: "frame-b", revert_checkpoint_id: "cp-reverted" };
    dialogMock.text = "Second";
    const refused = { error: "the server's sentence", code: "branch_changed", status: 409 };
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify(refused), { status: 409 }));
    button(t("branch." + action))!.click();
    await flush();
    await flush();
    expect(hints).toEqual([[t("branch.actionFailed", queueRefusalText(refused)), true]]);
    expect(S.workbenchErrors.branchAction()).toBe(queueRefusalText(refused));
    S.branchUndo = null;
    dialogMock.text = null;
  });

  it("names a deleted file that a revert, or its undo, could not bring back", async () => {
    const { hints } = onRootBranch(true);
    S.branchState = {
      ...sanitizeBranches({ ...projection("frame-b"), capabilities: { revert: { enabled: true } } }),
      revert_preview: sanitizeRevertPreview({ branch_id: "frame-b", target_checkpoint_id: "cp-old", can_apply: true }),
    };
    stubApi((_path, method) =>
      method === "POST"
        ? {
            ok: true,
            checkpoint: { branch_id: "frame-b", checkpoint_id: "cp-reverted" },
            projection: { artifacts: { applied: true, missing: ["mine.txt"], missing_count: 1 } },
          }
        : undefined,
    );
    const gone = branchT("branch.deletedFiles", "mine.txt");
    button(t("branch.revert"))!.click();
    await flush();
    await flush();
    expect(hints.at(-1)).toEqual([gone, undefined]);
    expect(lasting()).toBe(gone);

    button(t("branch.undo"))!.click();
    await flush();
    await flush();
    expect(hints.at(-1)).toEqual([t("branch.undone") + ". " + gone, undefined]);
  });

  it("says that a cell was not replayed because a file it had read was changed", async () => {
    onRootBranch(true);
    const issues = [
      { type: "non_replayable", files: ["a.csv"] },
      { type: "missing_symbols", names: ["total"] },
    ];
    stubApi((path, method) =>
      method === "POST" && path.endsWith("/activate")
        ? { ...partial, dimensions: { namespace: { applied: false, status: "partial", issues } } }
        : undefined,
    );
    button(t("branch.activate"))!.click();
    await flush();
    await flush();
    S.branchState = sanitizeBranches(projection("br-fork1234567890"));
    const notice = renderBranchPanel().querySelector(".branch-kernel-gap")!;
    expect(notice.textContent).toContain(branchT("branch.kernelGap", "total"));
    expect(notice.textContent).toContain(branchT("branch.kernelGapChanged", "a.csv"));
  });

  it("does not ask twice for a branch its caller already confirmed, and says whether it switched (VIEW-2)", async () => {
    // A fork from a question asks before the branch exists, then switches
    // to a branch the list does not hold yet.
    const { hints, asked } = onRootBranch(false);
    const calls = stubApi((path, method) =>
      method === "POST" && path.endsWith("/activate") ? { ok: true, status: "active" } : undefined,
    );
    const switched = await activateSessionBranch("br-new", { confirmed: true, name: "RNA-seq 质控…" });
    expect(switched).toBe(true);
    expect(asked).toEqual([]);
    expect(calls.filter((call) => call.method === "POST").map((call) => call.path)).toEqual([
      "/frames/frame-b/branches/br-new/activate",
    ]);
    expect(hints.at(-1)).toEqual([branchT("branch.switched", "RNA-seq 质控…"), undefined]);
    // Without the caller's confirm it still asks, and a no switches nothing.
    expect(await activateSessionBranch("br-new")).toBe(false);
    expect(asked).toHaveLength(1);
  });
});

// M-64: the recovery card printed "checkpoint has an invalid python bootstrap
// manifest" beside "Restore", and "Ready" beside the one that could run.
describe("kernel recovery card words", () => {
  it("says why an action cannot run, and what an available one does, never the server's words", () => {
    const doc = mountDocument();
    stubFrames();
    stubResizeObserver();
    showTimeline("frame-k", [group("g-1", 1)], "frame-k");
    S.branchState = sanitizeBranches({ root_frame_id: "frame-k", branch_id: "frame-k", branches: [] });
    S.recoveryState = { status: "failed", log: [] };
    S.recoveryActions = sanitizeRecoveryActions({
      root_frame_id: "frame-k",
      branch_id: "frame-k",
      checkpoint_id: "cp-33f1aaaaaaaaaaaa",
      state: "failed",
      actions: [
        { id: "restore", enabled: false, reason: "checkpoint has an invalid python bootstrap manifest" },
        { id: "retry", enabled: false, reason: "checkpoint has an invalid python bootstrap manifest" },
        { id: "restart_fresh", enabled: true, reason: null, requires_confirmation: true },
      ],
    });
    renderActionTimeline();
    const card = doc.querySelector(".kind-recovery")!;
    const reasons = card.querySelectorAll(".recovery-action-reason").map((node) => node.textContent);
    expect(reasons).toEqual([
      branchT("recovery.why.checkpoint"),
      branchT("recovery.why.checkpoint"),
      branchT("recovery.what.restart_fresh"),
    ]);
    expect(card.textContent).not.toContain("bootstrap manifest");
    expect(card.textContent).not.toContain("cp-33f1");
  });
});

// R1-UIA-12: a fork the daemon refuses for want of a cursor checkpoint (409 by
// design) read "Branch action failed: historical source has no exact cursor
// checkpoint" in the branch panel.
describe("the branch panel says why a fork was refused (R1-UIA-12)", () => {
  afterEach(async () => {
    delete S.workbenchErrors.branchAction;
    await setLang("en");
  });
  function banner(stored: string): string {
    mountDocument();
    S.currentId = "frame-f";
    S.branchState = sanitizeBranches({ root_frame_id: "frame-f", branch_id: "frame-f", branches: [] });
    S.workbenchErrors.branchAction = () => stored;
    return renderBranchPanel().querySelector(".timeline-error")!.textContent || "";
  }
  it("the 409's reason, in the UI language and without 'failed'", async () => {
    await setLang("zh");
    const zh = banner("historical source has no exact cursor checkpoint");
    expect(zh).toBe(branchT("branch.noCheckpoint"));
    expect(zh).not.toMatch(/失败|cursor/);
    await setLang("en");
    expect(banner("historical source has no exact cursor checkpoint")).toBe(branchT("branch.noCheckpoint"));
  });
  it("another refusal (a 404, a 500) still reads as a failed action", () => {
    expect(banner("checkpoint not found")).toBe(t("branch.actionFailed", "checkpoint not found"));
  });
});

// R1-UIA-16: a branch action the daemon refused put the route's English
// ("branch not found", "internal server error") after the zh lead-in
// "分支操作失败：", and so did the recovery card.
describe("a branch or recovery action's failure is said by its code (R1-UIA-16)", () => {
  afterEach(async () => {
    delete S.workbenchErrors.branchAction;
    await setLang("en");
  });
  /** The activate POST answers `status` + `body`; every other call is a 404. */
  function refuse(status: number, body: Record<string, unknown>): void {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: { method?: string }) => {
        const post = (init?.method || "GET") === "POST";
        return {
          ok: false,
          status: post ? status : 404,
          text: async () => JSON.stringify(post ? body : { error: "missing" }),
        };
      }),
    );
  }
  async function activateRefused(status: number, body: Record<string, unknown>): Promise<string> {
    mountDocument();
    S.currentId = "frame-b";
    S.branchState = sanitizeBranches({
      root_frame_id: "frame-b",
      branch_id: "frame-b",
      current_branch_id: "frame-b",
      capabilities: { activate: { enabled: true } },
      branches: [{ branch_id: "frame-b", activatable: true, checkpoints: [] }],
    });
    vi.stubGlobal("hint", () => undefined);
    refuse(status, body);
    expect(await activateSessionBranch("br-gone", { confirmed: true, name: "QC" })).toBe(false);
    return String(S.workbenchErrors.branchAction());
  }

  it("a branch that is gone reads in the page's language, without the route's English", async () => {
    await setLang("zh");
    const stored = await activateRefused(404, { error: "branch not found", code: "branch_not_found" });
    expect(stored).toBe(timelineT("actionError.branch_not_found"));
    const banner = renderBranchPanel().querySelector(".timeline-error")!.textContent;
    expect(banner).toBe(timelineT("branch.actionFailed", timelineT("actionError.branch_not_found")));
    expect(banner).not.toMatch(/[a-z]{3}/);
  });

  it("a busy session, a sub-agent frame, a 404 and a 500 each have their own words", async () => {
    await setLang("zh");
    const cases: Array<[number, Record<string, unknown>, string]> = [
      [409, { error: "session has an active turn", code: "session_busy" }, "session_busy"],
      [404, { error: "not a session root", code: "not_a_session_root" }, "not_a_session_root"],
      [404, { error: "checkpoint not found", code: "not_found" }, "not_found"],
      [500, { error: "internal server error", code: "internal_error" }, "internal"],
    ];
    for (const [status, body, key] of cases) {
      expect(await activateRefused(status, body)).toBe(timelineT("actionError." + key));
      delete S.workbenchErrors.branchAction;
    }
  });

  it("a code the UI does not word keeps the server's sentence after the lead-in", async () => {
    await setLang("zh");
    expect(await activateRefused(409, { error: "branch is not ready", code: "conflict" })).toBe("branch is not ready");
    // The no-checkpoint 409 still reaches R1-UIA-12's own wording.
    delete S.workbenchErrors.branchAction;
    const stored = await activateRefused(409, {
      error: "historical source has no exact cursor checkpoint",
      code: "conflict",
    });
    expect(renderBranchPanel().querySelector(".timeline-error")!.textContent).toBe(branchT("branch.noCheckpoint"));
    expect(stored).toContain("cursor");
  });

  it("a recovery action that never got its turn says so on the status line too, for the switch redraws the card", async () => {
    const doc = mountDocument();
    stubFrames();
    stubResizeObserver();
    showTimeline("frame-k", [group("g-1", 1)], "frame-k");
    S.branchState = sanitizeBranches({ root_frame_id: "frame-k", branch_id: "frame-k", branches: [] });
    S.recoveryState = { status: "failed", log: [] };
    S.recoveryActions = sanitizeRecoveryActions({
      root_frame_id: "frame-k",
      branch_id: "frame-k",
      state: "failed",
      actions: [{ id: "retry", enabled: true, reason: null }],
    });
    renderActionTimeline();
    const said: string[] = [];
    vi.stubGlobal("hintRefusal", (say: () => string) => said.push(say()));
    refuse(409, { error: "the server's sentence", code: "branch_changed" });
    const retry = doc.querySelector(".kind-recovery")!.querySelectorAll("button").find((node) => node.textContent === t("recovery.action.retry"))!;
    retry.click();
    await flush();
    await flush();
    const why = queueRefusalText({ code: "branch_changed" });
    expect(said).toEqual([t("recovery.action.failed", why)]);
    expect(S.workbenchErrors.recoveryAction()).toBe(why);
    delete S.workbenchErrors.recoveryAction;
  });

  it("the recovery card's errors go through the same reader", () => {
    expect(actionErrorText({ code: "", status: 503, message: "kernel unavailable" })).toBe(
      timelineT("actionError.internal"),
    );
    expect(actionErrorText({ code: "conflict", status: 409, message: "checkpoint is stale" })).toBe(
      "checkpoint is stale",
    );
    // A turn, a Cell, a background job or another change holds the session's files.
    expect(actionErrorText({
      code: "trusted_capture_busy", status: 409, message: "session workspace is busy with another execution",
    })).toMatch(/^(The session is busy; try again when|会话正忙；请等)/);
    expect(actionErrorText(new Error("offline"))).toBe("offline");
  });

  it("a kernel restore after a switch that the daemon could not run is worded too", async () => {
    await setLang("zh");
    refuse(500, { error: "internal server error", code: "internal_error" });
    const outcome = await restoreBranchKernel("frame-b", "br-x");
    expect(outcome.status).toBe("failed");
    expect(outcome.message).toBe(timelineT("actionError.internal"));
  });
});

// G-76: a kernel whose Cells reach allowlisted hosts through the egress proxy
// must not read "Blocked: cannot go online"; one without it still does.
describe("kernel networking through the egress proxy", () => {
  function networkRow(egressProxy: string | undefined): string {
    mountDocument();
    S.securityState = sanitizeSecurity({
      sandbox: {
        state: "enabled",
        backend: "seatbelt",
        enforced: true,
        self_test_passed: true,
        network_policy: "blocked",
        ...(egressProxy === undefined ? {} : { egress_proxy: egressProxy }),
      },
      permission: { mode: "durable-policy", pending_count: 0 },
    });
    const panel = renderSecurityPanel() as unknown as FakeElement;
    return panel.textContent;
  }

  it("says allowlisted hosts only when the proxy is on", () => {
    const text = networkRow("on");
    expect(text).toContain(workbenchT("wb.security.net.proxy"));
    expect(text).not.toContain(workbenchT("wb.security.net.blocked"));
    expect(text).toContain("egress_proxy=on");
  });

  it("keeps saying blocked when the proxy is unsupported, off or unknown", () => {
    for (const value of ["unsupported", "off", "unavailable", undefined]) {
      const text = networkRow(value);
      expect(text).toContain(workbenchT("wb.security.net.blocked"));
      expect(text).not.toContain(workbenchT("wb.security.net.proxy"));
    }
  });
});

// G-48: a queued message can join the running turn at its next step.
describe("Insert at next step (G-48)", () => {
  it("offers the action only beside a running agent turn, and posts the exact execution", async () => {
    const doc = mountDocument();
    const calls = stubApi(() => ({ ok: true, steer: true }));
    vi.stubGlobal("hint", vi.fn());
    const running = { ...queued("exec-run"), status: "running" };
    S.currentId = "frame-a";
    S.executionQueue = {
      owner: running,
      queue: [
        queued("exec-a", "add error bars"),
        { ...queued("exec-b", "with a file"), metadata: { preview: "with a file", steerable: false } },
        { ...queued("exec-c", "log scale"), metadata: { preview: "log scale", steer: true } },
      ],
    };
    renderQueueStrip();
    const rows = doc.querySelectorAll("#queue-strip .queue-row");
    const steer = rows[0]!.querySelector(".queue-steer") as unknown as HTMLButtonElement;
    expect(steer.textContent).toBe(queueT("queueRow.steer"));
    expect(steer.disabled).toBe(false);
    // Files or pins: still shown, disabled, and the title says why.
    const unsupported = rows[1]!.querySelector(".queue-steer") as unknown as HTMLButtonElement;
    expect(unsupported.disabled).toBe(true);
    expect(unsupported.title).toBe(queueT("queueRow.steerUnsupported"));
    // Already marked: a badge, not a second request.
    expect(rows[2]!.querySelector(".queue-steer")).toBeNull();
    expect(rows[2]!.querySelector(".queue-steer-badge")!.textContent).toBe(queueT("queueRow.steerBadge"));
    // "Stop and send now" stays, beside it.
    expect(doc.querySelector("#queue-strip .queue-send-now")).not.toBeNull();

    steer.click();
    await flush();
    expect(calls.map((call) => [call.method, call.path])).toEqual([
      ["POST", "/frames/frame-a/execution-queue/exec-a/steer"],
    ]);

    // Nothing running: nothing to join, so no action.
    S.executionQueue = { owner: null, queue: [queued("exec-a")] };
    renderQueueStrip();
    expect(doc.querySelector("#queue-strip .queue-steer")).toBeNull();
  });

  it("a delivered message stops being queued, moves to where the turn took it, and is not a drop", () => {
    const doc = mountDocument();
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
    vi.stubGlobal("hint", vi.fn());
    const bubble = doc.createElement("div");
    bubble.className = "msg user queued";
    bubble.dataset.executionId = "exec-a";
    const badge = doc.createElement("span");
    badge.className = "msg-queued";
    bubble.appendChild(badge);
    host.appendChild(bubble);
    const later = doc.createElement("div");
    later.className = "msg assistant";
    host.appendChild(later);
    const running = { ...queued("exec-run"), status: "running" };
    S.currentId = "frame-a";
    S.executionQueue = { owner: running, queue: [queued("exec-a")] };
    renderQueueStrip();

    noteSteeringDelivered("exec-a");
    expect(host.lastElementChild).toBe(bubble);
    expect(bubble.classList.contains("queued")).toBe(false);
    expect(bubble.classList.contains("steered")).toBe(true);
    expect(bubble.querySelector(".msg-steered")!.textContent).toBe(queueT("queueRow.steeredBadge"));
    // The queue then drops it (its ticket was the claim): not a dropped message.
    S.executionQueue = { owner: running, queue: [] };
    renderQueueStrip();
    expect(bubble.classList.contains("cancelled")).toBe(false);
  });
});

// R1-UIA-22: a sub-agent's page offered create checkpoint and the recovery
// actions (a fresh restart enabled), each of which the daemon could only
// refuse, and its branch panel said "no branch or checkpoint information yet".
describe("a sub-agent's page offers none of the session's branch or recovery controls (R1-UIA-22)", () => {
  const KID = "f-r1uia22-kid";
  const ROOT = "f-r1uia22-root";
  const ROOT_ONLY = ["/branches", "/context", "/security", "/delegations"];

  afterEach(async () => {
    await setLang("en");
  });

  /** The daemon's answers: a child's root-only views are 404, its recovery offers a fresh restart. */
  function serve(): void {
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = String(url).replace(/^.*\/api\/v1/, "");
        const fid = path.split("/")[2] || "";
        const tail = path.slice(("/frames/" + fid).length);
        if (!tail) return json({ id: fid, parent_frame_id: fid === KID ? ROOT : null });
        if (fid === KID && ROOT_ONLY.includes(tail)) return json({ code: "not_a_session_root", status: 404 }, 404);
        if (tail.startsWith("/action-timeline")) return json({ root_frame_id: fid, branch_id: fid, groups: [group("g-1", 1)] });
        if (tail === "/branches")
          return json({
            root_frame_id: fid,
            branch_id: fid,
            capabilities: { checkpoint: true, fork: true, revert_preview: true },
            branches: [{ branch_id: fid, checkpoints: [{ checkpoint_id: "cp-1", reason: "cursor_cell" }] }],
          });
        if (tail === "/recovery") return json({ status: "ended" });
        if (tail === "/recovery/actions")
          return json({
            root_frame_id: fid,
            branch_id: fid,
            state: "ended",
            actions: [
              { id: "restore", enabled: false, reason: "no checkpoint exists" },
              { id: "retry", enabled: false, reason: "no checkpoint exists" },
              { id: "restart_fresh", enabled: true, reason: null, requires_confirmation: true },
            ],
          });
        return json({ error: "missing" }, 404);
      }),
    );
  }

  async function open(fid: string) {
    const doc = mountDocument();
    stubFrames();
    stubResizeObserver();
    showTimeline(fid, [group("g-1", 1)], fid);
    await loadWorkbenchState(fid, true);
    renderActionTimeline();
    return doc.getElementById("dock-timeline")!;
  }

  const labels = (dock: FakeElement) => dock.querySelectorAll(".timeline-technical button").map((b) => b.textContent);

  it("says once, in the page's language, that they belong to the parent session", async () => {
    await setLang("zh");
    serve();
    sessions.value = [{ id: ROOT, parent_frame_id: null }];
    expect(await isChildFrame(KID)).toBe(true);
    const dock = await open(KID);
    expect(dock.querySelectorAll(".timeline-child-note").map((n) => n.textContent)).toEqual([
      timelineT("timeline.childFrame"),
    ]);
    // The sub-agent page's own banner says 父会话 ("返回父会话").
    expect(timelineT("timeline.childFrame")).toMatch(/父会话/);
    expect(dock.querySelector(".kind-recovery")).toBeNull();
    expect(dock.querySelector(".branch-panel")!.querySelectorAll("button")).toHaveLength(0);
    for (const word of ["branch.checkpoint", "recovery.action.restore", "recovery.action.retry", "recovery.action.restart_fresh"])
      expect(labels(dock)).not.toContain(timelineT(word));
    // Not "no branch or checkpoint information yet", as though some might come.
    expect(dock.textContent).not.toContain(timelineT("timeline.noBranch"));
  });

  it("leaves a root session's Timeline as it was, also after a sub-agent's page", async () => {
    serve();
    sessions.value = [{ id: ROOT, parent_frame_id: null }];
    expect(await isChildFrame(KID)).toBe(true);
    await open(KID);
    const dock = await open(ROOT);
    expect(dock.querySelectorAll(".timeline-child-note")).toHaveLength(0);
    expect(dock.querySelector(".kind-recovery")).not.toBeNull();
    const shown = labels(dock);
    for (const word of ["branch.checkpoint", "branch.fork", "recovery.action.restart_fresh"]) expect(shown).toContain(timelineT(word));
  });
});
