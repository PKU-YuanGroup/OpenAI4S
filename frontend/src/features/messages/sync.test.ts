/**
 * One transcript across tabs, reloads and reconnects.
 *
 * A usability review held one session open in five tabs and ended a long turn
 * with five different transcripts: the question existed only in the tab that
 * sent it, approval decisions vanished on reload, a reconnect appended the
 * whole narration a second time, and reopening a running session regrouped it.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// The confirmation before a kernel stop is the workbench's own dialog.
vi.mock("../chrome/dialog", async (original) => ({
  ...(await original<typeof import("../chrome/dialog")>()),
  askConfirm: async () => true,
}));
import { setLang } from "../../i18n/runtime";
import { artifacts } from "../../stores/artifacts";
import { _openGen, currentId, historyLoad } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { _replayGap, _seqSeen, _streamEpoch, permCards, planPending, running, stream } from "../../stores/stream";
import { rememberStopLine, resetKernelMonitor } from "../compute/monitor";
import { registerNotebookHandlers } from "../notebook/install";
import { handleKernelStatus, kernelCtl } from "../notebook/kernel";
import { installSend } from "../send";
import { resetSendHandlers } from "../send/handlers";
import { newRequestId } from "../send/send";
import { renderStoredPermission } from "../send/permission";
import { renderStoredStep } from "../send/step";
import { hint } from "../sessions/chrome";
import { handleIncomingMessage } from "../ws/connect";
import { registerBuiltinHandlers } from "../ws/handlers";
import { onEvent, resetWsHandlers } from "../ws/registry";
import { registerMessageHandlers } from "./handlers";
import {
  interleaveHistory,
  lastStoredTurnKey,
  prependHistory,
  renderMissingSession,
  renderStored,
  scheduleFramedRender,
  type HistoryItem,
} from "./list";
import { keepStripsLast } from "./dom";
import { PROGRESS_COPY } from "./progress";
import { cancelFrame } from "./raf";
import { flushScrollNow, unbindMessageScroll, updateJumpPill } from "./scroll";
import type { LiveStream } from "./stream";
import { turnTextKey } from "./turnGroup";
import { bindTurnStatus, notePassingHint, noteResumingHint, resetTurnStatus } from "./turnStatus";
import { reconcileFinishedTurn, recoverConversation } from "./open";
import { settleLiveCellCard, showsLiveTail } from "./cardState";
import { renderStoredCell } from "./cellCard";
import { noteForStop, turnDone } from "../send/turn";
import { t } from "../../i18n/runtime";
import { _liveCell } from "../../stores/notebook";
import { executionQueue } from "../../stores/timeline";
import { _messagesFollow } from "../../stores/ui";

// --------------------------------------------------------------------------
// Just enough DOM for the transcript (Vitest runs in node, with no jsdom).
// --------------------------------------------------------------------------

type Compound = { tag: string; id: string; classes: string[] };
type Step = { combinator: " " | ">"; compound: Compound };

function parseCompound(text: string): Compound {
  const tag = (text.match(/^[a-zA-Z][\w-]*/) || [""])[0].toUpperCase();
  const id = (text.match(/#([\w-]+)/) || ["", ""])[1] || "";
  const classes = [...text.matchAll(/\.([\w-]+)/g)].map((m) => m[1] || "");
  return { tag, id, classes };
}

function parseSelector(selector: string): { scoped: boolean; steps: Step[] } {
  const tokens = selector.trim().replace(/>/g, " > ").split(/\s+/).filter(Boolean);
  let scoped = false;
  if (tokens[0] === ":scope") {
    scoped = true;
    tokens.shift();
  }
  const steps: Step[] = [];
  let combinator: " " | ">" = " ";
  for (const token of tokens) {
    if (token === ">") {
      combinator = ">";
      continue;
    }
    steps.push({ combinator, compound: parseCompound(token) });
    combinator = " ";
  }
  return { scoped, steps };
}

class FakeText {
  parentNode: FakeEl | null = null;
  constructor(public data: string) {}
  get textContent(): string {
    return this.data;
  }
  appendData(more: string): void {
    this.data += more;
  }
  remove(): void {
    this.parentNode?.removeChild(this);
  }
}

type FakeNode = FakeEl | FakeText;

class FakeEl {
  parentNode: FakeEl | null = null;
  childNodes: FakeNode[] = [];
  id = "";
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  title = "";
  type = "";
  value = "";
  placeholder = "";
  disabled = false;
  hidden = false;
  scrollTop = 0;
  scrollHeight = 0;
  clientHeight = 0;
  onclick: unknown = null;
  private tokens = new Set<string>();
  private text = "";
  private attrs = new Map<string, string>();
  readonly classList = {
    add: (...names: string[]) => names.forEach((name) => this.tokens.add(name)),
    remove: (...names: string[]) => names.forEach((name) => this.tokens.delete(name)),
    contains: (name: string) => this.tokens.has(name),
    toggle: (name: string, force?: boolean) => {
      const on = force === undefined ? !this.tokens.has(name) : force;
      if (on) this.tokens.add(name);
      else this.tokens.delete(name);
      return on;
    },
  };
  constructor(public tagName: string) {
    this.tagName = tagName.toUpperCase();
  }
  get className(): string {
    return [...this.tokens].join(" ");
  }
  set className(value: string) {
    this.tokens = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get children(): FakeEl[] {
    return this.childNodes.filter((node): node is FakeEl => node instanceof FakeEl);
  }
  get parentElement(): FakeEl | null {
    return this.parentNode;
  }
  get firstChild(): FakeNode | null {
    return this.childNodes[0] || null;
  }
  get lastElementChild(): FakeEl | null {
    const kids = this.children;
    return kids[kids.length - 1] || null;
  }
  get nextSibling(): FakeNode | null {
    const all = this.parentNode ? this.parentNode.childNodes : [];
    return all[all.indexOf(this) + 1] || null;
  }
  get textContent(): string {
    return this.childNodes.length ? this.childNodes.map((node) => node.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.childNodes.forEach((node) => (node.parentNode = null));
    this.childNodes = [];
    this.text = value == null ? "" : String(value);
  }
  get innerHTML(): string {
    return this.text;
  }
  set innerHTML(value: string) {
    // The fake's text view of rendered markup: the characters outside tags.
    // A scan, not a tag-stripping regex, which reads as an HTML sanitizer.
    let text = "";
    let inTag = false;
    for (const ch of String(value)) {
      if (ch === "<") inTag = true;
      else if (ch === ">" && inTag) inTag = false;
      else if (!inTag) text += ch;
    }
    this.textContent = text;
  }
  get isConnected(): boolean {
    let node: FakeEl | null = this;
    while (node.parentNode) node = node.parentNode;
    return node === activeDoc?.documentElement;
  }
  setAttribute(name: string, value: string): void {
    if (name === "class") this.className = value;
    else if (name === "id") this.id = value;
    else this.attrs.set(name, String(value));
  }
  getAttribute(name: string): string | null {
    if (name === "class") return this.className;
    if (name === "id") return this.id || null;
    return this.attrs.has(name) ? (this.attrs.get(name) as string) : null;
  }
  hasAttribute(name: string): boolean {
    return this.getAttribute(name) !== null;
  }
  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }
  private adopt(node: FakeNode): FakeNode[] {
    if (node instanceof FakeEl && node.tagName === "#FRAGMENT") {
      const moved = [...node.childNodes];
      node.childNodes = [];
      return moved;
    }
    node.parentNode?.removeChild(node);
    return [node];
  }
  appendChild<T extends FakeNode>(node: T): T {
    for (const child of this.adopt(node)) {
      child.parentNode = this;
      this.childNodes.push(child);
    }
    return node;
  }
  insertBefore<T extends FakeNode>(node: T, ref: FakeNode | null): T {
    if (!ref) return this.appendChild(node);
    const moved = this.adopt(node);
    const at = this.childNodes.indexOf(ref);
    moved.forEach((child) => (child.parentNode = this));
    this.childNodes.splice(at < 0 ? this.childNodes.length : at, 0, ...moved);
    return node;
  }
  removeChild<T extends FakeNode>(node: T): T {
    this.childNodes = this.childNodes.filter((child) => child !== node);
    node.parentNode = null;
    return node;
  }
  remove(): void {
    this.parentNode?.removeChild(this);
  }
  after(...nodes: FakeNode[]): void {
    const parent = this.parentNode;
    if (!parent) return;
    let ref: FakeNode | null = parent.childNodes[parent.childNodes.indexOf(this) + 1] || null;
    for (const node of nodes) {
      parent.insertBefore(node, ref);
      ref = parent.childNodes[parent.childNodes.indexOf(node) + 1] || null;
    }
  }
  replaceChildren(...nodes: FakeNode[]): void {
    this.textContent = "";
    nodes.forEach((node) => this.appendChild(node));
  }
  contains(node: FakeNode | null): boolean {
    let cur: FakeNode | FakeEl | null = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  focus(): void {}
  scrollIntoView(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
  getBoundingClientRect(): { top: number; bottom: number; left: number; right: number; height: number; width: number } {
    return { top: 0, bottom: 0, left: 0, right: 0, height: 0, width: 0 };
  }
  private matchesCompound(compound: Compound): boolean {
    if (compound.tag && compound.tag !== this.tagName) return false;
    if (compound.id && compound.id !== this.id) return false;
    return compound.classes.every((name) => this.tokens.has(name));
  }
  private matchesSteps(steps: Step[], scope: FakeEl | null): boolean {
    let index = steps.length - 1;
    const last = steps[index];
    if (!last || !this.matchesCompound(last.compound)) return false;
    let node: FakeEl | null = this;
    while (index > 0) {
      const combinator: " " | ">" = (steps[index] as Step).combinator;
      const want = (steps[index - 1] as Step).compound;
      if (combinator === ">") {
        node = node.parentNode;
        if (!node || node === scope || !node.matchesCompound(want)) return false;
      } else {
        node = node.parentNode;
        while (node && node !== scope && !node.matchesCompound(want)) node = node.parentNode;
        if (!node || node === scope) return false;
      }
      index -= 1;
    }
    if (scope) {
      const first = steps[0] as Step;
      return first.combinator === ">" ? node.parentNode === scope : scope.contains(node) && node !== scope;
    }
    return true;
  }
  matches(selector: string): boolean {
    return selector.split(",").some((part) => this.matchesSteps(parseSelector(part).steps, null));
  }
  closest(selector: string): FakeEl | null {
    let node: FakeEl | null = this;
    while (node && !node.matches(selector)) node = node.parentNode;
    return node;
  }
  querySelectorAll(selector: string): FakeEl[] {
    const parts = selector.split(",").map(parseSelector);
    const out: FakeEl[] = [];
    const walk = (node: FakeEl): void => {
      for (const child of node.children) {
        if (parts.some((part) => child.matchesSteps(part.steps, part.scoped ? this : null))) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector: string): FakeEl | null {
    return this.querySelectorAll(selector)[0] || null;
  }
}

class FakeDoc {
  documentElement = new FakeEl("html");
  body = new FakeEl("body");
  constructor() {
    this.documentElement.appendChild(this.body);
  }
  createElement(tag: string): FakeEl {
    return new FakeEl(tag);
  }
  createTextNode(data: string): FakeText {
    return new FakeText(data);
  }
  createDocumentFragment(): FakeEl {
    return new FakeEl("#fragment");
  }
  getElementById(id: string): FakeEl | null {
    return this.documentElement.querySelector("#" + id);
  }
  querySelector(selector: string): FakeEl | null {
    return this.documentElement.querySelector(selector);
  }
  querySelectorAll(selector: string): FakeEl[] {
    return this.documentElement.querySelectorAll(selector);
  }
  addEventListener(): void {}
  removeEventListener(): void {}
}

let activeDoc: FakeDoc | null = null;

function mount(id: string): FakeEl {
  const node = (activeDoc as FakeDoc).createElement("div");
  node.id = id;
  (activeDoc as FakeDoc).body.appendChild(node);
  return node;
}

function messages(): HTMLElement {
  return document.getElementById("messages") as HTMLElement;
}

function bubble(text: string, className = "msg user"): HTMLElement {
  const row = document.createElement("div");
  row.className = className;
  const inner = document.createElement("div");
  inner.className = "bubble";
  inner.textContent = text;
  row.appendChild(inner);
  return row;
}

function userBubbles(): string[] {
  return Array.from(messages().querySelectorAll(":scope > .msg.user .bubble")).map(
    (node) => node.textContent || "",
  );
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  resetWsHandlers();
  resetSendHandlers();
  registerBuiltinHandlers();
  registerMessageHandlers();
  installSend({});
  activeDoc = new FakeDoc();
  vi.stubGlobal("document", activeDoc);
  mount("messages");
  mount("composer-hint");
  currentId.value = "f-1";
});

afterEach(() => {
  // A streamed chunk schedules its markdown flush on a real 16 ms timer
  // (raf.ts falls back to setTimeout under node). Cancel it while the fake
  // document still exists: on a runner slow enough to reach it (CI, not a
  // laptop) it fired after the stub was gone, as "document is not defined".
  const live = stream.value as LiveStream | null;
  if (live && live._raf) {
    cancelFrame(live._raf);
    live._raf = null;
  }
  resetWsHandlers();
  vi.unstubAllGlobals();
  activeDoc = null;
});

describe("the user's message reaches every tab", () => {
  it("shows another tab's question where its turn starts", () => {
    const welcome = document.createElement("div");
    welcome.className = "empty-session";
    messages().appendChild(welcome);
    onEvent({
      type: "user_message",
      root_frame_id: "f-1",
      frame_id: "f-1",
      message_id: "m-1",
      content: "Compute the fold change",
      created_at: "2026-11-18T04:06:00.000Z",
      request_id: "web-other-tab",
      seq: 2,
    });
    expect(userBubbles()).toEqual(["Compute the fold change"]);
    const row = messages().querySelector(".msg.user") as HTMLElement;
    expect(row.dataset.messageId).toBe("m-1");
    // A session that now has a question is no longer the empty welcome.
    expect(messages().querySelector(".empty-session")).toBeNull();
  });

  it("adopts the sending tab's own bubble instead of adding a second one", () => {
    const requestId = newRequestId();
    expect(requestId).toMatch(/^web-[0-9a-f]{24}$/);
    const own = bubble("Queued follow-up", "msg user queued");
    own.dataset.requestId = requestId;
    messages().appendChild(own);
    onEvent({
      type: "user_message",
      root_frame_id: "f-1",
      message_id: "m-2",
      content: "Queued follow-up",
      request_id: requestId,
      seq: 7,
    });
    expect(userBubbles()).toEqual(["Queued follow-up"]);
    expect(own.dataset.messageId).toBe("m-2");
    // Its turn runs now: no longer drawn as waiting in the queue.
    expect(own.classList.contains("queued")).toBe(false);
  });

  it("offers the branch point on the live bubble, as a reload does (SYNC-5)", () => {
    const requestId = newRequestId();
    const own = bubble("Fit it");
    own.dataset.requestId = requestId;
    messages().appendChild(own);
    const event = { type: "user_message", root_frame_id: "f-1", content: "Fit it", fork_checkpoint_id: "cp-1" };
    onEvent({ ...event, message_id: "m-5", request_id: requestId, seq: 3 });
    // Another tab draws the question with it as well.
    onEvent({ ...event, message_id: "m-6", request_id: "web-other", fork_checkpoint_id: "cp-2", seq: 4 });
    const forks = Array.from(messages().querySelectorAll(".msg.user .msg-fork-btn")) as HTMLElement[];
    expect(forks.map((button) => button.dataset.forkMessageId)).toEqual(["m-5", "m-6"]);
    // The same bubble, as a reload renders it.
    const stored = renderStored({ role: "user", content: "Fit it", message_id: "m-5", fork_checkpoint_id: "cp-1" }) as HTMLElement;
    expect(Array.from(own.children).map((node) => (node as HTMLElement).className)).toEqual(
      Array.from(stored.children).map((node) => (node as HTMLElement).className),
    );
  });

  it("shows the files a question was sent with, in another tab and after a reload (M-10)", () => {
    const files = [{ artifact_id: "a-1", name: "cohort.csv" }];
    onEvent({
      type: "user_message",
      root_frame_id: "f-1",
      message_id: "m-7",
      content: "Summarise it",
      request_id: "web-other-tab",
      seq: 2,
      attachments: files,
    });
    const chips = (row: HTMLElement) =>
      (Array.from(row.querySelectorAll(".msg-refs .msg-ref-chip.sent")) as HTMLElement[]).map((chip) => [
        chip.dataset.artifactId,
        chip.textContent,
      ]);
    const live = messages().querySelector(".msg.user") as HTMLElement;
    expect(chips(live)).toEqual([["a-1", "cohort.csv"]]);
    const stored = renderStored({ role: "user", content: "Summarise it", message_id: "m-8", attachments: files }) as HTMLElement;
    expect(chips(stored)).toEqual(chips(live));
    // Drawn before the file list loads, a chip still opens the file it names.
    const openViewer = vi.fn();
    vi.stubGlobal("openViewer", openViewer);
    const cohort = { artifact_id: "a-1", filename: "cohort.csv" };
    artifacts.value = [cohort];
    (stored.querySelector(".msg-ref-chip.sent") as HTMLElement).onclick!(new Event("click") as PointerEvent);
    expect(openViewer).toHaveBeenCalledWith(cohort);
    // A question sent without files has none.
    const plain = renderStored({ role: "user", content: "no files", message_id: "m-9" }) as HTMLElement;
    expect(plain.querySelector(".msg-ref-chip.sent")).toBeNull();
  });

  it("says which saved memories a turn was given, live and after a reload (M-81)", () => {
    const memories = [
      { memory_id: "mem-1", block: "preference", preview: "Label figures in English." },
      { memory_id: "mem-2", block: "fact", preview: "Plates are in data/plates." },
    ];
    const requestId = newRequestId();
    const own = bubble("Plot it");
    own.dataset.requestId = requestId;
    messages().appendChild(own);
    const event = { type: "user_message", root_frame_id: "f-1", content: "Plot it", fork_checkpoint_id: "cp-1", memories };
    onEvent({ ...event, message_id: "m-10", request_id: requestId, seq: 3 });
    onEvent({ ...event, message_id: "m-11", request_id: "web-other-tab", seq: 4 });
    const marks = Array.from(messages().querySelectorAll(".msg.user .msg-memories")) as HTMLElement[];
    expect(marks.map((mark) => mark.querySelector(".msg-memories-toggle")?.textContent)).toEqual([
      "2 saved memories applied",
      "2 saved memories applied",
    ]);
    // The list opens on click and names each memory's type.
    const toggle = marks[0]!.querySelector(".msg-memories-toggle") as HTMLButtonElement;
    const list = marks[0]!.querySelector(".msg-memories-list") as HTMLElement;
    expect(list.classList.contains("hidden")).toBe(true);
    toggle.onclick!(new Event("click") as PointerEvent);
    expect(list.classList.contains("hidden")).toBe(false);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(Array.from(list.querySelectorAll("li")).map((item) => item.textContent)).toEqual([
      "PreferenceLabel figures in English.",
      "FactPlates are in data/plates.",
    ]);
    // A reload draws the same row; a turn that carried none shows nothing.
    const stored = renderStored({ role: "user", content: "Plot it", message_id: "m-10", fork_checkpoint_id: "cp-1", memories }) as HTMLElement;
    expect(Array.from(own.children).map((node) => (node as HTMLElement).className)).toEqual(
      Array.from(stored.children).map((node) => (node as HTMLElement).className),
    );
    const plain = renderStored({ role: "user", content: "no memory", message_id: "m-12" }) as HTMLElement;
    expect(plain.querySelector(".msg-memories")).toBeNull();
  });

  it("keeps the row a reload already rendered from REST", () => {
    renderStored({ role: "user", content: "Stored question", message_id: "m-3" });
    onEvent({
      type: "user_message",
      root_frame_id: "f-1",
      message_id: "m-3",
      content: "Stored question",
      request_id: "web-x",
      seq: 2,
    });
    expect(userBubbles()).toEqual(["Stored question"]);
  });

  it("ignores another session's question", () => {
    onEvent({ type: "user_message", root_frame_id: "f-2", message_id: "m-9", content: "x", seq: 1 });
    expect(userBubbles()).toEqual([]);
  });

  it("puts the whole message in place of a bubble drawn from the queue's preview (M-21)", () => {
    renderStored({ role: "user", content: "First question", message_id: "m-1" });
    const preview = bubble("Plot the survival curve by EGFR gro…", "msg user queued");
    preview.dataset.executionId = "exec-q";
    preview.dataset.queuePreview = "1";
    messages().appendChild(preview);
    const strip = document.createElement("div");
    strip.className = "generated";
    messages().appendChild(strip);
    onEvent({
      type: "user_message",
      root_frame_id: "f-1",
      message_id: "m-2",
      content: "Plot the survival curve by EGFR group, split at the median",
      request_id: "web-other-tab",
      execution_id: "exec-q",
      seq: 4,
    });
    expect(userBubbles()).toEqual([
      "First question",
      "Plot the survival curve by EGFR group, split at the median",
    ]);
    // Where the preview was, not after the file strip; still that execution's bubble.
    const rows = Array.from(messages().children) as HTMLElement[];
    expect(rows[1]?.dataset.messageId).toBe("m-2");
    expect(rows[1]?.dataset.executionId).toBe("exec-q");
    expect(rows[1]?.classList.contains("queued")).toBe(false);
    expect(rows[2]).toBe(strip);
  });
});

describe("approval decisions are history", () => {
  it("interleaves stored approvals with messages and steps by time", () => {
    const items = interleaveHistory(
      [
        { role: "user", content: "q", created_at: "2026-11-18T00:00:00.000Z" },
        { role: "assistant", content: "a", created_at: "2026-11-18T00:00:03.000Z" },
      ],
      [{ step_id: "s-1", created_at: Date.parse("2026-11-18T00:00:01.000Z"), seq: 1 }],
      [{ decision_id: "perm-1", created_at: "2026-11-18T00:00:01.000Z" }],
    );
    expect(items.map((item) => item.kind)).toEqual(["msg", "step", "perm", "msg"]);
  });

  it("renders a stored denial with its reason, and keeps a pending one answerable", () => {
    permCards.value = Object.create(null);
    renderStoredPermission({
      decision_id: "perm-denied",
      frame_id: "f-1",
      tool: "bash",
      title: "Run command",
      input: { command: "rm -rf scratch" },
      state: "denied",
      scope: "once",
      message: "not on the shared drive",
      created_at: "2026-11-18T00:00:01.000Z",
    });
    renderStoredPermission({
      decision_id: "perm-late",
      frame_id: "f-1",
      tool: "bash",
      title: "Run command",
      state: "timed_out",
      created_at: "2026-11-18T00:00:02.000Z",
    });
    renderStoredPermission({
      decision_id: "perm-open",
      frame_id: "f-1",
      tool: "bash",
      title: "Run command",
      state: "pending",
      created_at: "2026-11-18T00:00:03.000Z",
    });
    const cards = Array.from(messages().querySelectorAll(".perm-card")) as HTMLElement[];
    expect(cards.map((card) => card.dataset.decisionId)).toEqual(["perm-denied", "perm-late", "perm-open"]);
    const [denied, late, open] = cards;
    expect(denied?.classList.contains("resolved")).toBe(true);
    expect(denied?.classList.contains("denied")).toBe(true);
    expect(denied?.querySelector(".perm-status")?.textContent).toBe("Denied");
    expect(denied?.querySelector(".perm-reason")?.textContent).toBe("Reason: not on the shared drive");
    expect(late?.querySelector(".perm-status")?.textContent).toBe("Timed out · not run");
    expect(open?.classList.contains("resolved")).toBe(false);
    expect((open?.querySelector(".perm-allow") as HTMLButtonElement).disabled).toBe(false);
    // The registry knows the history cards, so a later live event resolves one.
    onEvent({ type: "permission_resolved", root_frame_id: "f-1", decision_id: "perm-open", allow: true, scope: "once" });
    expect(open?.classList.contains("allowed")).toBe(true);
  });
});

// --------------------------------------------------------------------------
// SYNC-2: a reconnect resumes; it does not re-append
// --------------------------------------------------------------------------

function wire(event: Record<string, unknown>): void {
  handleIncomingMessage(JSON.stringify({ root_frame_id: "f-1", frame_id: "f-1", ...event }));
}

function narration(): string {
  return (stream.value as LiveStream | null)?.full || "";
}

function json(body: unknown, status = 200): Response {
  return { ok: status < 400, status, text: async () => JSON.stringify(body) } as Response;
}

describe("a reconnect after a gap", () => {
  it("keeps its cursor, so a replay of what is on screen is dropped", () => {
    _streamEpoch.value = "epoch-1";
    wire({ type: "text_reset", seq: 7 });
    wire({ type: "text_chunk", block_type: "text", chunk: "Reading the plate. ", seq: 8 });
    wire({ type: "text_chunk", block_type: "text", chunk: "Fitting. ", seq: 9 });
    expect(_seqSeen.value["f-1"]).toBe(9);

    // The first reconnect is declared a gap with nothing to replay: an
    // approval decided meanwhile (seq 10) was never buffered.
    wire({ type: "replay_begin", from_seq: 9, to_seq: 9, epoch: "epoch-1", gap: true });
    wire({ type: "replay_end", to_seq: 9 });
    expect(_replayGap.value).toBe("f-1");
    // Still the dedupe line: everything up to it is on screen.
    expect(_seqSeen.value["f-1"]).toBe(9);

    // A cursor reset to 0 made the next reconnect ask for the whole buffer,
    // and the server re-sent the turn from its text_reset. On screen once.
    wire({ type: "replay_begin", from_seq: 7, to_seq: 11, epoch: "epoch-1", gap: false });
    wire({ type: "text_reset", seq: 7 });
    wire({ type: "text_chunk", block_type: "text", chunk: "Reading the plate. ", seq: 8 });
    wire({ type: "text_chunk", block_type: "text", chunk: "Fitting. ", seq: 9 });
    wire({ type: "text_chunk", block_type: "text", chunk: "Plotting. ", seq: 11 });
    wire({ type: "replay_end", to_seq: 11 });
    expect(narration()).toBe("Reading the plate. Fitting. Plotting. ");
    expect(messages().querySelectorAll(":scope > .msg.assistant")).toHaveLength(1);
  });

  it("drops every cursor when the daemon restarted (a new epoch)", () => {
    _streamEpoch.value = "epoch-1";
    wire({ type: "text_chunk", block_type: "text", chunk: "old", seq: 40 });
    wire({ type: "replay_begin", from_seq: 40, to_seq: 40, epoch: "epoch-2", gap: true });
    wire({ type: "replay_end", to_seq: 40 });
    wire({ type: "text_chunk", block_type: "text", chunk: " new", seq: 1 });
    expect(narration()).toBe("old new");
  });

  it("settles an approval decided in another tab while this one was away", async () => {
    permCards.value = Object.create(null);
    renderStoredPermission({ decision_id: "perm-1", frame_id: "f-1", tool: "bash", title: "Run", state: "pending" });
    const fetcher = vi.fn(async (input: unknown) =>
      String(input).endsWith("/frames/f-1/approvals")
        ? json({ approvals: [{ decision_id: "perm-1", state: "allowed", scope: "once" }] })
        : json({}, 404),
    );
    vi.stubGlobal("fetch", fetcher);
    wire({ type: "replay_begin", from_seq: 0, to_seq: 0, epoch: "epoch-1", gap: false });
    wire({ type: "replay_end", to_seq: 0 });
    const card = messages().querySelector(".perm-card") as HTMLElement;
    await vi.waitFor(() => expect(card.classList.contains("allowed")).toBe(true));
    expect(card.querySelector(".perm-status")?.textContent).toBe("Allowed");
  });

  it("an Allow on a card decided elsewhere shows that decision instead of an error", async () => {
    permCards.value = Object.create(null);
    renderStoredPermission({ decision_id: "perm-2", frame_id: "f-1", tool: "bash", title: "Run", state: "pending" });
    const card = messages().querySelector(".perm-card") as HTMLElement;
    vi.stubGlobal("fetch", vi.fn(async (input: unknown) => {
      const path = String(input);
      if (path.endsWith("/decision")) {
        return json({ ok: false, error: "decision is already denied", code: "decision_already_resolved" }, 409);
      }
      return json({ approvals: [{ decision_id: "perm-2", state: "denied", scope: "once", message: "use the copy" }] });
    }));
    (card.querySelector(".perm-allow") as unknown as { onclick: () => void }).onclick();
    await vi.waitFor(() => expect(card.classList.contains("denied")).toBe(true));
    expect(card.querySelector(".perm-reason")?.textContent).toBe("Reason: use the copy");
    expect(document.getElementById("composer-hint")?.textContent).toContain("already decided elsewhere");
  });
});

// --------------------------------------------------------------------------
// SYNC-3: a reopened running session keeps the live order
// --------------------------------------------------------------------------

/** The live turn's children as kinds: prose segments, steps, approvals. */
/** G-54: a turn's process row by its state; a class list without the process's bookkeeping classes. */
function processRow(el: HTMLElement): string {
  return "process(" + (el.getAttribute("aria-expanded") === "true" ? "open" : "closed") + ")";
}

function bareClasses(el: HTMLElement): string[] {
  return el.className.split(/\s+/).filter((name) => name && !name.startsWith("tp-"));
}

function turnOutline(): string[] {
  const wrap = messages().querySelector(":scope > .msg.assistant") as HTMLElement | null;
  if (!wrap) return [];
  return Array.from(wrap.children).map((node) => {
    const el = node as HTMLElement;
    if (el.classList.contains("turn-process-head")) return processRow(el);
    if (el.classList.contains("md")) return "md:" + (el.textContent || "").trim();
    if (el.classList.contains("step")) return "step";
    if (el.classList.contains("perm-card")) return "perm:" + (el.dataset.decisionId || "");
    return el.className;
  });
}

function chunk(text: string): Record<string, unknown> {
  return { type: "text_chunk", root_frame_id: "f-1", block_type: "text", chunk: text };
}

describe("reopening a running session", () => {
  it("places the stored steps back between the prose they came between", () => {
    // What a reload's REST read renders: the question and the turn's steps
    // so far (its prose is stored only when the turn ends).
    renderStored({ role: "user", content: "Fold change?", message_id: "m-1" });
    renderStoredStep({ step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "done", created_at: 1 });
    renderStoredStep({ step_id: "s-2", kind: "write", title: "Writing fit.py", status: "running", created_at: 2 });
    // ...then the turn's replay, from its text_reset.
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Reading the plate first.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status: "done" });
    onEvent(chunk("Now the fit.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-2", kind: "write", title: "Writing fit.py", status: "running" });
    onEvent(chunk("Running it."));

    const top = Array.from(messages().children).map((node) => (node as HTMLElement).className);
    expect(top).toEqual(["msg user", "msg assistant"]);
    expect(turnOutline()).toEqual([
      "process(open)",
      "md:Reading the plate first.",
      "step",
      "md:Now the fit.",
      "step",
      "md:",
    ]);
    expect((stream.value as LiveStream).text).toBe("Running it.");
    expect(messages().querySelectorAll(".step")).toHaveLength(2);
  });

  it("splits the prose at a live approval the way a step does", () => {
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("I need to run a command.\n\n"));
    onEvent({ type: "await_permission", root_frame_id: "f-1", frame_id: "f-1", decision_id: "perm-a", tool: "bash", title: "Run" });
    onEvent(chunk("Approved, continuing."));
    expect(turnOutline()).toEqual(["md:I need to run a command.", "perm:perm-a", "md:"]);
    expect((stream.value as LiveStream).text).toBe("Approved, continuing.");
  });

  it("shows another tab's denial with the reason typed there", () => {
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "await_permission", root_frame_id: "f-1", frame_id: "f-1", decision_id: "perm-c", tool: "bash", title: "Run" });
    onEvent({
      type: "permission_resolved",
      root_frame_id: "f-1",
      decision_id: "perm-c",
      allow: false,
      scope: "once",
      state: "denied",
      message: "use the scratch copy",
    });
    const card = messages().querySelector(".perm-card") as HTMLElement;
    expect(card.classList.contains("denied")).toBe(true);
    expect(card.querySelector(".perm-reason")?.textContent).toBe("Reason: use the scratch copy");
  });

  it("moves a stored approval into the turn when its event replays", () => {
    permCards.value = Object.create(null);
    renderStored({ role: "user", content: "Go", message_id: "m-1" });
    renderStoredPermission({ decision_id: "perm-b", frame_id: "f-1", tool: "bash", title: "Run", state: "allowed", scope: "once" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Asking first.\n\n"));
    onEvent({ type: "await_permission", root_frame_id: "f-1", frame_id: "f-1", decision_id: "perm-b", tool: "bash", title: "Run", seq: 3 });
    expect(turnOutline()).toEqual(["md:Asking first.", "perm:perm-b", "md:"]);
    // Still one card, still showing its stored decision.
    const cards = messages().querySelectorAll(".perm-card");
    expect(cards).toHaveLength(1);
    expect((cards[0] as HTMLElement).classList.contains("allowed")).toBe(true);
  });
});

// --------------------------------------------------------------------------
// CHAT-2: one turn is one container, live and reopened
// --------------------------------------------------------------------------

/** Every top-level transcript node: a user row, or a turn with its children's kinds. */
function transcriptShape(): string[] {
  return Array.from(messages().children).map((node) => {
    const row = node as HTMLElement;
    if (!row.classList.contains("assistant")) return row.className;
    const kinds = Array.from(row.children).map((kid) => {
      const el = kid as HTMLElement;
      if (el.classList.contains("turn-process-head")) return processRow(el);
      for (const [name, kind] of [["md", "md"], ["step", "step"], ["perm-card", "perm"], ["msg-actions", "actions"], ["msg-stopped", "stopped"]] as const) {
        if (el.classList.contains(name)) return kind;
      }
      return bareClasses(el).join(" ");
    });
    return "turn:" + kinds.join(",");
  });
}

function turnTexts(): string[] {
  return (Array.from(messages().querySelectorAll(":scope > .msg.assistant")) as Array<HTMLElement & { _messageText?: string }>)
    .map((wrap) => turnTextKey(wrap._messageText || ""));
}

function at(seconds: number): string {
  return new Date(Date.UTC(2026, 10, 18, 0, 0, seconds)).toISOString();
}

function paintHistory(items: HistoryItem[], openTail = false): Promise<void> {
  return new Promise((resolve) => scheduleFramedRender(items, { host: messages(), openTail, onDone: resolve }));
}

describe("a turn is one container, live and reopened", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  it("gives the same structure and the same copied text for the same turn", async () => {
    // Live: narration, a step, two narration rows in a row, an approval, a
    // second step, the answer.
    renderStored({ role: "user", content: "Fold change?", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Reading the plate first.\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status: "done" });
    onEvent(chunk("Now the fit.\n"));
    onEvent(chunk("It needs a package.\n"));
    onEvent({ type: "await_permission", root_frame_id: "f-1", frame_id: "f-1", decision_id: "perm-a", tool: "env_setup", title: "Install" });
    onEvent({ type: "permission_resolved", root_frame_id: "f-1", decision_id: "perm-a", allow: true, scope: "once" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-2", kind: "code", title: "Fitting", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-2", status: "done" });
    onEvent(chunk("The slope is 2.1.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = transcriptShape();
    const liveText = turnTexts();
    expect(live).toEqual(["msg user", "turn:process(closed),md,step,md,perm,step,md,actions"]);
    expect(liveText).toEqual(["Reading the plate first. Now the fit. It needs a package. The slope is 2.1."]);

    // Reopened: the rows that turn stored, through the history paint.
    messages().replaceChildren();
    permCards.value = Object.create(null);
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Fold change?", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "Reading the plate first.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: "Now the fit.", message_id: "m-3", created_at: at(3) },
        { role: "assistant", content: "It needs a package.", message_id: "m-4", created_at: at(4) },
        { role: "assistant", content: "The slope is 2.1.", message_id: "m-5", created_at: at(8) },
      ],
      [
        { step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "done", created_at: Date.parse(at(2)), seq: 1 },
        { step_id: "s-2", kind: "code", title: "Fitting", status: "done", created_at: Date.parse(at(6)), seq: 2 },
      ],
      [{ decision_id: "perm-a", frame_id: "f-1", tool: "env_setup", title: "Install", state: "allowed", scope: "once", created_at: at(5) }],
    ));
    expect(transcriptShape()).toEqual(live);
    expect(turnTexts()).toEqual(liveText);
    // One action row for the turn, not one per stored paragraph.
    expect(messages().querySelectorAll(".msg-actions")).toHaveLength(1);
  });

  it("closes a turn at the next question, and ends a stopped one with its marker", async () => {
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "First?", created_at: at(0) },
        { role: "assistant", content: "Looking.", created_at: at(1) },
        { role: "assistant", content: "_Stopped by user._", created_at: at(3), cancelled: { reason: "user", request_id: "web-1" } },
        { role: "user", content: "Second?", created_at: at(4) },
        { role: "assistant", content: "Answer.", created_at: at(5), failure: { request_id: "web-2", code: "max_turns" } },
      ],
      [{ step_id: "s-1", kind: "read", title: "Reading", status: "done", created_at: Date.parse(at(2)), seq: 1 }],
    ));
    expect(transcriptShape()).toEqual([
      "msg user",
      "turn:process(open),md,step,stopped,actions",
      "msg user",
      "turn:md,msg-failure-meta,actions",
    ]);
    const stopped = messages().querySelectorAll(":scope > .msg.assistant")[0] as HTMLElement;
    expect(stopped.classList.contains("turn-stopped")).toBe(true);
    // The marker row is not part of what Copy copies.
    expect(turnTexts()).toEqual(["Looking.", "Answer."]);
  });

  it("leaves a running turn's stored cards unfinished, and its replay takes them over", async () => {
    await paintHistory(
      interleaveHistory(
        [{ role: "user", content: "Fold change?", message_id: "m-1", created_at: at(0) }],
        [
          { step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "done", created_at: Date.parse(at(1)), seq: 1 },
          { step_id: "s-2", kind: "write", title: "Writing fit.py", status: "running", created_at: Date.parse(at(2)), seq: 2 },
        ],
      ),
      true,
    );
    // No action row on a turn that has not ended.
    expect(transcriptShape()).toEqual(["msg user", "turn:process(open),step,step"]);
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Reading the plate first.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading plate.csv", status: "running" });
    onEvent(chunk("Now the fit.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-2", kind: "write", title: "Writing fit.py", status: "running" });
    // The stored turn is gone with its last card: one container for the turn.
    expect(transcriptShape()).toEqual(["msg user", "turn:process(open),md,step,md,step,md"]);
    expect(messages().querySelectorAll(".step")).toHaveLength(2);
  });

  it("keeps following when a replay moves stored cards from above the view", async () => {
    const host = messages() as HTMLElement;
    await paintHistory(
      interleaveHistory(
        [{ role: "user", content: "Go", message_id: "m-1", created_at: at(0) }],
        [{ step_id: "s-1", kind: "read", title: "Reading", status: "done", created_at: Date.parse(at(1)), seq: 1 }],
      ),
      true,
    );
    Object.assign(host, { scrollHeight: 1000, clientHeight: 400, scrollTop: 600 });
    _messagesFollow.value = true;
    flushScrollNow();
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading", status: "running" });
    // What the browser does when a card above the view moves to the end: it
    // lowers scrollTop to hold the view, and the scroll event is measured.
    host.scrollTop = 450;
    updateJumpPill();
    flushScrollNow();
    expect(host.scrollTop).toBe(1000);
    expect(_messagesFollow.value).toBe(true);
    unbindMessageScroll();
  });

  it("puts an older page into the turns it belongs to", async () => {
    const held = {
      messages: [
        { role: "assistant", content: "Found it.", message_id: "m-3", created_at: at(4) },
        { role: "user", content: "Next?", message_id: "m-4", created_at: at(5) },
        { role: "assistant", content: "Answer.", message_id: "m-5", created_at: at(6) },
      ],
      steps: [{ step_id: "s-1", kind: "read", title: "Reading", status: "done", created_at: Date.parse(at(3)), seq: 1 }],
      approvals: [],
    };
    await paintHistory(interleaveHistory(held.messages, held.steps));
    // The first page starts inside a turn whose beginning was not loaded.
    expect(transcriptShape()).toEqual(["turn:process(closed),step,md,actions", "msg user", "turn:md,actions"]);
    const below = messages().children[2];
    prependHistory(
      messages(),
      [
        { role: "user", content: "First?", message_id: "m-1", created_at: at(1) },
        { role: "assistant", content: "Looking.", message_id: "m-2", created_at: at(2) },
      ],
      held,
    );
    expect(transcriptShape()).toEqual(["msg user", "turn:process(closed),md,step,md,actions", "msg user", "turn:md,actions"]);
    expect(turnTexts()).toEqual(["Looking. Found it.", "Answer."]);
    expect(messages().querySelectorAll(".step")).toHaveLength(1);
    // Nothing from the first loaded question down was rebuilt.
    expect(messages().children[3]).toBe(below);
  });
});

