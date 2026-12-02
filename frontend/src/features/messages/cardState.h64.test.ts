/**
 * H-64: a Cell whose requests the kernel egress proxy refused says how many on
 * its chat card. `notebook_cell_finished` carries `egress_blocked` (present
 * only when the proxy refused something); the card head gets one note in the
 * UI language.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { markEgressBlocked, settleLiveCellCard } from "./cardState";

type Fake = {
  className: string;
  textContent: string;
  title: string;
  dataset: Record<string, string>;
  children: Fake[];
  parentElement: Fake | null;
  classList: { add(name: string): void; remove(name: string): void; contains(name: string): boolean };
  readonly nextSibling: Fake | null;
  appendChild(child: Fake): Fake;
  insertBefore(child: Fake, before: Fake | null): Fake;
  querySelector(selector: string): Fake | null;
  querySelectorAll(selector: string): Fake[];
};

function fake(className = ""): Fake {
  const node: Fake = {
    className,
    textContent: "",
    title: "",
    dataset: {},
    children: [],
    parentElement: null,
    classList: {
      add(name) {
        if (!node.className.split(" ").includes(name)) node.className = (node.className + " " + name).trim();
      },
      remove(name) {
        node.className = node.className
          .split(" ")
          .filter((item) => item && item !== name)
          .join(" ");
      },
      contains(name) {
        return node.className.split(" ").includes(name);
      },
    },
    get nextSibling() {
      const siblings = node.parentElement ? node.parentElement.children : [];
      const at = siblings.indexOf(node);
      return at >= 0 ? siblings[at + 1] || null : null;
    },
    appendChild(child) {
      child.parentElement = node;
      node.children.push(child);
      return child;
    },
    insertBefore(child, before) {
      child.parentElement = node;
      const at = before ? node.children.indexOf(before) : -1;
      if (at < 0) node.children.push(child);
      else node.children.splice(at, 0, child);
      return child;
    },
    querySelector(selector) {
      return node.querySelectorAll(selector)[0] || null;
    },
    querySelectorAll(selector) {
      const name = selector.replace(/^\./, "");
      const found: Fake[] = [];
      for (const child of node.children) {
        if (child.className.split(" ").includes(name)) found.push(child);
        found.push(...child.querySelectorAll(selector));
      }
      return found;
    },
  };
  return node;
}

function card(cellId: string): { card: Fake; head: Fake } {
  const node = fake("activity running");
  node.dataset.state = "running";
  node.dataset.cellId = cellId;
  const head = node.appendChild(fake("a-head"));
  head.appendChild(fake("lbl"));
  head.appendChild(fake("meta"));
  head.appendChild(fake("chev-t"));
  return { card: node, head };
}

let host: Fake;

beforeEach(() => {
  host = fake("messages");
  vi.stubGlobal("document", {
    createElement: () => fake(),
    querySelector: (selector: string) => (selector === "#messages" ? host : null),
    querySelectorAll: () => [],
  });
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("zh");
});

const notes = (head: Fake) => head.children.filter((child) => child.className.includes("a-egress"));

describe("H-64 blocked-request note", () => {
  it("puts one note after the meta, in the UI language, and a later count wins", async () => {
    await setLang("en");
    const { card: node, head } = card("c1");
    markEgressBlocked(node as unknown as HTMLElement, 1);
    expect(notes(head).map((n) => n.textContent)).toEqual(["1 request blocked by network policy"]);
    markEgressBlocked(node as unknown as HTMLElement, 3);
    expect(notes(head).map((n) => n.textContent)).toEqual(["3 requests blocked by network policy"]);
    expect(head.children.map((c) => c.className)).toEqual(["lbl", "meta", "a-note a-egress", "chev-t"]);
    expect(notes(head)[0]?.title).toContain("the agent was told which hosts and why");
    expect(node.dataset.egressBlocked).toBe("3");
    await setLang("zh");
    const zh = card("c2");
    markEgressBlocked(zh.card as unknown as HTMLElement, 2);
    expect(notes(zh.head).map((n) => n.textContent)).toEqual(["2 个请求被网络策略拦下"]);
  });

  it("adds nothing for a cell the proxy refused nothing for", () => {
    const { card: node, head } = card("c1");
    for (const count of [undefined, null, 0, -1, "x"]) markEgressBlocked(node as unknown as HTMLElement, count);
    expect(notes(head)).toEqual([]);
    expect(node.dataset.egressBlocked).toBeUndefined();
  });

  it("marks the finished cell's own card from notebook_cell_finished", async () => {
    await setLang("en");
    const first = card("cell-a");
    const second = card("cell-b");
    host.appendChild(first.card);
    host.appendChild(second.card);
    settleLiveCellCard({
      type: "notebook_cell_finished",
      producing_cell_id: "cell-b",
      status: "error",
      error: "ProxyError: Tunnel connection failed: 403",
      egress_blocked: 2,
    });
    expect(notes(second.head).map((n) => n.textContent)).toEqual(["2 requests blocked by network policy"]);
    expect(second.card.dataset.state).toBe("failed");
    expect(notes(first.head)).toEqual([]);
    settleLiveCellCard({ type: "notebook_cell_finished", producing_cell_id: "cell-a", status: "ok" });
    expect(first.card.dataset.state).toBe("ok");
    expect(notes(first.head)).toEqual([]);
  });
});
