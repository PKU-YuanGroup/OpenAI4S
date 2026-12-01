/**
 * G-38: where the person left off in each session.
 *
 * The transcript had one "Latest" button. A per-session read cursor -- the
 * last stored message that was on screen while the page was visible -- is
 * kept in this browser, and reopening a session that grew since says so:
 * "3 new since you were here", with "Jump to where you left off" and "Jump to
 * your last message".
 *
 * The cursor is a convenience in browser storage: every read and write is
 * guarded, a blocked or empty store just shows no banner, and nothing here is
 * sent anywhere. It only moves forward (scrolling back up does not unread),
 * and at most `MAX_CURSORS` sessions are remembered.
 */

import { historyLoad, openedFrameId } from "../../stores/session";
import { _messagesFollow } from "../../stores/ui";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { $ } from "./dom";
import "./read-cursor.css";

const KEY = "os-read-cursors";
export const MAX_CURSORS = 200;
/** A burst of scroll events writes once. */
export const SAVE_DELAY_MS = 400;

const COPY: CopyTable = {
  zh: {
    "read.new": "你上次离开后有 {0} 条新消息",
    "read.jump": "跳到上次读到的位置",
    "read.mine": "跳到我的最后一条消息",
    "read.dismiss": "关闭",
  },
  en: {
    "read.new": "{0} new since you were here",
    "read.jump": "Jump to where you left off",
    "read.mine": "Jump to your last message",
    "read.dismiss": "Dismiss",
  },
};

export const readT = copyLookup(COPY);

type Entry = { id: string; at: number };

function load(): Record<string, Entry> {
  try {
    const raw = localStorage.getItem(KEY);
    const value = raw ? (JSON.parse(raw) as unknown) : null;
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    const out: Record<string, Entry> = {};
    for (const [fid, entry] of Object.entries(value as Record<string, unknown>)) {
      const row = entry as Partial<Entry> | null;
      if (row && typeof row.id === "string" && row.id && typeof row.at === "number") out[fid] = { id: row.id, at: row.at };
    }
    return out;
  } catch {
    return {};
  }
}

function save(map: Record<string, Entry>): void {
  const kept = Object.entries(map)
    .sort((a, b) => b[1].at - a[1].at)
    .slice(0, MAX_CURSORS);
  try {
    localStorage.setItem(KEY, JSON.stringify(Object.fromEntries(kept)));
  } catch {
    /* blocked or full storage: the cursor lasts for this page only */
  }
}

export function readCursor(fid: string): string | null {
  return load()[fid]?.id || null;
}

export function writeCursor(fid: string, id: string, now = Date.now()): void {
  if (!fid || !id) return;
  const map = load();
  map[fid] = { id, at: now };
  save(map);
}

/** The transcript's stored messages, in order. */
export function messageRows(host: ParentNode | null): HTMLElement[] {
  if (!host || typeof host.querySelectorAll !== "function") return [];
  return Array.from(host.querySelectorAll<HTMLElement>(":scope > .msg[data-message-id]"));
}

/** How many stored messages follow the cursor; null when the cursor's row is not on the page. */
export function newSince(rows: HTMLElement[], cursorId: string | null): { at: number; count: number } | null {
  if (!cursorId) return null;
  const at = rows.findIndex((row) => row.dataset.messageId === cursorId);
  if (at < 0) return null;
  return { at, count: rows.length - 1 - at };
}

/** The last row whose top is above the transcript's visible bottom. */
export function lastSeenRow(rows: HTMLElement[], host: HTMLElement): HTMLElement | null {
  if (typeof host.getBoundingClientRect !== "function") return null;
  const bottom = host.getBoundingClientRect().bottom;
  let seen: HTMLElement | null = null;
  for (const row of rows) {
    if (typeof row.getBoundingClientRect !== "function") continue;
    if (row.getBoundingClientRect().top < bottom) seen = row;
    else break;
  }
  return seen;
}