// --------------------------------------------------------------------------
// CHAT-8: small things in the transcript
// --------------------------------------------------------------------------

describe("transcript details", () => {
  it("shows a project-folder reference as a file chip, not as reference syntax", () => {
    const row = renderStored({
      role: "user",
      content: "@project:data/plate3.xlsx  fit the growth curves, then @project:notes.md.",
      message_id: "m-1",
    }) as HTMLElement;
    expect(row.querySelector(".bubble")?.textContent).toBe("@data/plate3.xlsx  fit the growth curves, then @notes.md.");
    const chips = Array.from(row.querySelectorAll(".msg-ref-chip")) as HTMLElement[];
    expect(chips.map((chip) => chip.textContent)).toEqual(["plate3.xlsx", "notes.md"]);
    expect(chips[0]?.title).toContain("data/plate3.xlsx");
    // An ordinary message gets no chip row.
    const plain = renderStored({ role: "user", content: "no files here", message_id: "m-2" }) as HTMLElement;
    expect(plain.querySelector(".msg-refs")).toBeNull();
  });

  it("a reopened turn shows one plan card for all of its plan updates", async () => {
    const plan = (id: string, second: number, steps: number): Record<string, unknown> => ({
      step_id: id,
      kind: "plan",
      title: "Planning",
      summary: steps === 1 ? "1 step" : steps + " steps",
      status: "done",
      created_at: Date.parse(at(second)),
      seq: second,
      output: { todos: Array.from({ length: steps }, (_, n) => ({ content: "todo " + (n + 1), status: "pending" })) },
    });
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "First?", created_at: at(0) },
        { role: "assistant", content: "Planning.", created_at: at(1) },
        { role: "assistant", content: "Done.", created_at: at(5) },
        { role: "user", content: "Second?", created_at: at(6) },
        { role: "assistant", content: "Again.", created_at: at(9) },
      ],
      [plan("p-1", 2, 2), plan("p-2", 3, 3), plan("p-3", 4, 3), plan("p-4", 7, 1)],
    ));
    const turns = Array.from(messages().querySelectorAll(":scope > .msg.assistant")) as HTMLElement[];
    expect(turns.map((turn) => turn.querySelectorAll(".step-plan").length)).toEqual([1, 1]);
    // The first turn's card is the latest of its three updates; the next turn has its own.
    expect(turns[0]?.querySelector(".step-plan .s-meta")?.textContent).toBe("3 steps");
    expect(turns[1]?.querySelector(".step-plan .s-meta")?.textContent).toBe("1 step");
    expect(transcriptShape()).toEqual(["msg user", "turn:md,step,md,actions", "msg user", "turn:step,md,actions"]);
  });
});

