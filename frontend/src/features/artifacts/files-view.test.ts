import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./thumbs", () => ({
  tileThumbBig: () => new FakeNode("div", "a-thumb"),
  pruneThumbReads: () => undefined,
  tileThumb: () => new FakeNode("div", "thumb"),
}));

import { filesScope } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { groupBySession, paintSessionGroups, resetFilesViewState, sessionGroupMeta, type CardActions } from "./files-view";
import { currentFilesFingerprint } from "./files-index";
import { renderFilesGrid } from "./ui";
import { filesCursorFilter, filesIndexItems, resetFilesIndexState } from "./state";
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
    // Results only in the count; the process file is folded under its group.
    expect(count.textContent).toBe("3");
    // Session scope keeps one grid of cards.
    filesScope.value = "frame";
    renderFilesGrid();
    expect(byClass(list, "files-session")).toHaveLength(0);
  });
});
