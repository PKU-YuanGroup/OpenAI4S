/**
 * Test-only: just enough DOM for the transcript, and the live wiring a test
 * drives it through (Vitest runs in node, with no jsdom). The same fake as
 * `sync.test.ts`'s in-file one, shared so the H-numbered tests of the running
 * turn (H-25, H-30, H-31, H-32, H-33, H-35) each live in their own file.
 * Imported by tests only; nothing in the app imports it.
 */

import { vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { stream } from "../../stores/stream";
import { installSend } from "../send";
import { resetSendHandlers } from "../send/handlers";
import { registerBuiltinHandlers } from "../ws/handlers";
import { onEvent, resetWsHandlers } from "../ws/registry";
import { registerMessageHandlers } from "./handlers";
import { cancelFrame } from "./raf";
import type { LiveStream } from "./stream";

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

export class FakeText {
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

let activeDoc: FakeDoc | null = null;

export class FakeEl {
  parentNode: FakeEl | null = null;
  childNodes: FakeNode[] = [];
  id = "";
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = {};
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
    this.style.setProperty = (k: string, v: string) => {
      this.style[k] = v;
    };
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
  get previousElementSibling(): FakeEl | null {
    const all = this.parentNode ? this.parentNode.children : [];
    return all[all.indexOf(this) - 1] || null;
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
    let text = "";
    let inTag = false;
    for (const ch of String(value)) {
      if (ch === "<") inTag = true;
      else if (ch === ">" && inTag) inTag = false;
      else if (!inTag) text += ch;
    }
    this.textContent = text;
  }
  insertAdjacentHTML(_where: string, html: string): void {
    const holder = new FakeEl("div");
    holder.innerHTML = html;
    this.appendChild(new FakeText(holder.textContent));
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
  replaceWith(node: FakeNode): void {
    const parent = this.parentNode;
    if (!parent) return;
    parent.insertBefore(node, this);
    parent.removeChild(this);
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
  matchesSteps(steps: Step[], scope: FakeEl | null): boolean {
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

export class FakeDoc {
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

function mount(id: string): FakeEl {
  const node = (activeDoc as FakeDoc).createElement("div");
  node.id = id;
  (activeDoc as FakeDoc).body.appendChild(node);
  return node;
}

/** The transcript host. */
export function messages(): HTMLElement {
  return document.getElementById("messages") as HTMLElement;
}

/**
 * A fresh document with `#messages` and `#composer-hint`, the live handlers
 * registered and session `f-1` open, as `sync.test.ts` sets them up.
 */
export async function setupTranscript(): Promise<void> {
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
}

/** Undo `setupTranscript`; cancels a pending markdown flush first. */
export function teardownTranscript(): void {
  const live = stream.value as LiveStream | null;
  if (live && live._raf) {
    cancelFrame(live._raf);
    live._raf = null;
  }
  resetWsHandlers();
  vi.unstubAllGlobals();
  activeDoc = null;
}

/** A prose chunk of session `f-1`'s live turn. */
export function chunk(text: string): Record<string, unknown> {
  return { type: "text_chunk", root_frame_id: "f-1", block_type: "text", chunk: text };
}

export function toolChunk(text: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { type: "text_chunk", root_frame_id: "f-1", block_type: "tool", chunk: text, ...extra };
}

/** One Cell as the live stream sends it (`cell_run._start_stream` + `_emit_error`). */
export function streamCell(id: string, index: number, title: string, code: string, output: string, error = ""): void {
  onEvent(toolChunk("⚙" + title + "\n", { cell_index: index, producing_cell_id: id }));
  onEvent(toolChunk(code + "\n----- output -----\n", { producing_cell_id: id }));
  if (output) onEvent(toolChunk(output, { producing_cell_id: id }));
  if (error) onEvent(toolChunk("\n" + error, { producing_cell_id: id }));
}

export { onEvent };