// --------------------------------------------------------------------------
// CHAT-6: the session's file strips follow one placement rule
// --------------------------------------------------------------------------

describe("the session's file strips", () => {
  it("both stay last when a new turn starts", () => {
    const strip = (cls: string): HTMLElement => {
      const node = document.createElement("details");
      node.className = cls;
      messages().appendChild(node);
      return node;
    };
    renderStored({ role: "user", content: "First?", message_id: "m-1" });
    const inputs = strip("uploaded");
    const files = strip("generated");
    // The follow-up's bubble, as send() adds it, then its turn.
    messages().appendChild(bubble("And the residuals?"));
    keepStripsLast();
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Looking.\n"));
    const order = Array.from(messages().children).map((node) => (node as HTMLElement).className);
    // Neither strip is removed, and neither is left between the turns.
    expect(order).toEqual(["msg user", "msg user", "msg assistant", "uploaded", "generated"]);
    expect(messages().children[3]).toBe(inputs);
    expect(messages().children[4]).toBe(files);
  });
});

// --------------------------------------------------------------------------
// M-69: a turn's code cells are on screen live and after a reload
// --------------------------------------------------------------------------

/** The turn's cards and prose, a card by its sorted classes and its head's text. */
function turnCards(): string[] {
  const wrap = messages().querySelector(":scope > .msg.assistant") as HTMLElement | null;
  if (!wrap) return [];
  return Array.from(wrap.children).map((node) => {
    const el = node as HTMLElement;
    if (el.classList.contains("turn-process-head")) return processRow(el);
    const classes = bareClasses(el).sort().join(".");
    const head = el.querySelector(".a-head") || el.querySelector(".s-head");
    if (head) return classes + " :: " + (head.textContent || "");
    if (el.classList.contains("md")) return "md :: " + (el.textContent || "").trim();
    return classes;
  });
}

