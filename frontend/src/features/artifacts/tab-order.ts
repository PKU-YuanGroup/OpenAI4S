/**
 * G-113: the dock's file tabs can be put in the reader's order.
 *
 * Several files could be open side by side, always in the order they were
 * opened. A file tab now moves by dragging it onto another, or with
 * Ctrl+Shift+← / → (on the focused tab, or anywhere while it is the active
 * tab and focus is not in a text field). The fixed tabs (Notebook, Lab,
 * Timeline, the feature panes, Compute, Files) keep their places at the
 * left; only file tabs reorder, among themselves. File tabs are focusable
 * and open on Enter or Space.
 */

import { openTabs, activeTab } from "../../stores/ui";
import { artifactTabKey } from "./cache";
import type { ArtifactRow } from "./types";
import "./tab-order.css";

/** The drag payload type, so a dropped file or link is never taken for a tab. */
export const TAB_DRAG_TYPE = "application/x-openai4s-dock-tab";

/** The list with the tab `key` moved `delta` places (clamped); null when it cannot move. */
export function moveTab(tabs: readonly ArtifactRow[], key: string, delta: number): ArtifactRow[] | null {
  const from = tabs.findIndex((tab) => !!tab && artifactTabKey(tab) === key);
  if (from < 0 || !delta) return null;
  const to = Math.max(0, Math.min(tabs.length - 1, from + delta));
  if (to === from) return null;
  const next = tabs.slice();
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved!);
  return next;
}

/** The list with tab `fromKey` placed before (or after) tab `toKey`; null for no change. */
export function moveTabTo(
  tabs: readonly ArtifactRow[],
  fromKey: string,
  toKey: string,
  after: boolean,
): ArtifactRow[] | null {
  if (fromKey === toKey) return null;
  const from = tabs.findIndex((tab) => !!tab && artifactTabKey(tab) === fromKey);
  if (from < 0 || !tabs.some((tab) => !!tab && artifactTabKey(tab) === toKey)) return null;
  const next = tabs.slice();
  const [moved] = next.splice(from, 1);
  const target = next.findIndex((tab) => !!tab && artifactTabKey(tab) === toKey);
  next.splice(after ? target + 1 : target, 0, moved!);
  return next.every((tab, i) => tab === tabs[i]) ? null : next;
}

type KeyLike = Pick<KeyboardEvent, "key" | "ctrlKey" | "shiftKey" | "altKey" | "metaKey">;

/** -1 / +1 for Ctrl+Shift+← / →, else 0. */
export function reorderDelta(event: KeyLike): number {
  if (!event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey) return 0;
  return event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
}

/** Whether a key press belongs to a text field rather than to the page. */
function inTextField(target: unknown): boolean {
  const node = target as { tagName?: unknown; isContentEditable?: unknown } | null;
  if (!node || typeof node !== "object") return false;
  if (node.isContentEditable === true) return true;
  const tag = String(node.tagName || "").toUpperCase();
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}

/** Repaint the strip; injected by `ui.ts`, which owns it. */
let repaint: () => void = () => undefined;

export function setTabStripRepaint(fn: () => void): void {
  repaint = fn;
}

function focusTab(key: string): void {
  if (typeof document === "undefined") return;
  const bar = document.getElementById("dock-tabs");
  const tabs = bar ? (Array.from(bar.querySelectorAll(".dock-tab[data-tab-key]")) as HTMLElement[]) : [];
  tabs.find((tab) => tab.dataset.tabKey === key)?.focus?.();
}

/** Apply a new order, repaint the strip and keep focus on the moved tab. */
function commit(next: ArtifactRow[] | null, key: string, refocus: boolean): boolean {
  if (!next) return false;
  openTabs.value = next;
  repaint();
  if (refocus) focusTab(key);
  return true;
}

/** Move the tab `key` by `delta`; true when it moved. */
export function shiftTab(key: string, delta: number, refocus = true): boolean {
  return commit(moveTab((openTabs.value as ArtifactRow[]) || [], key, delta), key, refocus);
}

/**
 * A file tab's keyboard and drag behaviour: Enter/Space opens it,
 * Ctrl+Shift+←/→ moves it, and it can be dragged onto another file tab.
 */
export function bindFileTab(tab: HTMLElement, a: ArtifactRow, open: () => void): void {
  const key = artifactTabKey(a);
  if (tab.dataset) tab.dataset.tabKey = key;
  if (typeof tab.setAttribute === "function") {
    tab.setAttribute("tabindex", "0");
    // The strip's fixed tabs are buttons; a file tab reads the same way.
    tab.setAttribute("role", "button");
    tab.setAttribute("aria-keyshortcuts", "Control+Shift+ArrowLeft Control+Shift+ArrowRight");
    tab.setAttribute("draggable", "true");
  }
  tab.onkeydown = (event: KeyboardEvent) => {
    const delta = reorderDelta(event);
    if (delta) {
      event.preventDefault();
      event.stopPropagation();
      shiftTab(key, delta);
      return;
    }
    if (event.target === tab && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      open();
    }
  };
  tab.ondragstart = (event: DragEvent) => {
    if (!event.dataTransfer) return;
    event.dataTransfer.setData(TAB_DRAG_TYPE, key);
    event.dataTransfer.effectAllowed = "move";
    tab.classList.add("dragging");
  };
  tab.ondragend = () => {
    tab.classList.remove("dragging", "drop-before", "drop-after");
  };
  const after = (event: DragEvent): boolean => {
    const box = typeof tab.getBoundingClientRect === "function" ? tab.getBoundingClientRect() : null;
    return !!box && event.clientX > box.left + box.width / 2;
  };
  tab.ondragover = (event: DragEvent) => {
    if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes(TAB_DRAG_TYPE)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    const late = after(event);
    tab.classList.toggle("drop-after", late);
    tab.classList.toggle("drop-before", !late);
  };
  tab.ondragleave = () => {
    tab.classList.remove("drop-before", "drop-after");
  };
  tab.ondrop = (event: DragEvent) => {
    tab.classList.remove("drop-before", "drop-after");
    const from = event.dataTransfer ? event.dataTransfer.getData(TAB_DRAG_TYPE) : "";
    if (!from) return;
    event.preventDefault();
    commit(moveTabTo((openTabs.value as ArtifactRow[]) || [], from, key, after(event)), from, false);
  };
}

/**
 * The page-wide Ctrl+Shift+←/→: moves the active file tab while focus is not
 * in a text field (where the same keys select words). Idempotent.
 */
let shortcutBound = false;

export function onReorderShortcut(event: KeyboardEvent): boolean {
  const delta = reorderDelta(event);
  if (!delta || event.defaultPrevented || inTextField(event.target)) return false;
  const key = String(activeTab.value || "");
  const tabs = (openTabs.value as ArtifactRow[]) || [];
  if (!tabs.some((tab) => !!tab && artifactTabKey(tab) === key)) return false;
  event.preventDefault();
  shiftTab(key, delta, false);
  return true;
}

export function bindTabReorderShortcut(root: Pick<Document, "addEventListener">): void {
  if (shortcutBound) return;
  shortcutBound = true;
  root.addEventListener("keydown", (event) => {
    onReorderShortcut(event as KeyboardEvent);
  });
}
