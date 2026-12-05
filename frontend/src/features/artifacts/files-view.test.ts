import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./thumbs", () => ({
  tileThumbBig: vi.fn(() => new FakeNode("div", "a-thumb")),
  pruneThumbReads: () => undefined,
  tileThumb: () => new FakeNode("div", "thumb"),
}));

import { filesScope } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import {
  groupBySession,
  paintCards,
  paintSessionGroups,
  resetFilesViewState,
  sessionGroupMeta,
  type CardActions,
} from "./files-view";
import { currentFilesFingerprint } from "./files-index";
import { renderFilesGrid } from "./ui";
import { filesCursorFilter, filesIndexItems, filesView, resetFilesIndexState, setFilesView } from "./state";
import { tileThumbBig } from "./thumbs";
import type { ArtifactRow } from "./types";

class FakeNode {
  children: FakeNode[] = [];
  className: string;
  textContent = "";
  title = "";
  open = false;
  id = "";
  dataset: Record<string, string> = {};
  attrs: Record<string, string> = {};
  onclick: ((event?: unknown) => void) | null = null;
  onkeydown: ((event: unknown) => void) | null = null;
  ontoggle: (() => void) | null = null;
  constructor(readonly tagName = "div", cls = "") {
    this.className = cls;
  }
  set innerHTML(_value: string) {
    this.children = [];
  }
  get innerHTML(): string {
    return "";
  }
  appendChild(child: FakeNode): FakeNode {
    this.children.push(child);
    return child;
  }
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
  getAttribute(name: string): string | null {
    return this.attrs[name] ?? null;
  }
}

const walk = (node: FakeNode): FakeNode[] => [node, ...node.children.flatMap(walk)];
const byClass = (root: FakeNode, cls: string) => walk(root).filter((n) => n.className.split(" ").includes(cls));

const at = (minute: number) => new Date(Date.UTC(2026, 10, 30, 9, minute)).toISOString();
const rows: ArtifactRow[] = [
  { id: "a1", filename: "fig.png", root_frame_id: "f-b", created_at: at(50), content_type: "image/png" },
  { id: "a2", filename: "table.csv", root_frame_id: "f-a", created_at: at(40) },
  { id: "a3", filename: "notes.md", root_frame_id: "f-b", created_at: at(30) },
  { id: "a4", filename: "run.log", root_frame_id: "f-a", created_at: at(10), role: "process" },
];

const actions: CardActions = {
  open: vi.fn(),
  unhide: vi.fn(),
  sessionName: (fid) => (fid === "f-a" ? "Session A" : fid === "f-b" ? "Session B" : "?"),
};

