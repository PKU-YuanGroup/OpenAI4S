/**
 * Just enough DOM for the light viewers' tests (no jsdom here): elements with
 * classes, attributes, text, events and simple `.class` / `tag` selectors.
 * Install with `vi.stubGlobal("document", stubDocument())`.
 */

type Listener = (event: { type: string; target: StubNode; preventDefault: () => void }) => void;

export class StubNode {
  children: StubNode[] = [];
  parentNode: StubNode | null = null;
  /** A root marked `page` counts as attached to the document. */
  page = false;
  attrs: Record<string, string> = {};
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  listeners: Record<string, Listener[]> = {};
  html = "";
  private text = "";
  readonly tagName: string;
  // Element properties the viewers set directly.
  href = "";
  src = "";
  type = "";
  value = "";
  title = "";
  hidden = false;
  disabled = false;
  open = false;
  controls = false;
  preload = "";
  paused = true;
  loads = 0;
  scrolledTo = false;
  onclick: (() => void) | null = null;

  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }

  get className(): string {
    return this.attrs.class || "";
  }
  set className(value: string) {
    this.attrs.class = value;
  }
  get classList() {
    const list = () => this.className.split(/\s+/).filter(Boolean);
    return {
      add: (...names: string[]) => {
        this.className = Array.from(new Set([...list(), ...names])).join(" ");
      },
      remove: (...names: string[]) => {
        this.className = list().filter((n) => !names.includes(n)).join(" ");
      },
      contains: (name: string) => list().includes(name),
      toggle: (name: string, force?: boolean) => {
        const on = force ?? !list().includes(name);
        if (on) this.classList.add(name);
        else this.classList.remove(name);
        return on;
      },
    };
  }
  get textContent(): string {
    if (this.tagName === "#TEXT") return this.text;
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value);
  }
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.text = "";
    this.html = String(value);
  }
  get isConnected(): boolean {
    let node: StubNode | null = this;
    while (node) {
      if (node.page) return true;
      node = node.parentNode;
    }
    return false;
  }
  get firstChild(): StubNode | null {
    return this.children[0] ?? null;
  }
  get nextSibling(): StubNode | null {
    const siblings = this.parentNode ? this.parentNode.children : [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  appendChild(child: StubNode): StubNode {
    if (child.tagName === "#FRAGMENT") {
      for (const inner of [...child.children]) this.appendChild(inner);
      child.children = [];
      return child;
    }
    child.remove();
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: StubNode, before: StubNode | null): StubNode {
    child.remove();
    child.parentNode = this;
    const at = before ? this.children.indexOf(before) : -1;
    if (at < 0) this.children.push(child);
    else this.children.splice(at, 0, child);
    return child;
  }
  remove(): void {
    if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((n) => n !== this);
    this.parentNode = null;
  }
  contains(other: StubNode | null): boolean {
    for (let node = other; node; node = node.parentNode) if (node === this) return true;
    return false;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = String(value);
  }
  getAttribute(name: string): string | null {
    return name in this.attrs ? (this.attrs[name] as string) : null;
  }
  hasAttribute(name: string): boolean {
    return name in this.attrs;
  }
  removeAttribute(name: string): void {
    delete this.attrs[name];
    if (name === "src") this.src = "";
  }
  addEventListener(type: string, fn: Listener): void {
    (this.listeners[type] ||= []).push(fn);
  }
  removeEventListener(type: string, fn: Listener): void {
    this.listeners[type] = (this.listeners[type] || []).filter((l) => l !== fn);
  }
  dispatch(type: string): void {
    const event = { type, target: this, preventDefault: () => undefined };
    for (const fn of [...(this.listeners[type] || [])]) fn(event);
    if (type === "click" && this.onclick) this.onclick();
  }
  pause(): void {
    this.paused = true;
  }
  load(): void {
    this.loads++;
  }
  focus(): void {
    /* no focus model */
  }
  select(): void {
    /* no selection model */
  }
  scrollIntoView(): void {
    this.scrolledTo = true;
  }
  /** Every descendant (not this node), depth first. */
  descendants(): StubNode[] {
    return this.children.flatMap((c) => [c, ...c.descendants()]);
  }
  querySelectorAll(selector: string): StubNode[] {
    const match = (n: StubNode) =>
      selector.startsWith(".") ? n.classList.contains(selector.slice(1)) : n.tagName === selector.toUpperCase();
    return this.descendants().filter(match);
  }
  querySelector(selector: string): StubNode | null {
    return this.querySelectorAll(selector)[0] ?? null;
  }
}

export function stubDocument(): Record<string, unknown> {
  return {
    createElement: (tag: string) => new StubNode(tag),
    createElementNS: (_ns: string, tag: string) => new StubNode(tag),
    createDocumentFragment: () => new StubNode("#fragment"),
    createTextNode: (text: string) => {
      const node = new StubNode("#text");
      node.textContent = text;
      return node;
    },
  };
}

/** A detached-from-test-code root that counts as on the page. */
export function stubRoot(): StubNode {
  const root = new StubNode("div");
  root.page = true;
  return root;
}

export const asElement = (node: StubNode): HTMLElement => node as unknown as HTMLElement;
