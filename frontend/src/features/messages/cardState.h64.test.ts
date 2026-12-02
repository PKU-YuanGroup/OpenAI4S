/**
 * H-64: a Cell whose requests the kernel egress proxy refused says how many on
 * its chat card. `notebook_cell_finished` carries `egress_blocked` (present
 * only when the proxy refused something); the card head gets one note in the
 * UI language. A reopened session draws the same note from the Cell's
 * execution-log entry, which stores the count (null when nothing was refused).
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { markEgressBlocked, settleLiveCellCard } from "./cardState";
import { renderStoredCell } from "./cellCard";
import { applyCellNote } from "./cellNote";

type Fake = {
  className: string;
  textContent: string;
  title: string;
  dataset: Record<string, string>;
  attributes: Record<string, string>;
  innerHTML: string;
  children: Fake[];
  parentElement: Fake | null;
  classList: { add(name: string): void; remove(name: string): void; contains(name: string): boolean };
  readonly nextSibling: Fake | null;
  setAttribute(name: string, value: string): void;
  appendData(text: string): void;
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
    attributes: {},
    innerHTML: "",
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
    setAttribute(name, value) {
      node.attributes[name] = value;
    },
    appendData(text) {
      node.textContent += text;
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
    createTextNode: () => fake("#text"),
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

  it("keeps the blocked-request note when the cell's stderr count is folded into the card", async () => {
    await setLang("en");
    // A refused request usually warns on stderr too (urllib3's retry lines):
    // the G-57 stderr count and this note are two notes on one head.
    const all = (head: Fake) => head.children.filter((c) => c.className.includes("a-note")).map((c) => c.textContent);
    const blockedFirst = card("c1");
    markEgressBlocked(blockedFirst.card as unknown as HTMLElement, 2);
    applyCellNote(blockedFirst.card as unknown as HTMLElement, { lines: 3, chars: null, stderr: 4 });
    expect(all(blockedFirst.head)).toEqual(["4 stderr lines", "2 requests blocked by network policy"]);
    expect(notes(blockedFirst.head).map((n) => n.textContent)).toEqual(["2 requests blocked by network policy"]);
    // The other order, and a second note for the same cell repaints its own span.
    const noteFirst = card("c2");
    applyCellNote(noteFirst.card as unknown as HTMLElement, { lines: 3, chars: null, stderr: 1 });
    markEgressBlocked(noteFirst.card as unknown as HTMLElement, 1);
    applyCellNote(noteFirst.card as unknown as HTMLElement, { lines: 3, chars: null, stderr: 5 });
    expect(all(noteFirst.head).sort()).toEqual(["1 request blocked by network policy", "5 stderr lines"]);
  });

  it("draws the same note on a reopened card from the stored execution-log row", async () => {
    await setLang("en");
    // One entry of GET /frames/{fid}/execution-log, as a reopen paints it.
    const row = {
      producing_cell_id: "cell-b",
      cell_index: 2,
      origin: "agent",
      title: "Fetch the table",
      source: "fetch()",
      stdout: "",
      error: "ProxyError: Tunnel connection failed: 403",
      status: "error",
      started_at: 1_000,
      finished_at: 1_500,
      egress_blocked: 2,
    };
    const stored = renderStoredCell(row, host as unknown as ParentNode) as unknown as Fake;
    const head = stored.querySelector(".a-head") as Fake;
    expect(notes(head).map((n) => n.textContent)).toEqual(["2 requests blocked by network policy"]);
    // After the line count, before the H-30 digest (here the exception).
    expect(head.children.map((c) => c.className)).toEqual([
      "ic",
      "lbl",
      "meta",
      "a-note a-egress",
      "a-digest",
      "chev-t",
    ]);
    expect(stored.dataset.state).toBe("failed");
    // The live card for the same Cell says the same line.
    const live = card("cell-live");
    host.appendChild(live.card);
    settleLiveCellCard({
      type: "notebook_cell_finished",
      producing_cell_id: "cell-live",
      status: "error",
      egress_blocked: 2,
    });
    expect(notes(live.head).map((n) => n.textContent)).toEqual(notes(head).map((n) => n.textContent));
    // A stored row the proxy refused nothing for has no note.
    const clean = renderStoredCell(
      { ...row, producing_cell_id: "cell-c", status: "ok", error: "", egress_blocked: null },
      host as unknown as ParentNode,
    ) as unknown as Fake;
    expect(notes(clean.querySelector(".a-head") as Fake)).toEqual([]);
    expect(clean.dataset.egressBlocked).toBeUndefined();
  });

  it("takes a line of its own under the title on a phone, so the title is not squeezed out", () => {
    // At 375px the sentence sat beside the title and left it one letter wide.
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "messages.css"), "utf8").replace(/\s+/g, " ");
    const at = css.lastIndexOf("@media (max-width: 560px) { .activity .a-head:has(> .a-egress)");
    expect(at).toBeGreaterThan(-1);
    const phone = css.slice(at, css.indexOf("} }", at) + 3);
    expect(phone).toContain("flex-wrap: wrap");
    const note = phone.slice(phone.indexOf(".activity .a-head .a-egress {"));
    const rule = note.slice(0, note.indexOf("}"));
    // A whole line, after the chevron (`order: 1` in style.css) and, coming
    // earlier in the head, above the H-30 digest (also `order: 2`).
    expect(rule).toContain("order: 2");
    expect(rule).toContain("flex: 0 1 100%");
    // A sentence wraps; the count notes it shares `.a-note` with do not.
    expect(rule).toContain("white-space: normal");
    expect(phone).toContain(".activity .a-head .a-egress::before { content: none; }");
    // It overrides `.a-note` (same specificity), so it has to come later.
    expect(at).toBeGreaterThan(css.indexOf(".activity .a-head .a-note {"));
    expect(css.indexOf(".activity .a-head .a-note {")).toBeGreaterThan(-1);
  });
});