function toolChunk(text: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { type: "text_chunk", root_frame_id: "f-1", block_type: "tool", chunk: text, ...extra };
}

/** One Cell as the live stream sends it (`cell_run._start_stream` + `_emit_error`). */
function streamCell(id: string, index: number, title: string, code: string, output: string, error = ""): void {
  onEvent(toolChunk("⚙" + title + "\n", { cell_index: index, producing_cell_id: id }));
  onEvent(toolChunk(code + "\n----- output -----\n", { producing_cell_id: id }));
  if (output) onEvent(toolChunk(output, { producing_cell_id: id }));
  if (error) onEvent(toolChunk("\n" + error, { producing_cell_id: id }));
}

describe("a turn's code cells, live and reopened", () => {
  const CODE_1 = "# Load the plate\nfor i in range(3):\n    print('row', i)";
  const CODE_2 = "# ===== Fit the model =====\nraise ValueError('bad shape')";
  const TRACE = "Traceback (most recent call last):\nValueError: bad shape";

  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  it("shows the same cards, outcomes and code after a reload", async () => {
    renderStored({ role: "user", content: "Fit it", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Loading the plate.\n\n"));
    streamCell("c-1", 1, "Load the plate", CODE_1, "row 0\nrow 1\nrow 2\n");
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "artifact", title: "Load the plate", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status: "done", summary: "2 artifacts", output: { artifacts: [] } });
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    onEvent(chunk("The plate loaded.\n\n"));
    streamCell("c-2", 2, "Fit the model", CODE_2, "fitting\n", TRACE);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "error", error: TRACE });
    onEvent(chunk("This cell failed.\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = turnCards();
    const liveBodies = Array.from(messages().querySelectorAll(".activity pre")).map((pre) => pre.textContent);
    expect(live).toEqual([
      "process(closed)",
      "md :: Loading the plate.",
      // H-30: each head ends with its last printed line or its exception.
      // H-25: the cell's Saving step is "· 2 artifacts" on its own row.
      "activity.ok :: Load the plate3 output lines2 artifactsrow 2",
      "md :: The plate loaded.",
      "activity.failed :: Fit the modelFailed · 3 output linesValueError: bad shape",
      "md :: This cell failed.",
      "msg-actions",
    ]);

    // Reopened: the stored rows, the step and the two Cells' execution-log entries.
    messages().replaceChildren();
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Fit it", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "Loading the plate.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: "The plate loaded.", message_id: "m-3", created_at: at(4) },
        { role: "assistant", content: "This cell failed.", message_id: "m-4", created_at: at(7) },
      ],
      [{ step_id: "s-1", kind: "artifact", title: "Load the plate", status: "done", summary: "2 artifacts", created_at: Date.parse(at(3)), seq: 0 }],
      [],
      [
        {
          producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Load the plate", source: CODE_1,
          stdout: "row 0\nrow 1\nrow 2\n", stderr: "", error: "", status: "ok",
          started_at: Date.parse(at(2)), finished_at: Date.parse(at(2)) + 500,
        },
        {
          producing_cell_id: "c-2", cell_index: 2, origin: "agent", title: "Fit the model", source: CODE_2,
          stdout: "fitting\n", stderr: "", error: TRACE, status: "error",
          started_at: Date.parse(at(5)), finished_at: Date.parse(at(5)) + 300,
        },
      ],
    ));
    expect(turnCards()).toEqual(live);
    // The code and output are those the live card streamed, once it is opened.
    const heads = Array.from(messages().querySelectorAll(".activity .a-head")) as Array<HTMLElement & { onclick: () => void }>;
    heads.forEach((head) => head.onclick());
    expect(Array.from(messages().querySelectorAll(".activity pre")).map((pre) => pre.textContent)).toEqual(liveBodies);
  });

  it("names a generated title as the ended card did, with the time the cell ran", async () => {
    await paintHistory(interleaveHistory(
      [{ role: "user", content: "Go", message_id: "m-1", created_at: at(0) }],
      [],
      [],
      [
        {
          producing_cell_id: "c-3", cell_index: 3, origin: "agent", title: "Running analysis · cell 3",
          source: "print('ok')", stdout: "ok\n", status: "ok", started_at: Date.parse(at(1)), finished_at: Date.parse(at(1)) + 65_000,
        },
        // A Notebook REPL cell never had a card in the conversation.
        { producing_cell_id: "c-4", cell_index: 4, origin: "notebook", source: "x", status: "ok", started_at: Date.parse(at(2)) },
      ],
    ));
    expect(turnCards()).toEqual(["process(open)", "activity.ok :: Analysis · cell 3ok1:05"]);
  });

  it("shows the example session's cells as cards on reopen, as it streamed them (SCI-03)", async () => {
    await paintHistory(interleaveHistory(
      [{ role: "user", content: "Analyse the protein family", message_id: "m-1", created_at: at(0) }],
      [],
      [],
      [
        {
          producing_cell_id: "c-e1", cell_index: 1, origin: "example", title: "Fetch the family records",
          source: "# Fetch the family records\nprint('ok')", stdout: "ok\n", status: "ok",
          started_at: Date.parse(at(1)), finished_at: Date.parse(at(1)) + 400,
        },
      ],
    ));
    expect(turnCards()).toEqual(["process(open)", "activity.ok :: Fetch the family recordsok"]);
  });

  it("streams a reopened running turn's replay into the cards the reload drew", async () => {
    await paintHistory(
      interleaveHistory(
        [{ role: "user", content: "Fit it", message_id: "m-1", created_at: at(0) }],
        [],
        [],
        [{
          producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Load the plate", source: CODE_1,
          stdout: "row 0\nrow 1\nrow 2\n", status: "ok", started_at: Date.parse(at(1)), finished_at: Date.parse(at(1)) + 100,
        }],
      ),
      true,
    );
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Loading the plate.\n\n"));
    streamCell("c-1", 1, "Load the plate", CODE_1, "row 0\nrow 1\nrow 2\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    // One card, in the live turn, after the prose the replay put before it.
    expect(messages().querySelectorAll(".activity")).toHaveLength(1);
    expect(transcriptShape()).toEqual(["msg user", "turn:process(open),md,activity ok,md"]);
    // The title is on the head, not echoed as the body's first line (CHAT-6).
    // H-35: the code and the output are two blocks, without the divider.
    expect(messages().querySelector(".activity pre.a-src")?.textContent).toBe(CODE_1);
    expect(messages().querySelector(".activity pre.a-out")?.textContent).toBe("row 0\nrow 1\nrow 2\n");
  });

  it("keeps a recorded Cell's duration when the replay streams into its reopened card (NB-4)", async () => {
    const started = Date.parse(at(1));
    await paintHistory(
      interleaveHistory(
        [{ role: "user", content: "Fit it", message_id: "m-1", created_at: at(0) }],
        [],
        [],
        [{
          producing_cell_id: "c-2", cell_index: 2, origin: "agent", title: "Running analysis · cell 2", source: CODE_1,
          stdout: "row 0\n", status: "ok", started_at: started, finished_at: started + 3000,
        }],
      ),
      true,
    );
    const time = () => messages().querySelector(".activity .a-time")?.textContent;
    expect(time()).toBe("0:03");
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    streamCell("c-2", 2, "Running analysis · cell 2", CODE_1, "row 0\n");
    // While the replay runs, the card says the recorded time, not the time since the Cell began.
    expect(time()).toBe("0:03");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "ok" });
    expect(messages().querySelectorAll(".activity")).toHaveLength(1);
    expect(time()).toBe("0:03");
  });

  it("says in the UI language where to choose another R when the R kernel refused, live and reopened (M-58)", async () => {
    await setLang("zh");
    const NO_R =
      "R kernel unavailable: no R interpreter available: build the prebuilt 'r' environment (openai4s setup), " +
      "install R so Rscript is on PATH, or choose an R under Runtime environment (Python / R) in the session options";
    const help = (): string[] =>
      Array.from(messages().querySelectorAll(".activity .cell-help")).map((node) => node.textContent || "");
    renderStored({ role: "user", content: "用 R 画生存曲线", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    streamCell("c-r", 1, "KM in R", "library(survival)", "", NO_R);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-r", cell_index: 1, status: "error", error: NO_R });
    const live = help();
    expect(live).toHaveLength(1);
    expect(live[0]).toContain("本会话没有可用的 R");
    expect(live[0]).toContain("会话选项 → 运行环境（Python / R）");
    // Settling again does not add a second line.
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-r", cell_index: 1, status: "error", error: NO_R });
    expect(help()).toEqual(live);
    turnDone("failed", { type: "frame_update", status: "failed" });

    messages().replaceChildren();
    await paintHistory(interleaveHistory(
      [{ role: "user", content: "用 R 画生存曲线", message_id: "m-1", created_at: at(0) }],
      [],
      [],
      [{
        producing_cell_id: "c-r", cell_index: 1, origin: "agent", title: "KM in R", source: "library(survival)",
        stdout: "", stderr: "", error: NO_R, status: "error", started_at: Date.parse(at(1)), finished_at: Date.parse(at(1)) + 50,
      }],
    ));
    expect(help()).toEqual(live);
    // An ordinary failure gets no such line.
    expect(help().some((line) => line.includes("Traceback"))).toBe(false);
    await setLang("en");
  });
});

// --------------------------------------------------------------------------
// TURN-4: the conversation says what the running turn is doing
// --------------------------------------------------------------------------

describe("the running turn's status row", () => {
  const row = (): HTMLElement | null => messages().querySelector(".turn-status");
  const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
  const detail = (): string => row()?.querySelector(".ts-detail")?.textContent || "";
  const hintLine = (): string => document.getElementById("composer-hint")?.textContent || "";

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
    vi.stubGlobal("hint", (text: string) => {
      (document.getElementById("composer-hint") as HTMLElement).textContent = text || "";
    });
    bindTurnStatus();
  });

  afterEach(() => {
    resetTurnStatus();
    vi.useRealTimers();
  });

  it("follows the turn through its phases and is gone when the turn ends", () => {
    const started: unknown[] = [];
    const cleared: unknown[] = [];
    const realSet = globalThis.setInterval;
    const realClear = globalThis.clearInterval;
    vi.stubGlobal("setInterval", (...args: Parameters<typeof setInterval>) => {
      const id = realSet(...args);
      started.push(id);
      return id;
    });
    vi.stubGlobal("clearInterval", (id: Parameters<typeof clearInterval>[0]) => {
      cleared.push(id);
      realClear(id);
    });
    expect(row()).toBeNull();
    renderStored({ role: "user", content: "Fold change?", message_id: "m-1" });
    running.value = true;
    // Before the turn's first event: under the question.
    expect(label()).toBe("Waiting for the model");
    expect(messages().lastElementChild).toBe(row());
    expect(row()?.getAttribute("aria-live")).toBe("polite");

    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    const wrap = messages().querySelector(":scope > .msg.assistant") as HTMLElement;
    expect(wrap.nextSibling).toBe(row());

    _liveCell.value = { draft: true, status: "drafting", source: "import numpy as np\nx = 1\nprint(x)" };
    expect(label()).toBe("Writing a cell");
    expect(detail()).toContain("3 lines so far");
    _liveCell.value = { draft: true, status: "drafting", source: "import numpy as np" };
    expect(detail()).toContain("1 line so far");
    _liveCell.value = { status: "running", source: "print(1)" };
    expect(label()).toBe("Running the cell");
    _liveCell.value = null;
    expect(label()).toBe("Waiting for the model");

    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "fetch", title: "Fetching", status: "running" });
    expect(label()).toBe("Waiting for the tool");
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status: "done" });
    expect(label()).toBe("Waiting for the model");

    onEvent({ type: "await_permission", root_frame_id: "f-1", frame_id: "f-1", decision_id: "perm-s", tool: "bash", title: "Run" });
    expect(label()).toBe("Waiting for your approval");
    onEvent({ type: "permission_resolved", root_frame_id: "f-1", decision_id: "perm-s", allow: true, scope: "once" });
    expect(label()).toBe("Waiting for the model");
    // Still the row after the live turn, whatever the turn appended.
    expect(wrap.nextSibling).toBe(row());

    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(row()).toBeNull();
    // Every ticker it started is stopped (a leaked one has failed CI before).
    expect(started.length).toBeGreaterThan(0);
    expect(started.every((id) => cleared.includes(id))).toBe(true);
  });

  it("counts the phase's time where a screen reader is not told every second", () => {
    running.value = true;
    vi.advanceTimersByTime(45_000);
    expect(detail()).toBe("45 s");
    expect(row()?.querySelector(".ts-detail")?.getAttribute("aria-hidden")).toBe("true");
    expect(label()).toBe("Waiting for the model");
    // A new phase starts its own count.
    _liveCell.value = { status: "running", source: "x" };
    vi.advanceTimersByTime(3_000);
    expect(detail()).toBe("3 s");
    vi.advanceTimersByTime(62_000);
    expect(detail()).toBe("1 min 5 s");
  });

  it("tells waiting for the model from the model writing, and says a retry (CHAT-7)", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    expect(label()).toBe("Waiting for the model");
    onEvent(chunk("Loading the plate"));
    expect(label()).toBe("Writing the answer");
    // A cell ran: the next model call waits for its first words again.
    _liveCell.value = { status: "running", source: "x = 1" };
    _liveCell.value = null;
    expect(label()).toBe("Waiting for the model");
    // The server streams a notice before it sends a request again.
    onEvent(chunk("\n\n_The model service is busy; retrying (attempt 2)…_\n\n"));
    expect(label()).toBe("Retrying (attempt 2)");
    onEvent(chunk("\n\n_模型长时间没有返回数据，正在重新请求（第 3 次）…_\n\n"));
    expect(label()).toBe("Retrying (attempt 3)");
    onEvent(chunk("Back to the fit."));
    expect(label()).toBe("Writing the answer");
  });

  it("says its words again in the language just picked, without waiting for its next tick (I18N-1)", async () => {
    running.value = true;
    expect(label()).toBe("Waiting for the model");
    await setLang("zh");
    expect(label()).toBe("等待模型响应");
    expect(detail()).toBe("已 0 秒");
    await setLang("en");
    expect(label()).toBe("Waiting for the model");
  });

  it("counts the model wait from the turn's server start and the last recorded cell, not the reload (CHAT-7)", () => {
    const now = Date.now();
    // A turn the server started two minutes ago, reopened now with one cell that ended 30 s ago.
    executionQueue.value = { owner: { owner: { kind: "agent", id: "exec-1" }, started_at: (now - 120_000) / 1000 } };
    running.value = true;
    expect(label()).toBe("Waiting for the model");
    expect(detail()).toBe("2 min 0 s");
    // The reopen draws the turn's recorded cell (`renderStoredCell`, as the history paint does).
    renderStoredCell({
      producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Load", source: "x = 1",
      stdout: "", status: "ok", started_at: now - 33_000, finished_at: now - 30_000,
    });
    vi.advanceTimersByTime(1_000);
    expect(detail()).toBe("31 s");
    // A recorded tool step after it; its replayed events do not move the start to the replay.
    renderStoredStep({ step_id: "s-r", kind: "fetch", title: "Fetching", status: "done", created_at: now - 10_000 });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-r", kind: "fetch", title: "Fetching", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-r", status: "done" });
    vi.advanceTimersByTime(1_000);
    expect(label()).toBe("Waiting for the model");
    expect(detail()).toBe("12 s");
    executionQueue.value = null;
  });

  it("replaces a status line that described one moment once the turn moves on", () => {
    const say = (text: string): void => (globalThis as unknown as { hint: (t: string) => void }).hint(text);
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    say("Now running your queued message: “fit again”");
    notePassingHint();
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-9", kind: "fetch", title: "Fetching", status: "running" });
    expect(hintLine()).toBe(t("toast.running"));

    // With no new phase it is stale after a few seconds anyway.
    say("This session is still running in the background; resuming…");
    notePassingHint();
    vi.advanceTimersByTime(7_000);
    expect(hintLine()).toContain("resuming");
    vi.advanceTimersByTime(2_000);
    expect(hintLine()).toBe(t("toast.running"));

    // A line something else put there since is not its to replace.
    say("Now running your queued message: “x”");
    notePassingHint();
    say("Stopping…");
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-9", status: "done" });
    vi.advanceTimersByTime(20_000);
    expect(hintLine()).toBe("Stopping…");
  });

  it("the resume line goes with the reconnected stream's first event (SYNC-3)", () => {
    const say = (text: string): void => (globalThis as unknown as { hint: (t: string) => void }).hint(text);
    running.value = true;
    say(t("conv.resuming.hint"));
    noteResumingHint();
    // Another session's event says nothing about this one's stream.
    handleIncomingMessage(JSON.stringify({ type: "probe_event", root_frame_id: "f-2", seq: 3 }));
    expect(hintLine()).toBe(t("conv.resuming.hint"));
    // The first event of this one: the stream is back, though no phase changed.
    handleIncomingMessage(JSON.stringify({ type: "probe_event", root_frame_id: "f-1", seq: 4 }));
    expect(hintLine()).toBe(t("toast.running"));
    // Only that line: a later event leaves whatever came after it alone.
    say("Stopping…");
    handleIncomingMessage(JSON.stringify({ type: "probe_event", root_frame_id: "f-1", seq: 5 }));
    expect(hintLine()).toBe("Stopping…");
  });

  it("a turn that starts says so in every tab, whatever the line said before (SYNC-7)", () => {
    const say = (text: string): void => (globalThis as unknown as { hint: (t: string) => void }).hint(text);
    // The tab that pressed Stop, after the stopped turn ended; a watching tab had "".
    say("Stopping the current turn… then the queued message runs");
    running.value = false;
    onEvent({ type: "frame_update", frame_id: "f-1", root_frame_id: "f-1", status: "processing", execution_id: "exec-q" });
    expect(running.value).toBe(true);
    // (The real status line draws its spinner before the words.)
    expect(hintLine().trim()).toBe(t("toast.running"));
  });
});