function pageVisible(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

/** Move the open session's cursor forward to what is on screen now. */
export function noteRead(fid: string | null = openedFrameId.value): void {
  const host = $("#messages");
  if (!fid || !host || !pageVisible()) return;
  const rows = messageRows(host);
  const seen = lastSeenRow(rows, host);
  const id = seen?.dataset.messageId;
  if (!seen || !id) return;
  const stored = readCursor(fid);
  const storedAt = stored ? rows.findIndex((row) => row.dataset.messageId === stored) : -1;
  if (storedAt >= 0 && storedAt >= rows.indexOf(seen)) return;
  writeCursor(fid, id);
}

function scrollToRow(row: HTMLElement | null | undefined): boolean {
  if (!row || typeof row.scrollIntoView !== "function") return false;
  // A following transcript would snap straight back to the bottom.
  _messagesFollow.value = false;
  row.scrollIntoView({ block: "start" });
  return true;
}

/** The person's own last message in the transcript. */
export function lastOwnMessage(host: ParentNode | null): HTMLElement | null {
  if (!host || typeof host.querySelectorAll !== "function") return null;
  const mine = host.querySelectorAll<HTMLElement>(":scope > .msg.user");
  return mine.length ? mine[mine.length - 1]! : null;
}

function hideBanner(): void {
  const bar = $("#read-cursor");
  if (!bar) return;
  bar.classList.add("hidden");
  bar.innerHTML = "";
}

function button(label: string, onClick: () => void, cls = "outline-btn small"): HTMLButtonElement {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = cls;
  btn.textContent = label;
  btn.onclick = onClick;
  return btn;
}

/** Paint "N new" with its two jumps when the session grew since the cursor; hide it otherwise. */
export function showReadBanner(fid: string): number {
  const host = $("#messages");
  const bar = $("#read-cursor");
  if (!host || !bar) return 0;
  const rows = messageRows(host);
  const since = newSince(rows, readCursor(fid));
  if (!since || since.count <= 0) {
    hideBanner();
    return 0;
  }
  bar.innerHTML = "";
  const text = document.createElement("span");
  text.className = "read-cursor-text";
  text.textContent = readT("read.new", since.count);
  bar.appendChild(text);
  const firstUnread = rows[since.at + 1];
  bar.appendChild(
    button(readT("read.jump"), () => {
      scrollToRow(firstUnread);
      hideBanner();
    }),
  );
  if (lastOwnMessage(host)) {
    bar.appendChild(
      button(readT("read.mine"), () => {
        scrollToRow(lastOwnMessage(host));
        hideBanner();
      }),
    );
  }
  const close = button("×", hideBanner, "icon-ghost read-cursor-close");
  close.setAttribute("aria-label", readT("read.dismiss"));
  close.title = readT("read.dismiss");
  bar.appendChild(close);
  bar.classList.remove("hidden");
  return since.count;
}

let bound = false;
let shownGeneration = -1;
let saveTimer: ReturnType<typeof setTimeout> | null = null;

function scheduleSave(): void {
  if (saveTimer) clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    saveTimer = null;
    noteRead();
  }, SAVE_DELAY_MS);
}

/**
 * Once per workbench: when a session's history has loaded, say what is new
 * since its cursor, then follow the reading. Scrolls are coalesced; leaving
 * the page or the session writes at once.
 */
export function bindReadCursor(): void {
  if (bound || typeof document === "undefined") return;
  bound = true;
  historyLoad.subscribe((state) => {
    if (!state || state.generation === shownGeneration) return;
    if (state.status !== "loaded" && !(state.status === "partial" && state.messagesLoaded)) {
      if (state.status === "loading") hideBanner();
      return;
    }
    shownGeneration = state.generation;
    showReadBanner(state.fid);
    // The open view (usually the end) counts as read once it has painted.
    setTimeout(() => noteRead(state.fid), SAVE_DELAY_MS);
  });
  const host = $("#messages");
  if (host && typeof host.addEventListener === "function") {
    host.addEventListener("scroll", scheduleSave, { passive: true });
  }
  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") scheduleSave();
    });
  }
}
