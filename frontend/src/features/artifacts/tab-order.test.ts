import { beforeEach, describe, expect, it, vi } from "vitest";
import { activeTab, openTabs } from "../../stores/ui";
import { resetStoreFields } from "../../stores/signal-field";
import { artifactTabKey } from "./cache";
import {
  bindFileTab,
  moveTab,
  moveTabTo,
  onReorderShortcut,
  reorderDelta,
  setTabStripRepaint,
  TAB_DRAG_TYPE,
} from "./tab-order";
import type { ArtifactRow } from "./types";

const A: ArtifactRow = { id: "a", filename: "a.csv" };
const B: ArtifactRow = { id: "b", filename: "b.png" };
const C: ArtifactRow = { id: "c", filename: "c.md", version_id: "v-1", _exactVersion: true };
const keys = (tabs: readonly ArtifactRow[] | null) => (tabs || []).map((t) => artifactTabKey(t));

class Tab {
  dataset: Record<string, string> = {};
  attrs: Record<string, string> = {};
  classes = new Set<string>();
  onkeydown: ((event: unknown) => void) | null = null;
  ondragstart: ((event: unknown) => void) | null = null;
  ondragover: ((event: unknown) => void) | null = null;
  ondrop: ((event: unknown) => void) | null = null;
  ondragend: (() => void) | null = null;
  ondragleave: (() => void) | null = null;
  setAttribute(name: string, value: string) { this.attrs[name] = value; }
  get classList() {
    const set = this.classes;
    return {
      add: (...names: string[]) => names.forEach((n) => set.add(n)),
      remove: (...names: string[]) => names.forEach((n) => set.delete(n)),
      toggle: (name: string, on: boolean) => (on ? set.add(name) : set.delete(name)),
    };
  }
  getBoundingClientRect() { return { left: 100, width: 100 }; }
}

function key(k: string, mods: Partial<KeyboardEvent> = {}, target: unknown = null) {
  return {
    key: k, ctrlKey: false, shiftKey: false, altKey: false, metaKey: false,
    defaultPrevented: false, target, preventDefault: vi.fn(), stopPropagation: vi.fn(), ...mods,
  } as unknown as KeyboardEvent;
}

function transfer() {
  const data = new Map<string, string>();
  return {
    data,
    get types() { return [...data.keys()]; },
    setData: (t: string, v: string) => data.set(t, v),
    getData: (t: string) => data.get(t) || "",
    effectAllowed: "", dropEffect: "",
  };
}

beforeEach(() => {
  resetStoreFields();
  openTabs.value = [A, B, C];
  setTabStripRepaint(() => undefined);
});

describe("G-113 reordering file tabs", () => {
  it("moves a tab by one place, clamped at either end", () => {
    expect(keys(moveTab([A, B, C], artifactTabKey(A), 1))).toEqual(keys([B, A, C]));
    expect(keys(moveTab([A, B, C], artifactTabKey(C), -1))).toEqual(keys([A, C, B]));
    expect(moveTab([A, B, C], artifactTabKey(A), -1)).toBeNull();
    expect(moveTab([A, B, C], artifactTabKey(C), 1)).toBeNull();
    expect(moveTab([A, B, C], "missing", 1)).toBeNull();
  });

  it("drops a tab before or after another", () => {
    expect(keys(moveTabTo([A, B, C], artifactTabKey(C), artifactTabKey(A), false))).toEqual(keys([C, A, B]));
    expect(keys(moveTabTo([A, B, C], artifactTabKey(A), artifactTabKey(C), true))).toEqual(keys([B, C, A]));
    // Dropping a tab where it already is changes nothing.
    expect(moveTabTo([A, B, C], artifactTabKey(A), artifactTabKey(B), false)).toBeNull();
    expect(moveTabTo([A, B, C], artifactTabKey(A), artifactTabKey(A), true)).toBeNull();
  });

  it("knows the shortcut: Ctrl+Shift+← / → and nothing else", () => {
    expect(reorderDelta(key("ArrowLeft", { ctrlKey: true, shiftKey: true }))).toBe(-1);
    expect(reorderDelta(key("ArrowRight", { ctrlKey: true, shiftKey: true }))).toBe(1);
    expect(reorderDelta(key("ArrowRight", { ctrlKey: true }))).toBe(0);
    expect(reorderDelta(key("ArrowRight", { ctrlKey: true, shiftKey: true, altKey: true }))).toBe(0);
    expect(reorderDelta(key("ArrowUp", { ctrlKey: true, shiftKey: true }))).toBe(0);
  });

  it("moves the focused tab with the shortcut and opens it on Enter", () => {
    const repaint = vi.fn();
    setTabStripRepaint(repaint);
    const tab = new Tab();
    const open = vi.fn();
    bindFileTab(tab as unknown as HTMLElement, B, open);
    expect(tab.attrs.tabindex).toBe("0");
    expect(tab.attrs.draggable).toBe("true");
    expect(tab.dataset.tabKey).toBe(artifactTabKey(B));
    tab.onkeydown?.(key("ArrowRight", { ctrlKey: true, shiftKey: true }, tab));
    expect(keys(openTabs.value as ArtifactRow[])).toEqual(keys([A, C, B]));
    expect(repaint).toHaveBeenCalledTimes(1);
    tab.onkeydown?.(key("Enter", {}, tab));
    expect(open).toHaveBeenCalledTimes(1);
  });

  it("moves a tab dropped onto another", () => {
    const from = new Tab();
    const onto = new Tab();
    bindFileTab(from as unknown as HTMLElement, C, () => undefined);
    bindFileTab(onto as unknown as HTMLElement, A, () => undefined);
    const dt = transfer();
    from.ondragstart?.({ dataTransfer: dt });
    expect(dt.getData(TAB_DRAG_TYPE)).toBe(artifactTabKey(C));
    const over = { dataTransfer: dt, clientX: 110, preventDefault: vi.fn() };
    onto.ondragover?.(over);
    expect(over.preventDefault).toHaveBeenCalled();
    expect(onto.classes.has("drop-before")).toBe(true);
    onto.ondrop?.({ dataTransfer: dt, clientX: 110, preventDefault: vi.fn() });
    expect(keys(openTabs.value as ArtifactRow[])).toEqual(keys([C, A, B]));
    // A file dragged in from the desktop is not a tab.
    const outside = { dataTransfer: { types: ["Files"], getData: () => "" }, clientX: 110, preventDefault: vi.fn() };
    onto.ondragover?.(outside);
    expect(outside.preventDefault).not.toHaveBeenCalled();
  });

  it("moves the active file tab from anywhere outside a text field", () => {
    activeTab.value = artifactTabKey(A);
    expect(onReorderShortcut(key("ArrowRight", { ctrlKey: true, shiftKey: true }, { tagName: "DIV" }))).toBe(true);
    expect(keys(openTabs.value as ArtifactRow[])).toEqual(keys([B, A, C]));
    // In a text field the keys select words instead.
    expect(onReorderShortcut(key("ArrowRight", { ctrlKey: true, shiftKey: true }, { tagName: "TEXTAREA" }))).toBe(false);
    expect(onReorderShortcut(key("ArrowRight", { ctrlKey: true, shiftKey: true }, { isContentEditable: true }))).toBe(false);
    // The fixed tabs do not move.
    activeTab.value = "notebook";
    expect(onReorderShortcut(key("ArrowLeft", { ctrlKey: true, shiftKey: true }, { tagName: "DIV" }))).toBe(false);
  });
});