// --------------------------------------------------------------------------
// SYNC-8: a language switch relabels what is already on screen
// --------------------------------------------------------------------------

describe("a language switch", () => {
  afterEach(async () => {
    await setLang("en");
  });

  it("relabels decided and open approval cards in place", async () => {
    permCards.value = Object.create(null);
    renderStoredPermission({ decision_id: "p-done", frame_id: "f-1", tool: "bash", title: "Run", state: "allowed", scope: "once" });
    renderStoredPermission({
      decision_id: "p-denied", frame_id: "f-1", tool: "bash", title: "Run", state: "denied", scope: "once", message: "no",
    });
    renderStoredPermission({ decision_id: "p-open", frame_id: "f-1", tool: "bash", title: "Run", state: "pending" });
    const [done, denied, open] = Array.from(messages().querySelectorAll(".perm-card")) as HTMLElement[];
    const reason = open?.querySelector(".perm-fb") as HTMLInputElement;
    reason.value = "typed before the switch";
    expect(done?.querySelector(".perm-status")?.textContent).toBe("Allowed");

    await setLang("zh");
    expect(done?.querySelector(".perm-status")?.textContent).toBe("已允许");
    expect(denied?.querySelector(".perm-reason")?.textContent).toBe("原因：no");
    expect(open?.querySelector(".perm-allow")?.textContent).toBe("允许");
    expect(reason.placeholder).toBe("（可选）拒绝原因，会反馈给智能体");
    // Relabelled, not rebuilt: what the user typed is still there.
    expect(reason.value).toBe("typed before the switch");
    expect(open?.querySelector(".perm-fb")).toBe(reason);
  });
});

// --------------------------------------------------------------------------
// SYNC-10: a link to a session that does not exist
// --------------------------------------------------------------------------

describe("a missing session", () => {
  const buttons = () => Array.from(messages().querySelectorAll(".missing-session button")) as HTMLElement[];
  const shown = () => buttons().filter((b) => b.style.visibility !== "hidden").map((b) => b.textContent);

  it("says so and offers the way back to the project and Home", async () => {
    const toProject = vi.fn();
    const toHome = vi.fn();
    renderMissingSession(messages(), { project: { open: toProject, there: Promise.resolve(true) }, home: toHome });
    await Promise.resolve();
    const panel = messages().querySelector(".missing-session") as HTMLElement;
    expect(panel.getAttribute("role")).toBe("alert");
    expect(panel.querySelector(".es-title")?.textContent).toBe("Session not found");
    expect(shown()).toEqual(["Back to the project", "Back to Home"]);
    buttons().forEach((b) => (b as unknown as { onclick: () => void }).onclick());
    expect(toProject).toHaveBeenCalledTimes(1);
    expect(toHome).toHaveBeenCalledTimes(1);
  });

  it.each([
    [true, ["Back to the project", "Back to Home"]],
    [false, ["Back to Home"]],
  ])("keeps the place of the way to the project until it is known whether it is there (%s)", async (there, then) => {
    let know = (_there: boolean): void => undefined;
    const asked = new Promise<boolean>((resolve) => { know = resolve; });
    renderMissingSession(messages(), { project: { open: vi.fn(), there: asked }, home: vi.fn() });
    const before = buttons();
    expect(shown()).toEqual(["Back to Home"]);
    know(there);
    await asked;
    expect(shown()).toEqual(then);
    // Nothing has moved under the pointer: the same buttons, one after the other.
    expect(buttons()).toEqual(before);
    expect(before.map((b) => b.textContent)).toEqual(["Back to the project", "Back to Home"]);
  });

  it("offers only Home when no project is known", () => {
    renderMissingSession(messages(), { project: null, home: vi.fn() });
    expect(buttons().map((b) => b.textContent)).toEqual(["Back to Home"]);
  });

  it("in team mode names the likely reason: no access to a teammate's session (TEAM-26)", async () => {
    const { teamUser } = await import("../chrome/team-identity");
    const sub = () => (messages().querySelector(".missing-session .es-sub") as HTMLElement).textContent || "";
    renderMissingSession(messages(), { project: null, home: vi.fn() });
    expect(sub()).toContain("does not exist or has been deleted");
    messages().innerHTML = "";
    teamUser.value = { username: "bob", role: "member" };
    try {
      renderMissingSession(messages(), { project: null, home: vi.fn() });
      expect(sub()).toContain("you do not have access");
      expect(sub()).toContain("visible to the project");
    } finally {
      teamUser.value = null;
    }
  });
});

// --------------------------------------------------------------------------
// SYNC-13: a turn reads at its end as a reload shows it
// --------------------------------------------------------------------------