beforeEach(() => {
  resetStoreFields();
  resetFilesIndexState();
  resetFilesViewState();
  vi.stubGlobal("document", {
    createElement: (tag: string) => new FakeNode(tag),
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("G-111 project Files grouped by session", () => {
  it("groups rows by session in the listing's order, with the newest time", () => {
    const groups = groupBySession(rows);
    expect(groups.map((g) => g.frameId)).toEqual(["f-b", "f-a"]);
    expect(groups[0]!.rows.map((r) => r.id)).toEqual(["a1", "a3"]);
    expect(groups[1]!.newest).toBe(Date.parse(at(40)));
    expect(sessionGroupMeta(groups[0]!)).toMatch(/^2 files · /);
    expect(sessionGroupMeta({ frameId: "x", rows: [rows[0]!], newest: null })).toBe("1 file");
  });

  it("paints one open, collapsible group per session, headed by its name and count", () => {
    const list = new FakeNode("div");
    paintSessionGroups(list as unknown as HTMLElement, rows, actions);
    const groups = byClass(list, "files-session");
    expect(groups.map((g) => g.tagName)).toEqual(["details", "details"]);
    expect(groups.map((g) => g.open)).toEqual([true, true]);
    expect(byClass(list, "files-session-name").map((n) => n.textContent)).toEqual(["Session B", "Session A"]);
    expect(byClass(groups[1]!, "files-session-meta")[0]!.textContent).toMatch(/^2 files · /);
    // Every card stays in the list; no card repeats "from session X" any more.
    expect(byClass(list, "art").map((n) => n.dataset.artifactId).sort()).toEqual(["a1", "a2", "a3", "a4"]);
    expect(byClass(list, "a-src")).toHaveLength(0);
    // A session's process files fold under its own results.
    expect(byClass(groups[1]!, "files-process")).toHaveLength(1);
    expect(byClass(groups[0]!, "files-process")).toHaveLength(0);
  });

  it("keeps the reader's choice to fold a group across repaints", () => {
    const first = new FakeNode("div");
    paintSessionGroups(first as unknown as HTMLElement, rows, actions);
    const group = byClass(first, "files-session")[1]!;
    group.open = false;
    group.ontoggle?.();
    const again = new FakeNode("div");
    paintSessionGroups(again as unknown as HTMLElement, rows, actions);
    expect(byClass(again, "files-session").map((g) => g.open)).toEqual([true, false]);
  });

  it("is what the Files panel paints in project scope", () => {
    const list = new FakeNode("div");
    const count = new FakeNode("span");
    vi.stubGlobal("document", {
      createElement: (tag: string) => new FakeNode(tag),
      getElementById: (id: string) => (id === "results-list" ? list : id === "results-count" ? count : null),
    });
    filesScope.value = "project";
    filesIndexItems.value = rows;
    filesCursorFilter.value = currentFilesFingerprint();
    renderFilesGrid();
    const groups = byClass(list, "files-session");
    expect(groups).toHaveLength(2);
    // H-27: every listed file in the count (as the session strip and the
    // answer total do); the process file is still folded under its group.
    expect(count.textContent).toBe("4");
    // Session scope keeps one grid of cards.
    filesScope.value = "frame";
    renderFilesGrid();
    expect(byClass(list, "files-session")).toHaveLength(0);
  });
});

describe("G-112 a list view beside the grid", () => {
  it("lays files out as compact rows that keep the cards' identity and read no thumbnail", () => {
    vi.mocked(tileThumbBig).mockClear();
    const host = new FakeNode("div");
    paintCards(host as unknown as HTMLElement, rows, "frame", actions, "list");
    expect(tileThumbBig).not.toHaveBeenCalled();
    const boxes = byClass(host, "files-rows");
    // Results, then the process files folded in their own rows.
    expect(boxes).toHaveLength(2);
    expect(byClass(boxes[0]!, "art-row").map((n) => n.dataset.artifactId)).toEqual(["a1", "a2", "a3"]);
    expect(byClass(host, "files-process")).toHaveLength(1);
    const row = byClass(boxes[0]!, "art-row")[1]!;
    expect(row.className.split(" ")).toContain("art");
    expect(byClass(row, "a-name")[0]!.textContent).toBe("table.csv");
    expect(byClass(row, "a-meta")[0]!.textContent).toMatch(/^Tables · /);
    expect(byClass(row, "ar-when")).toHaveLength(1);
  });

  it("opens a row or card on Enter or Space, as on a click", () => {
    const open = vi.fn();
    const host = new FakeNode("div");
    paintCards(host as unknown as HTMLElement, [rows[1]!], "k", { ...actions, open }, "list");
    const row = byClass(host, "art-row")[0]!;
    expect(row.attrs.tabindex).toBe("0");
    const key = (k: string) => ({ key: k, target: row, preventDefault: vi.fn() });
    row.onkeydown?.(key("Enter"));
    row.onkeydown?.(key(" "));
    row.onkeydown?.(key("a"));
    expect(open).toHaveBeenCalledTimes(2);
    row.onclick?.();
    expect(open).toHaveBeenCalledTimes(3);
    // The grid's cards are reachable the same way.
    const grid = new FakeNode("div");
    paintCards(grid as unknown as HTMLElement, [rows[1]!], "k", { ...actions, open }, "grid");
    expect(byClass(grid, "art")[0]!.attrs.tabindex).toBe("0");
  });

  it("groups by session in the list layout too", () => {
    const list = new FakeNode("div");
    paintSessionGroups(list as unknown as HTMLElement, rows, actions, "list");
    const groups = byClass(list, "files-session");
    expect(groups).toHaveLength(2);
    expect(byClass(groups[0]!, "art-row").map((n) => n.dataset.artifactId)).toEqual(["a1", "a3"]);
  });

  it("remembers the reader's choice when the browser allows it, and survives when it does not", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
    });
    setFilesView("list");
    expect(filesView.value).toBe("list");
    expect([...store.values()]).toEqual(["list"]);
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new Error("blocked"); },
      setItem: () => { throw new Error("blocked"); },
    });
    setFilesView("grid");
    expect(filesView.value).toBe("grid");
  });
});