describe("a finished turn and its stored rows", () => {
  it("keys the newest stored turn as a reload assembles it", () => {
    const row = (role: string, content: string, extra: Record<string, unknown> = {}) => ({ role, content, ...extra });
    expect(lastStoredTurnKey([row("user", "Fit it"), row("assistant", "Loading."), row("assistant", "Done:  fitted.")])).toBe(
      "Loading. Done: fitted.",
    );
    // A stopped marker closes its turn; it is not prose.
    expect(
      lastStoredTurnKey([
        row("user", "Fit it"),
        row("assistant", "Loading."),
        row("assistant", "Stopped by user", { cancelled: { reason: "user" } }),
      ]),
    ).toBe("Loading.");
    // The page does not reach the turn's question: unknown, not "different".
    expect(lastStoredTurnKey([row("assistant", "Loading.")])).toBeNull();
  });

  it("re-reads the transcript only when what streamed is not what was stored", async () => {
    const urls: string[] = [];
    const stored = {
      messages: [
        { role: "user", content: "Fit it", seq: 1, message_id: "m-1" },
        { role: "assistant", content: "Done: fitted.", seq: 2, message_id: "m-2" },
      ],
      has_earlier: false,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        urls.push(String(url));
        return json(String(url).includes("/messages") ? stored : String(url).includes("/status") ? { running: false } : []);
      }),
    );
    const gen = _openGen.value;
    // The same prose: one read of the newest page, no repaint.
    expect(await reconcileFinishedTurn("f-1", gen, "Done: fitted.")).toBe(false);
    expect(urls.filter((url) => !url.includes("/messages"))).toEqual([]);
    // A retry notice streamed live but never stored: the transcript is re-read.
    urls.length = 0;
    expect(await reconcileFinishedTurn("f-1", gen, "The model service is busy; retrying (attempt 2)… Done: fitted.")).toBe(true);
    expect(urls.some((url) => !url.includes("/messages"))).toBe(true);
    // Another session's turn, or a turn that started meanwhile, is left alone.
    expect(await reconcileFinishedTurn("f-2", gen, "x")).toBe(false);
    running.value = true;
    expect(await reconcileFinishedTurn("f-1", gen, "x")).toBe(false);
  });

  it("is asked for at a turn's end with what streamed", async () => {
    const asked: unknown[][] = [];
    vi.stubGlobal("reconcileFinishedTurn", (...args: unknown[]) => asked.push(args));
    renderStored({ role: "user", content: "Fit it", message_id: "m-1" });
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "text_chunk", root_frame_id: "f-1", block_type: "text", chunk: "Done:\n\n fitted." });
    turnDone("completed", { type: "frame_update", status: "completed" });
    await Promise.resolve();
    expect(asked).toEqual([["f-1", _openGen.value, "Done: fitted."]]);
  });

  describe("after the kernel was stopped under it", () => {
    const COUNT = "Kernel stopped; 2 queued items were cancelled.";
    const UNCONFIRMED = "Error: Stop not confirmed. Check the kernel's status before you stop it again.";
    const OTHER = "Stopped the kernels of “Beta”; 3 queued items were cancelled.";
    const RESUMING = (): string => " " + t("conv.resuming.hint"); // after its spinner
    const line = (): string => document.getElementById("composer-hint")?.textContent || "";
    const settle = (): Promise<unknown> => new Promise((resolve) => setTimeout(resolve, 0));
    beforeEach(resetKernelMonitor);

    /**
     * One stop of a running turn, or of a Cell run by hand (`turn: false`),
     * with two messages queued behind it. The turn's end and the kernel's
     * event come over the socket, the stop's answer and the re-read of the
     * transcript over requests of their own, so only "the end comes first" is
     * given. Returns the status line as it stood after the answer and after
     * each step that followed it.
     */
    async function stopped(
      order: string[],
      { lost = false, ended = "cancelled", turn = true, since = { running: true } as Record<string, unknown> } = {},
    ): Promise<string[]> {
      let answer: () => void = () => undefined;
      let read: () => void = () => undefined;
      let runs = true;
      let missed = {};
      const answered = new Promise<void>((resolve) => (answer = resolve));
      const readable = new Promise<void>((resolve) => (read = resolve));
      vi.stubGlobal("hint", hint);
      vi.stubGlobal("reconcileFinishedTurn", reconcileFinishedTurn);
      vi.stubGlobal("fetch", vi.fn(async (input: string) => {
        const url = String(input);
        if (url.endsWith("/kernel/stop")) {
          await answered;
          if (lost) throw new TypeError("Failed to fetch");
          return json({ ok: true, state: "stopped", frame_id: "f-1", cancelled_queued: ["exec-a", "exec-b"] });
        }
        const status = {
          running: runs, status: runs ? "processing" : ended,
          kernel: { alive: runs, r: { alive: false } }, ...missed,
        };
        await readable;
        if (url.endsWith("/status")) return json(status);
        if (url.endsWith("/steps")) return json({ steps: [] });
        if (url.endsWith("/approvals")) return json({ approvals: [] });
        if (!url.includes("/messages")) return json({});
        return json({ messages: [{ role: "user", content: "Fit it", seq: 1, message_id: "m-1" }], has_earlier: false });
      }));
      historyLoad.value = null;
      const cell = { type: "notebook_cell_start", root_frame_id: "f-1", frame_id: "f-1", producing_cell_id: "c-1" };
      registerNotebookHandlers();
      if (turn) {
        onEvent({ type: "frame_update", root_frame_id: "f-1", frame_id: "f-1", status: "processing" });
        onEvent({ type: "text_reset", root_frame_id: "f-1" });
        onEvent({ type: "text_chunk", root_frame_id: "f-1", block_type: "text", chunk: "Loading the" });
      } else onEvent(cell);
      const stop = kernelCtl("stop");
      await settle();
      const steps: Record<string, () => void> = {
        end: () => {
          runs = false;
          onEvent({ type: "frame_update", root_frame_id: "f-1", frame_id: "f-1", status: ended });
        },
        event: () => handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" }),
        answer,
        read,
        // The socket was away, and what the stopping turn had started is sent again.
        again: () => {
          onEvent(cell);
          if (turn) handleKernelStatus({ type: "kernel_status", status: "restarted", frame_id: "f-1" });
        },
        // A message sent while the kernel was stopping runs right after it.
        next: () => {
          runs = true;
          onEvent({ type: "frame_update", root_frame_id: "f-1", frame_id: "f-1", status: "processing" });
        },
        // Something that the socket was away for: a history read is what tells of it.
        missed: () => { missed = since; },
        reread: () => void recoverConversation("f-1", _openGen.value),
        // The Compute panel stops another session's kernels too.
        other: () => { hint(OTHER); rememberStopLine("f-2", () => OTHER); },
      };
      const said: string[] = [];
      for (const step of order) {
        steps[step]!();
        for (let i = 0; i < 6; i += 1) await settle();
        // The re-read is what used to clear the line: it is over before the next step.
        if (step === "read") {
          await vi.waitFor(() => expect(["loaded", "partial"]).toContain((historyLoad.value as { status?: string } | null)?.status));
        }
        if (step === "answer" || said.length) said.push(line());
      }
      await stop;
      return said;
    }

    const ORDERS = [
      ["answer", "end", "event", "read"],
      ["answer", "end", "read", "event"],
      ["end", "answer", "event", "read"],
      ["end", "answer", "read", "event"],
      ["end", "event", "answer", "read"],
      ["end", "event", "read", "answer"],
      ["end", "read", "answer", "event"],
      ["end", "read", "event", "answer"],
    ];

    it.each(ORDERS)("goes on saying how many queued items were cancelled (%s, %s, %s, %s)", async (...order) => {
      const rest = order.slice(order.indexOf("answer"));
      expect(await stopped(order)).toEqual(rest.map(() => COUNT));
    });

    it("is not taken for old by what the stopping turn had started, sent again", async () => {
      expect(await stopped(["again", "end", "event", "answer", "read"])).toEqual([COUNT, COUNT]);
      expect((await stopped(["answer", "again", "end", "event", "read"])).slice(2)).toEqual([COUNT, COUNT, COUNT]);
      // The same for a Cell run by hand, which has no turn around it.
      expect(await stopped(["again", "answer", "end", "event"], { turn: false })).toEqual([COUNT, COUNT, COUNT]);
    });

    it.each(ORDERS)("goes on saying what is known when the answer was lost (%s, %s, %s, %s)", async (...order) => {
      // The kernel's own event settles a lost answer, unless it had come before.
      const rest = order.slice(order.indexOf("answer"));
      const settled = rest.indexOf("event");
      expect(await stopped(order, { lost: true })).toEqual(
        rest.map((_step, at) => (settled >= 0 && at >= settled ? t("kernel.stopped") : UNCONFIRMED)),
      );
    });

    it("stays when the turn had just finished, and gives way when it failed", async () => {
      expect(await stopped(["answer", "end", "event", "read"], { ended: "completed" })).toEqual([COUNT, COUNT, COUNT, COUNT]);
      running.value = true;
      turnDone("failed", { type: "frame_update", status: "failed", request_id: "req-9" });
      expect(line()).toBe("Error: " + t("turn.failed") + " " + t("turn.supportId", "req-9"));
    });

    it.each<[string, () => void]>([
      ["turn", () => onEvent({ type: "frame_update", root_frame_id: "f-1", frame_id: "f-1", status: "processing" })],
      ["kernel", () => handleKernelStatus({ type: "kernel_status", status: "started", frame_id: "f-1" })],
      ["restarted kernel", () => handleKernelStatus({ type: "kernel_status", status: "restarted", frame_id: "f-1" })],
      ["recovered kernel", () => handleKernelStatus({ type: "kernel_status", status: "active", frame_id: "f-1" })],
      // A Cell starts the next kernel without a `kernel_status` of its own.
      ["Cell", () => onEvent({ type: "notebook_cell_start", root_frame_id: "f-1", frame_id: "f-1", producing_cell_id: "c-9" })],
    ])("says nothing of that stop once a new %s has started and was stopped too", async (_what, start) => {
      expect(await stopped(["end", "event", "answer", "read"])).toEqual([COUNT, COUNT]);
      start();
      running.value = true;
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      expect(line()).toBe("");
    });

    it("says nothing of that stop at the end of a turn that only a re-read told of", async () => {
      const said = await stopped(["end", "event", "answer", "read", "missed", "reread", "read"]);
      expect(said).toEqual([COUNT, COUNT, COUNT, expect.any(String), RESUMING()]);
      turnDone("completed", { type: "frame_update", status: "completed" });
      expect(line()).toBe("");
    });

    it("says the answer once when it comes after a turn that only a re-read told of", async () => {
      expect(await stopped(["end", "event", "missed", "reread", "read", "answer"])).toEqual([COUNT]);
      turnDone("completed", { type: "frame_update", status: "completed" });
      expect(line()).toBe("");
    });

    it.each<[string, Record<string, unknown>, string]>([
      ["a turn that is over again", { kernel: { alive: true, r: { alive: false } } }, ""],
      ["a Cell in R", { kernel: { alive: false, r: { alive: true } } }, ""],
      ["nothing", {}, COUNT],
      ["an older server's answer", { kernel: undefined }, COUNT],
    ])("goes by the kernel that a re-read finds: %s", async (_what, since, end) => {
      const said = await stopped(["end", "event", "answer", "read", "missed", "reread", "read"], { since });
      expect(said).toEqual([COUNT, COUNT, COUNT, expect.any(String), end]);
    });

    it("holds when the later turn was stopped too while the re-read that saw it was under way", async () => {
      const said = await stopped(["end", "event", "answer", "missed", "reread", "event", "read", "end"]);
      expect(said.slice(-2)).toEqual([RESUMING(), COUNT]);
    });

    it("is not taken for old by a re-read that saw the turn it stopped still running", async () => {
      expect(await stopped(["reread", "answer", "read", "end"])).toEqual([COUNT, RESUMING(), COUNT]);
      // Without an answer, the turn that runs may be the one that was to be stopped.
      expect(await stopped(["answer", "reread", "read", "end"], { lost: true })).toEqual([
        UNCONFIRMED, expect.any(String), RESUMING(), UNCONFIRMED,
      ]);
    });

    it("says the answer once, and not again at the end of a turn that had started before it came", async () => {
      expect(await stopped(["end", "event", "next", "answer"])).toEqual([COUNT]);
      turnDone("completed", { type: "frame_update", status: "completed" });
      expect(line()).toBe("");
    });

    it.each([
      ["end", "event", "answer", "other", "read"],
      ["answer", "other", "end", "read"],
    ])("keeps the word on another session that was stopped after this one (%s, %s, %s, %s)", async (...order) => {
      const [first, ...rest] = await stopped(order.filter(Boolean));
      expect(first).toBe(COUNT);
      expect(new Set(rest)).toEqual(new Set([OTHER]));
    });

    it("keeps the word on another session when a re-read finds this one at work", async () => {
      const said = await stopped(["end", "event", "answer", "read", "next", "other", "reread", "read", "end"]);
      expect(said.slice(-3)).toEqual([expect.any(String), RESUMING(), OTHER]);
    });

    it("lets the composer's own Stop speak first, and not in red", async () => {
      expect(await stopped(["end", "event", "answer"], { lost: true })).toEqual([UNCONFIRMED]);
      running.value = true;
      noteForStop("Stopping… the queued message runs next");
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
      expect(line()).toBe("Stopping… the queued message runs next");
    });

    /** Something of the same stop still comes, which would clear the line. */
    const more = (): void => {
      running.value = true;
      turnDone("cancelled", { type: "frame_update", status: "cancelled" });
    };

    it("holds for the next stop as well, from this page or another", async () => {
      expect(await stopped(["end", "event", "next", "answer"])).toEqual([COUNT]);
      expect(await stopped(["answer", "end", "event", "read"])).toEqual([COUNT, COUNT, COUNT, COUNT]);
      expect(await stopped(["end", "event", "next", "answer"])).toEqual([COUNT]);
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" });
      more();
      expect(line()).toBe(t("kernel.stopped"));
    });

    it("is repeated for ten seconds from the last word on that stop", async () => {
      expect(await stopped(["end", "answer"])).toEqual([COUNT]);
      const answered = Date.now();
      const clock = vi.spyOn(Date, "now");
      const later = (seconds: number, then: () => void): string => {
        clock.mockReturnValue(answered + seconds * 1000);
        then();
        return line();
      };
      expect(later(9, () => handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" }))).toBe(COUNT);
      expect(later(18, more)).toBe(COUNT);
      expect(later(20, more)).toBe("");
      clock.mockRestore();
    });

    it("does not come back once the reader has put it away", async () => {
      expect(await stopped(["end", "event", "answer"], { lost: true })).toEqual([UNCONFIRMED]);
      more();
      expect(line()).toBe(UNCONFIRMED);
      const close = document.querySelector<HTMLElement>("#composer-hint .hint-dismiss")!;
      close.onclick!({} as PointerEvent);
      more();
      expect(line()).toBe("");
    });

    it("is repeated in the language the page has by then", async () => {
      expect(await stopped(["end", "event", "answer"])).toEqual([COUNT]);
      await setLang("zh");
      more();
      expect(line()).toBe("内核已停止，取消了 2 项排队中的工作。");
      await setLang("en");
      expect(await stopped(["end", "event", "answer"], { lost: true })).toEqual([UNCONFIRMED]);
      await setLang("zh");
      more();
      expect(line()).toBe("错误：停止结果未确认，请先查看内核状态，再决定是否重新停止。");
      handleKernelStatus({ type: "kernel_status", status: "stopped", frame_id: "f-1" });
      await setLang("en");
      more();
      expect(line()).toBe(t("kernel.stopped"));
    });
  });
});

// --------------------------------------------------------------------------
// Decision 30: the server's progress lines in the UI language
// --------------------------------------------------------------------------

describe("the server's progress lines follow the UI language, the model's prose does not", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  const turnMd = (): string =>
    Array.from(messages().querySelectorAll(":scope > .msg.assistant .md"))
      .map((node) => node.textContent || "")
      .join("\n");

  it("says a live English narration in a Chinese UI, and keeps what was sent for Copy", async () => {
    await setLang("zh");
    renderStored({ role: "user", content: "Fit the growth curves", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("The plate has 96 wells.\n\n"));
    onEvent(chunk(PROGRESS_COPY.en["cell.r"] + "\n\n"));
    onEvent(chunk(PROGRESS_COPY.en["finished.output"] + "\n```text\nslope 2.1\n```\n\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const shown = turnMd();
    expect(shown).toContain(PROGRESS_COPY.zh["cell.r"]);
    expect(shown).toContain(PROGRESS_COPY.zh["finished.output"]);
    expect(shown).toContain("slope 2.1");
    expect(shown).not.toContain(PROGRESS_COPY.en["cell.r"]);
    // The model's own sentence is never translated.
    expect(shown).toContain("The plate has 96 wells.");
    // Copy and the rating read what the turn sent, as its stored rows say it.
    expect(turnTexts()[0]).toContain(turnTextKey(PROGRESS_COPY.en["cell.r"]));
  });

  it("says a stored Chinese row in an English UI, with its output block verbatim", async () => {
    const rows = [
      { role: "user", content: "拟合生长曲线", message_id: "m-1", created_at: at(0) },
      { role: "assistant", content: "先看一下孔板。", message_id: "m-2", created_at: at(1) },
      { role: "assistant", content: PROGRESS_COPY.zh["cell.python"], message_id: "m-3", created_at: at(2) },
      {
        role: "assistant",
        content: [PROGRESS_COPY.zh["finished.head"], "```text\n斜率 2.1\n```", "（共 9 行，完整输出在 Notebook。）"].join("\n"),
        message_id: "m-4",
        created_at: at(3),
      },
      { role: "assistant", content: "更新了计划（3 步，完成 1 步）。", message_id: "m-5", created_at: at(4) },
    ];
    await setLang("en");
    await paintHistory(interleaveHistory(rows, [], []));
    const shown = turnMd();
    expect(shown).toContain(PROGRESS_COPY.en["cell.python"]);
    expect(shown).toContain(PROGRESS_COPY.en["finished.head"]);
    expect(shown).toContain("斜率 2.1");
    expect(shown).toContain("(9 lines in total; the full output is in the Notebook.)");
    expect(shown).toContain("Updated the plan (3 steps, 1 done).");
    expect(shown).toContain("先看一下孔板。");
    expect(shown).not.toContain(PROGRESS_COPY.zh["cell.python"]);
    // The rating key is the stored text, whatever the language on screen.
    const key = turnTexts()[0];

    // The same rows after a switch to Chinese (what the transcript's language
    // re-read paints): Chinese again, the same key.
    messages().replaceChildren();
    await setLang("zh");
    await paintHistory(interleaveHistory(rows, [], []));
    expect(turnMd()).toContain(PROGRESS_COPY.zh["cell.python"]);
    expect(turnTexts()[0]).toBe(key);
  });

  it("says a single stored row in the UI language too", async () => {
    await setLang("en");
    const row = renderStored({ role: "assistant", content: PROGRESS_COPY.zh.plan, message_id: "m-9" }) as HTMLElement;
    expect(row.querySelector(".md")?.textContent || "").toContain(PROGRESS_COPY.en.plan);
  });
});

// --------------------------------------------------------------------------
// G-57: a finished cell's note goes on its card, live and reopened
// --------------------------------------------------------------------------

describe("a finished cell's note", () => {
  const CODE = "# Count the wells\nfor i in range(9):\n    print('well', i)";
  const OUT = Array.from({ length: 9 }, (_v, i) => `well ${i}`).join("\n") + "\n";
  const NOTE = [
    PROGRESS_COPY.en["finished.head"],
    "```text\nwell 0\nwell 1\nwell 2\nwell 3\n```",
    "(9 lines in total; the full output is in the Notebook.)",
    "It also wrote 2 stderr line(s), which may contain warnings or errors; see the Notebook.",
  ].join("\n");

  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  it("is folded into the card it follows instead of three blocks of prose", async () => {
    renderStored({ role: "user", content: "Count them", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Counting.\n\n"));
    streamCell("c-1", 1, "Count the wells", CODE, OUT);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    onEvent(chunk(NOTE + "\n\n"));
    onEvent(chunk("Nine wells.\n\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = turnCards();
    expect(live).toEqual([
      "process(closed)",
      "md :: Counting.",
      "activity.ok :: Count the wells9 output lines2 stderr lineswell 8",
      "md :: Nine wells.",
      "msg-actions",
    ]);
    expect(turnMdText()).not.toContain("The cell finished");
    expect(turnMdText()).not.toContain("lines in total");
    // Copy and the rating still read the note, as the stored row has it.
    const key = turnTexts()[0];
    expect(key).toContain(turnTextKey("(9 lines in total; the full output is in the Notebook.)"));

    messages().replaceChildren();
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Count them", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "Counting.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: NOTE, message_id: "m-3", created_at: at(4) },
        { role: "assistant", content: "Nine wells.", message_id: "m-4", created_at: at(5) },
      ],
      [],
      [],
      [
        {
          producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Count the wells", source: CODE,
          stdout: OUT, stderr: "", error: "", status: "ok",
          started_at: Date.parse(at(2)), finished_at: Date.parse(at(2)) + 400,
        },
      ],
    ));
    expect(turnCards()).toEqual(live);
    expect(turnTexts()[0]).toBe(key);
  });

  it("stays prose with no cell card to go to, or with prose after the card", async () => {
    renderStored({ role: "user", content: "Count them", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk(NOTE + "\n\n"));
    streamCell("c-1", 1, "Count the wells", CODE, OUT);
    onEvent(chunk("The model's own words first.\n\n"));
    onEvent(chunk(NOTE + "\n\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(turnMdText().split(PROGRESS_COPY.en["finished.head"]).length - 1).toBe(2);
  });
});

function turnMdText(): string {
  return Array.from(messages().querySelectorAll(":scope > .msg.assistant .md"))
    .map((node) => node.textContent || "")
    .join("\n");
}

// --------------------------------------------------------------------------
// G-58: the running cell's output is in view without opening its card
// --------------------------------------------------------------------------

describe("a running cell's live output", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  const card = (): HTMLElement => messages().querySelector(".activity") as HTMLElement;

  it("shows its last lines while it runs and closes when it ends", () => {
    renderStored({ role: "user", content: "Run it", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(toolChunk("⚙Fit\n", { cell_index: 1, producing_cell_id: "c-1" }));
    onEvent(toolChunk("fit()\n----- output -----\n", { producing_cell_id: "c-1" }));
    // Only code so far: nothing printed yet, nothing to show.
    expect(card().classList.contains("live-tail")).toBe(false);
    onEvent(toolChunk("epoch 1\nepoch 2\n", { producing_cell_id: "c-1" }));
    expect(card().classList.contains("live-tail")).toBe(true);
    expect(showsLiveTail(card())).toBe(true);
    expect(card().classList.contains("open")).toBe(false);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    expect(card().classList.contains("live-tail")).toBe(false);
    expect(card().classList.contains("open")).toBe(false);
  });

  it("closes a card the turn's end or a Stop settles too", () => {
    renderStored({ role: "user", content: "Run it", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    streamCell("c-1", 1, "Fit", "fit()", "epoch 1\nepoch 2\n");
    expect(card().classList.contains("live-tail")).toBe(true);
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(card().classList.contains("live-tail")).toBe(false);
  });
});

// --------------------------------------------------------------------------
// G-54: adjacent steps collapse into one group, live and reopened
// --------------------------------------------------------------------------

describe("a run of steps", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  const NARRATION = PROGRESS_COPY.en["cell.python"];
  const note = (out: string): string => PROGRESS_COPY.en["finished.output"] + "\n```text\n" + out + "\n```";

  /** The turn's children: a group row by its state and words, anything else by its classes. */
  function turnShape(): string[] {
    const wrap = messages().querySelector(":scope > .msg.assistant") as HTMLElement | null;
    if (!wrap) return [];
    return Array.from(wrap.children).map((node) => {
      const el = node as HTMLElement;
      if (el.classList.contains("turn-process-head")) {
        // The process row (G-54 follow-up), without its duration.
        const words = Array.from(el.querySelectorAll(".tp-lbl span")).filter((span) => !span.classList.contains("tp-time"));
        return processRow(el) + " :: " + words.map((span) => span.textContent).join(" · ");
      }
      if (el.classList.contains("step-group-head")) {
        const hidden = el.classList.contains("tp-hidden") ? " [hidden]" : "";
        return `group(${el.getAttribute("aria-expanded")})${hidden} :: ${el.textContent}`;
      }
      const hidden = el.classList.contains("sg-hidden") || el.classList.contains("tp-hidden") ? " [hidden]" : "";
      if (el.classList.contains("md")) return "md" + hidden + " :: " + (el.textContent || "").trim();
      const head = el.querySelector(".a-head") || el.querySelector(".s-head");
      const name = el.classList.contains("activity") ? "cell" : el.className.split(/\s+/).filter((c) => c.startsWith("step-") || c === "msg-actions").join(".");
      return name + hidden + (head ? " :: " + head.textContent : "");
    });
  }

  function groupHead(): HTMLElement & { onclick: () => void } {
    return messages().querySelector(".step-group-head") as HTMLElement & { onclick: () => void };
  }

  it("is one summary row with the running step in view, opened and closed as a disclosure", async () => {
    renderStored({ role: "user", content: "Run three", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk(NARRATION + "\n\n"));
    streamCell("c-1", 1, "Load", "load()", "a\nb\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    onEvent(chunk(note("a\nb") + "\n\n"));
    onEvent(chunk(NARRATION + "\n\n"));
    streamCell("c-2", 2, "Fit", "fit()", "", "ValueError: bad");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "error", error: "ValueError: bad" });
    // Two cards: nothing is grouped yet.
    expect(groupHead()).toBeNull();
    onEvent(chunk(NARRATION + "\n\n"));
    streamCell("c-3", 3, "Plot", "plot()", "drawn\n");

    const running = turnShape();
    // The turn's process row is open while the turn runs (G-54 follow-up).
    expect(running[0]).toBe("process(open) :: Working · 3 steps so far: ran 3 cells · 1 failed");
    expect(running[1]).toBe("group(false) :: Ran 3 cells · 3 steps · 1 failed");
    expect(running.slice(2, 7).every((row) => row.includes("[hidden]"))).toBe(true);
    // Running: in view while its group is closed.
    expect(running[7]).toMatch(/^cell :: Plot/);
    const head = groupHead();
    expect(head.tagName).toBe("BUTTON");
    expect(head.getAttribute("type")).toBe("button");
    const controlled = String(head.getAttribute("aria-controls")).split(" ");
    expect(controlled).toHaveLength(6);
    expect(controlled.every((id) => !!document.getElementById(id))).toBe(true);

    head.onclick();
    expect(head.getAttribute("aria-expanded")).toBe("true");
    expect(turnShape().filter((row) => row.includes("[hidden]"))).toEqual([]);
    head.onclick();
    expect(head.getAttribute("aria-expanded")).toBe("false");

    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-3", cell_index: 3, status: "ok" });
    onEvent(chunk(note("drawn") + "\n\n"));
    onEvent(chunk("All three ran; the fit failed.\n\n"));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = turnShape();
    // Finished with an answer: the whole process, the group with it, is under its row.
    expect(live[0]).toBe("process(closed) :: Worked through 3 steps: ran 3 cells · 1 failed");
    expect(live[1]).toBe("group(false) [hidden] :: Ran 3 cells · 3 steps · 1 failed");
    expect(live.slice(2, 8).every((row) => row.includes("[hidden]"))).toBe(true);
    expect(live.slice(8)).toEqual(["md :: All three ran; the fit failed.", "msg-actions"]);

    // Reopened: the same rows and the three Cells' execution-log entries.
    messages().replaceChildren();
    const cell = (id: string, index: number, title: string, source: string, stdout: string, start: number, error = "") => ({
      producing_cell_id: id, cell_index: index, origin: "agent", title, source, stdout, stderr: "", error,
      status: error ? "error" : "ok", started_at: Date.parse(at(start)), finished_at: Date.parse(at(start)) + 300,
    });
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Run three", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: NARRATION, message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: note("a\nb"), message_id: "m-3", created_at: at(3) },
        { role: "assistant", content: NARRATION, message_id: "m-4", created_at: at(4) },
        { role: "assistant", content: NARRATION, message_id: "m-5", created_at: at(7) },
        { role: "assistant", content: note("drawn"), message_id: "m-6", created_at: at(9) },
        { role: "assistant", content: "All three ran; the fit failed.", message_id: "m-7", created_at: at(10) },
      ],
      [],
      [],
      [
        cell("c-1", 1, "Load", "load()", "a\nb\n", 2),
        cell("c-2", 2, "Fit", "fit()", "", 5, "ValueError: bad"),
        cell("c-3", 3, "Plot", "plot()", "drawn\n", 8),
      ],
    ));
    expect(turnShape()).toEqual(live);
  });

  it("keeps the model's own words between steps in view, and never groups the plan", () => {
    renderStored({ role: "user", content: "Look around", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading a.csv", status: "done" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-2", kind: "read", title: "Reading b.csv", status: "done" });
    onEvent(chunk("Both read; now the plan.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-3", kind: "plan", title: "Planning", status: "done" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-4", kind: "read", title: "Reading c.csv", status: "done" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-5", kind: "search", title: "Searching", status: "done" });
    expect(groupHead()).toBeNull();
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-6", kind: "search", title: "Searching", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-6", status: "error", output: { error: "boom" } });
    const rows = turnShape();
    expect(rows.filter((row) => row.startsWith("group("))).toEqual([
      "group(false) :: Searched 2 times, looked at 1 file · 3 steps · 1 failed",
    ]);
    // The plan card and the prose stay out of the group.
    expect(rows.some((row) => row.startsWith("step-plan") && !row.includes("[hidden]"))).toBe(true);
    expect(rows).toContain("md :: Both read; now the plan.");
  });
});

// --------------------------------------------------------------------------
// G-59: a long wait says what it is waiting on and why
// --------------------------------------------------------------------------

describe("a long model wait", () => {
  const row = (): HTMLElement | null => messages().querySelector(".turn-status");
  const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
  const detail = (): string => row()?.querySelector(".ts-detail")?.textContent || "";
  const note = (): string => row()?.querySelector(".ts-note")?.textContent || "";

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
    vi.stubGlobal("hint", (text: string) => {
      (document.getElementById("composer-hint") as HTMLElement).textContent = text || "";
    });
    bindTurnStatus();
  });

  afterEach(async () => {
    resetTurnStatus();
    vi.useRealTimers();
    await setLang("en");
  });

  const retrying = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
    type: "model_wait",
    root_frame_id: "f-1",
    frame_id: "f-1",
    state: "retrying",
    attempt: 2,
    attempts: 3,
    reason: "busy",
    status: 503,
    ...extra,
  });

  it("says attempt k of n and the reason the server's model_wait gave, in the UI language", async () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(retrying());
    expect(label()).toBe("Retrying (attempt 2 of 3)");
    expect(note()).toBe("the model service is busy (HTTP 503)");
    // The prose notice that follows its event keeps what the event said.
    onEvent(chunk("\n\n_The model service is busy; retrying (attempt 2)…_\n\n"));
    expect(label()).toBe("Retrying (attempt 2 of 3)");
    await setLang("zh");
    expect(label()).toBe("正在重试（第 2 次，共 3 次）");
    expect(note()).toBe("模型服务暂时繁忙（HTTP 503）");
    await setLang("en");
    onEvent(retrying({ attempt: 3, reason: "stream_timeout", status: undefined }));
    expect(label()).toBe("Retrying (attempt 3 of 3)");
    expect(note()).toBe("the model sent nothing for too long");
    // The model's words: no longer a retry, nothing to explain.
    onEvent(chunk("Back to the fit."));
    expect(label()).toBe("Writing the answer");
    expect(note()).toBe("");
  });

  it("says a request that got no response at all is being sent once more", async () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(retrying({ reason: "header_timeout", status: undefined }));
    expect(label()).toBe("Retrying (attempt 2 of 3)");
    expect(note()).toBe("the model service sent no response for too long");
    // The server's notice for it (`completions.llm_retry_notice`) is read as
    // that same retry, so the row keeps the reason the event gave.
    onEvent(
      chunk("\n\n_The model service has not answered the request for too long; sending it once more (attempt 2)…_\n\n"),
    );
    expect(label()).toBe("Retrying (attempt 2 of 3)");
    expect(note()).toBe("the model service sent no response for too long");
    await setLang("zh");
    expect(note()).toBe("模型服务长时间没有响应");
    onEvent(chunk("\n\n_模型服务收到请求后长时间没有响应，正在重新发送一次（第 2 次）…_\n\n"));
    expect(label()).toBe("正在重试（第 2 次，共 3 次）");
    expect(note()).toBe("模型服务长时间没有响应");
  });

  it("ignores another session's model_wait", () => {
    running.value = true;
    onEvent(retrying({ root_frame_id: "f-2", frame_id: "f-2" }));
    expect(label()).toBe("Waiting for the model");
    expect(note()).toBe("");
  });

  it("after 30 s with no reply and no retry, says the request is out", () => {
    running.value = true;
    vi.advanceTimersByTime(29_000);
    expect(note()).toBe("");
    vi.advanceTimersByTime(2_000);
    expect(note()).toBe("request sent, no reply yet");
    // The count itself is unchanged.
    expect(detail()).toBe("31 s");
  });

  it("tells the Reviewer reading the answer from waiting for a tool", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "r-1", kind: "review", title: "Reviewer", status: "running" });
    expect(label()).toBe("Reviewing the answer");
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "r-1", status: "done", output: { verdict: "pass" } });
    expect(label()).toBe("Waiting for the model");
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "fetch", title: "Fetching", status: "running" });
    expect(label()).toBe("Waiting for the tool");
  });
});

// --------------------------------------------------------------------------
// G-59: while the model thinks, the row shows its latest reasoning line
// --------------------------------------------------------------------------

describe("the model's reasoning while it thinks", () => {
  const row = (): HTMLElement | null => messages().querySelector(".turn-status");
  const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
  const note = (): string => row()?.querySelector(".ts-note")?.textContent || "";
  const summary = (): HTMLElement | null => row()?.querySelector(".ts-summary") || null;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
    vi.stubGlobal("hint", (text: string) => {
      (document.getElementById("composer-hint") as HTMLElement).textContent = text || "";
    });
    bindTurnStatus();
  });

  afterEach(async () => {
    resetTurnStatus();
    vi.useRealTimers();
    await setLang("en");
  });

  const thinking = (text: string, extra: Record<string, unknown> = {}): Record<string, unknown> => ({
    type: "model_wait",
    root_frame_id: "f-1",
    frame_id: "f-1",
    state: "thinking",
    summary: text,
    ...extra,
  });

  it("says the model is thinking and shows the line, outside the polite announcements", async () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    vi.advanceTimersByTime(40_000);
    expect(note()).toBe("request sent, no reply yet");
    onEvent(thinking("Comparing the two fits before choosing a model"));
    expect(label()).toBe("The model is thinking");
    expect(summary()?.textContent).toBe("Comparing the two fits before choosing a model");
    expect(summary()?.getAttribute("aria-live")).toBe("off");
    // It is replying, so "no reply yet" no longer holds.
    expect(note()).toBe("");
    onEvent(thinking("Residuals favour the four-parameter fit"));
    expect(summary()?.textContent).toBe("Residuals favour the four-parameter fit");
    await setLang("zh");
    expect(label()).toBe("模型正在思考");
    // The model's own words are shown as they came.
    expect(summary()?.textContent).toBe("Residuals favour the four-parameter fit");
    await setLang("en");
    // The model's reply text: the thinking line is over.
    onEvent(chunk("The four-parameter fit is better."));
    expect(label()).toBe("Writing the answer");
    expect(summary()?.textContent).toBe("");
  });

  it("gives way to a retry and to the next cell, and ignores another session's line", () => {
    running.value = true;
    onEvent(thinking("Planning the plot", { root_frame_id: "f-2", frame_id: "f-2" }));
    expect(label()).toBe("Waiting for the model");
    expect(summary()?.textContent || "").toBe("");
    onEvent(thinking("Planning the plot"));
    onEvent({
      type: "model_wait",
      root_frame_id: "f-1",
      frame_id: "f-1",
      state: "retrying",
      attempt: 2,
      attempts: 3,
      reason: "busy",
    });
    expect(label()).toBe("Retrying (attempt 2 of 3)");
    expect(summary()?.textContent).toBe("");
    onEvent(thinking("Back to the plot after the retry"));
    expect(label()).toBe("The model is thinking");
    expect(summary()?.textContent).toBe("Back to the plot after the retry");
    // A blank line is not a thought.
    onEvent(thinking("   "));
    expect(summary()?.textContent).toBe("Back to the plot after the retry");
  });
});

// --------------------------------------------------------------------------
// G-54 (follow-up): everything before the final answer is one disclosure
// --------------------------------------------------------------------------

describe("a turn's process", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  afterEach(() => {
    planPending.value = false;
    _messagesFollow.value = true;
    vi.restoreAllMocks();
  });

  const ANSWER = "The slope is 2.1 (95% CI 1.9-2.3).";

  function turn(index = 0): HTMLElement & { _messageText?: string } {
    return messages().querySelectorAll(":scope > .msg.assistant")[index] as HTMLElement & { _messageText?: string };
  }

  function processHeadOf(wrap: HTMLElement): (HTMLElement & { onclick: () => void }) | null {
    const first = wrap.children[0] as HTMLElement | undefined;
    return first && first.classList.contains("turn-process-head") ? (first as HTMLElement & { onclick: () => void }) : null;
  }

  /** The turn as a reader sees it: what is in view, by kind and words. */
  function inView(wrap: HTMLElement): string[] {
    return Array.from(wrap.children)
      .filter((node) => !(node as HTMLElement).classList.contains("tp-hidden"))
      .map((node) => {
        const el = node as HTMLElement;
        if (el.classList.contains("turn-process-head")) return "process";
        if (el.classList.contains("md")) return "md :: " + (el.textContent || "").trim();
        if (el.classList.contains("activity")) return "cell";
        if (el.classList.contains("step")) return bareClasses(el).filter((name) => name.startsWith("step-")).join(".");
        return bareClasses(el).join(".");
      });
  }

  /** A real session's turn: the model says a sentence before nearly every card. */
  function streamRealTurn(): void {
    renderStored({ role: "user", content: "Fit the growth curves", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("I'll load the plate first.\n\n"));
    streamCell("c-1", 1, "Load the plate", "load()", "96 wells\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    onEvent(chunk("Loaded. Now the layout file.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-1", kind: "read", title: "Reading layout.csv", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-1", status: "done" });
    onEvent(chunk("Fitting the curves.\n\n"));
    streamCell("c-2", 2, "Fit", "fit()", "", "ValueError: bad shape");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "error", error: "ValueError: bad shape" });
    onEvent(chunk("The shape was wrong; checking the method.\n\n"));
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-2", kind: "search", title: "Searching", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "s-2", status: "done" });
    onEvent(chunk(ANSWER + "\n"));
  }

  const storedTurn = (extra: { user?: string; answer?: Record<string, unknown> } = {}): HistoryItem[] =>
    interleaveHistory(
      [
        { role: "user", content: extra.user || "Fit the growth curves", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "I'll load the plate first.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: "Loaded. Now the layout file.", message_id: "m-3", created_at: at(3) },
        { role: "assistant", content: "Fitting the curves.", message_id: "m-4", created_at: at(5) },
        { role: "assistant", content: "The shape was wrong; checking the method.", message_id: "m-5", created_at: at(7) },
        { role: "assistant", content: ANSWER, message_id: "m-6", created_at: at(9), ...(extra.answer || {}) },
      ],
      [
        { step_id: "s-1", kind: "read", title: "Reading layout.csv", status: "done", created_at: Date.parse(at(4)), seq: 1 },
        { step_id: "s-2", kind: "search", title: "Searching", status: "done", created_at: Date.parse(at(8)), seq: 2 },
      ],
      [],
      [
        {
          producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Load the plate", source: "load()",
          stdout: "96 wells\n", stderr: "", error: "", status: "ok", started_at: Date.parse(at(2)), finished_at: Date.parse(at(2)) + 300,
        },
        {
          producing_cell_id: "c-2", cell_index: 2, origin: "agent", title: "Fit", source: "fit()",
          stdout: "", stderr: "", error: "ValueError: bad shape", status: "error",
          started_at: Date.parse(at(6)), finished_at: Date.parse(at(6)) + 300,
        },
      ],
    );

  it("folds everything before the answer under one closed row, live and reopened, with the same Copy text", async () => {
    streamRealTurn();
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = turn();
    const head = processHeadOf(live);
    expect(head).not.toBeNull();
    expect(head?.tagName).toBe("BUTTON");
    expect(head?.getAttribute("type")).toBe("button");
    expect(head?.getAttribute("aria-expanded")).toBe("false");
    expect(head?.textContent).toBe("Worked through 4 steps: ran 2 cells, searched once, looked at 1 file · 1 failed");
    // Only the row, the answer and the action row are in view.
    expect(inView(live)).toEqual(["process", "md :: " + ANSWER, "msg-actions"]);
    // The row controls exactly the eight blocks before the answer, and the
    // group row their four narrated cards form (H-31: each sentence is on its
    // card, so the cards are adjacent).
    const controlled = String(head?.getAttribute("aria-controls")).split(" ");
    expect(controlled).toHaveLength(9);
    expect(controlled.every((id) => document.getElementById(id)?.classList.contains("tp-hidden"))).toBe(true);
    // Copy and the rating key still read the whole turn's prose.
    const copied = turnTextKey(live._messageText || "");
    expect(copied).toBe(
      turnTextKey(
        "I'll load the plate first. Loaded. Now the layout file. Fitting the curves. The shape was wrong; checking the method. " + ANSWER,
      ),
    );
    expect(live.querySelectorAll(".msg-actions")).toHaveLength(1);

    // Opened and closed again as a disclosure.
    head?.onclick();
    expect(head?.getAttribute("aria-expanded")).toBe("true");
    expect(live.querySelectorAll(".tp-hidden")).toHaveLength(0);
    head?.onclick();
    expect(head?.getAttribute("aria-expanded")).toBe("false");
    const liveShape = turnCards();

    // Reopened: the same rows, closed, with the time the turn took.
    messages().replaceChildren();
    await paintHistory(storedTurn());
    const reopened = turn();
    expect(turnCards()).toEqual(liveShape);
    expect(inView(reopened)).toEqual(["process", "md :: " + ANSWER, "msg-actions"]);
    expect(processHeadOf(reopened)?.textContent).toBe(
      "Worked through 4 steps: ran 2 cells, searched once, looked at 1 file · 1 failed · 9 s",
    );
    expect(turnTextKey(reopened._messageText || "")).toBe(copied);
  });

  it("keeps the review that follows the answer in view", async () => {
    streamRealTurn();
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "r-1", kind: "review", title: "Reviewer", status: "running" });
    onEvent({ type: "step_update", root_frame_id: "f-1", step_id: "r-1", status: "done", output: { verdict: "pass" } });
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(inView(turn())).toEqual(["process", "md :: " + ANSWER, "step-review", "msg-actions"]);

    messages().replaceChildren();
    const items = storedTurn();
    // Run on demand ten minutes after the answer, as a reader does.
    items.push({
      t: Date.parse(at(609)),
      seq: 3,
      kind: "step",
      v: { step_id: "r-1", kind: "review", title: "Reviewer", status: "done", output: { verdict: "pass" }, created_at: Date.parse(at(609)), seq: 3 },
    });
    await paintHistory(items);
    expect(inView(turn())).toEqual(["process", "md :: " + ANSWER, "step-review", "msg-actions"]);
    // The row says how long the work took, not when the review ran: a real
    // 16-minute turn read "26 min" once a later review had been added.
    expect(processHeadOf(turn())?.textContent).toBe(
      "Worked through 4 steps: ran 2 cells, searched once, looked at 1 file · 1 failed · 9 s",
    );
  });

  it("is open while the turn runs, with the running card and the live tail in view", () => {
    renderStored({ role: "user", content: "Fit the growth curves", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("I'll load the plate first.\n\n"));
    streamCell("c-1", 1, "Load the plate", "load()", "96 wells\n");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "ok" });
    onEvent(chunk("Now the fit.\n\n"));
    streamCell("c-2", 2, "Fit", "fit()", "epoch 1\n");
    const head = processHeadOf(turn()) as HTMLElement & { onclick: () => void };
    expect(head.getAttribute("aria-expanded")).toBe("true");
    expect(head.textContent).toBe("Working · 2 steps so far: ran 2 cells");
    expect(turn().querySelectorAll(".tp-hidden")).toHaveLength(0);
    // Closed by the reader while it runs: the running cell and the live tail stay in view.
    head.onclick();
    expect(inView(turn())).toEqual(["process", "cell", "md :: "]);
    // ...and the reader's choice stands when the turn ends: reopened by them, it stays open.
    head.onclick();
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-2", cell_index: 2, status: "ok" });
    onEvent(chunk(ANSWER));
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(head.getAttribute("aria-expanded")).toBe("true");
    expect(turn().querySelectorAll(".tp-hidden")).toHaveLength(0);
  });

  it("stays open when the reader had scrolled up while it ran", () => {
    streamRealTurn();
    _messagesFollow.value = false;
    turnDone("completed", { type: "frame_update", status: "completed" });
    expect(processHeadOf(turn())?.getAttribute("aria-expanded")).toBe("true");
    expect(turn().querySelectorAll(".tp-hidden")).toHaveLength(0);
  });

  it("stays open when the turn was stopped, failed, or ended on a plan to review, live and reopened", async () => {
    const liveEnd = (status: string, detail: Record<string, unknown>): string | null => {
      messages().replaceChildren();
      streamRealTurn();
      turnDone(status, detail);
      return processHeadOf(turn())?.getAttribute("aria-expanded") ?? null;
    };
    expect(liveEnd("cancelled", { type: "frame_update", status: "cancelled" })).toBe("true");
    expect(liveEnd("failed", { type: "frame_update", status: "failed", request_id: "web-1", code: "max_turns" })).toBe("true");
    planPending.value = true;
    expect(liveEnd("completed", { type: "frame_update", status: "completed" })).toBe("true");
    planPending.value = false;
    expect(liveEnd("completed", { type: "frame_update", status: "completed" })).toBe("false");

    const reopened = async (items: HistoryItem[]): Promise<string | null> => {
      messages().replaceChildren();
      await paintHistory(items);
      return processHeadOf(turn())?.getAttribute("aria-expanded") ?? null;
    };
    expect(await reopened(storedTurn({ answer: { failure: { request_id: "web-2", code: "max_turns" } } }))).toBe("true");
    expect(await reopened(storedTurn({ user: "[Plan Mode] Plan first.\n\nTask: Fit the growth curves" }))).toBe("true");
    expect(await reopened(storedTurn())).toBe("false");
    // A stopped turn: its marker ends it, and it stays open.
    const stopped = storedTurn();
    stopped.push({
      t: Date.parse(at(10)),
      seq: 1e15,
      kind: "msg",
      v: { role: "assistant", content: "_Stopped by user._", created_at: at(10), cancelled: { reason: "user", request_id: "web-3" } },
    });
    expect(await reopened(stopped)).toBe("true");
  });

  it("leaves a turn with no step alone", async () => {
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Hello?", created_at: at(0) },
        { role: "assistant", content: "Hello.", created_at: at(1) },
      ],
      [],
    ));
    expect(processHeadOf(turn())).toBeNull();
  });

  it("keeps a closed process searchable where the browser can open it at a match", async () => {
    const listeners = new Map<FakeEl, () => void>();
    vi.spyOn(FakeEl.prototype, "addEventListener").mockImplementation(function (this: FakeEl, ...args: unknown[]) {
      if (args[0] === "beforematch") listeners.set(this, args[1] as () => void);
    });
    Object.defineProperty((activeDoc as FakeDoc).body, "onbeforematch", { value: null, configurable: true });
    await paintHistory(storedTurn());
    const hidden = Array.from(turn().querySelectorAll(".tp-hidden")) as unknown as FakeEl[];
    // H-31: the eight blocks and the row of the group the narrated cards form.
    expect(hidden).toHaveLength(9);
    expect(hidden.every((node) => node.getAttribute("hidden") === "until-found")).toBe(true);
    // Find-in-page matched inside a card its closed group also hides: the
    // process and that group open (H-31: the narration is on that card now).
    const grouped = hidden.find((node) => node.classList.contains("sg-hidden")) as FakeEl;
    expect(grouped).toBeTruthy();
    listeners.get(grouped)?.();
    expect(processHeadOf(turn())?.getAttribute("aria-expanded")).toBe("true");
    expect(turn().querySelector(".step-group-head")?.getAttribute("aria-expanded")).toBe("true");
    expect(grouped.classList.contains("sg-hidden")).toBe(false);
    expect(hidden.every((node) => node.getAttribute("hidden") === null)).toBe(true);
  });
});

// --------------------------------------------------------------------------
// G-54 (follow-up): a status line before the answer is not part of the answer
// --------------------------------------------------------------------------

describe("the server's status line before an answer", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => json({}, 404)));
  });

  const FAILED = PROGRESS_COPY.en.failed.replace("{0}", "ValueError: bad shape");
  const ANSWER = "The fit failed on the shape; the slope from the first run is 2.1.";

  function shape(): string[] {
    const wrap = messages().querySelector(":scope > .msg.assistant") as HTMLElement;
    return Array.from(wrap.children).map((node) => {
      const el = node as HTMLElement;
      if (el.classList.contains("turn-process-head")) return processRow(el);
      const hidden = el.classList.contains("tp-hidden") ? " [hidden]" : "";
      if (el.classList.contains("md")) return "md" + hidden + " :: " + (el.textContent || "").trim();
      if (el.classList.contains("activity")) return "cell" + hidden;
      return bareClasses(el).join(".") + hidden;
    });
  }

  it("goes into the process, and the answer is its own block, live and reopened", async () => {
    renderStored({ role: "user", content: "Fit it", message_id: "m-1" });
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Fitting.\n\n"));
    streamCell("c-1", 1, "Fit", "fit()", "", "ValueError: bad shape");
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "c-1", cell_index: 1, status: "error", error: "ValueError: bad shape" });
    onEvent(chunk(FAILED + "\n\n"));
    onEvent(chunk(ANSWER));
    turnDone("completed", { type: "frame_update", status: "completed" });
    const live = shape();
    expect(live).toEqual([
      "process(closed)",
      "md [hidden] :: Fitting.",
      "cell [hidden]",
      // Rendered: the backticks are code formatting.
      "md [hidden] :: " + FAILED.replace(/`/g, ""),
      "md :: " + ANSWER,
      "msg-actions",
    ]);
    const copied = turnTexts();

    messages().replaceChildren();
    await paintHistory(interleaveHistory(
      [
        { role: "user", content: "Fit it", message_id: "m-1", created_at: at(0) },
        { role: "assistant", content: "Fitting.", message_id: "m-2", created_at: at(1) },
        { role: "assistant", content: FAILED, message_id: "m-3", created_at: at(3) },
        { role: "assistant", content: ANSWER, message_id: "m-4", created_at: at(4) },
      ],
      [],
      [],
      [
        {
          producing_cell_id: "c-1", cell_index: 1, origin: "agent", title: "Fit", source: "fit()",
          stdout: "", stderr: "", error: "ValueError: bad shape", status: "error",
          started_at: Date.parse(at(2)), finished_at: Date.parse(at(2)) + 300,
        },
      ],
    ));
    expect(shape()).toEqual(live);
    expect(turnTexts()).toEqual(copied);
  });
});
