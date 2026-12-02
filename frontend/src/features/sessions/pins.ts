/**
 * G-37: pinned sessions, in their own group at the top of the sidebar.
 *
 * Pins are the person's, kept by the daemon (`GET /session-pins`,
 * `PUT|DELETE /session-pins/{fid}`), so they follow them to another browser.
 * The group lists pinned sessions of every project; a pinned session of the
 * open project shows its live sidebar row (running, waiting) and appears only
 * there, not again under its date or folder.
 */

import { signal } from "@preact/signals";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { api } from "./api";
import type { SessionLike } from "./paging";

const COPY: CopyTable = {
  zh: {
    "pins.group": "已置顶",
    "pins.pin": "置顶",
    "pins.unpin": "取消置顶",
    "pins.pinDesc": "显示在侧栏顶部，所有项目都可见",
  },
  en: {
    "pins.group": "Pinned",
    "pins.pin": "Pin",
    "pins.unpin": "Unpin",
    "pins.pinDesc": "Kept at the top of the sidebar, in every project",
  },
};

export const pinsT = copyLookup(COPY);

/** The pinned sessions the daemon last listed, newest pin first. */
export const pinnedRows = signal<SessionLike[]>([]);

function rowsOf(body: unknown): SessionLike[] {
  const list = body && typeof body === "object" ? (body as { pinned?: unknown }).pinned : null;
  return Array.isArray(list) ? (list as SessionLike[]).filter((row) => row && typeof row.id === "string") : [];
}

export function isPinned(fid: string | null | undefined): boolean {
  return !!fid && pinnedRows.value.some((row) => row.id === fid);
}

/** Read the pins; a failed read keeps the ones on screen. */
export async function loadPins(): Promise<SessionLike[]> {
  try {
    pinnedRows.value = rowsOf(await api("/session-pins"));
  } catch {
    /* an older daemon or a failed read: the sidebar just has no pinned group */
  }
  return pinnedRows.value;
}

/** Pin or unpin, then take the daemon's list as the truth. */
export async function setPinned(fid: string, pinned: boolean): Promise<void> {
  const body = await api(`/session-pins/${encodeURIComponent(fid)}`, { method: pinned ? "PUT" : "DELETE" });
  pinnedRows.value = rowsOf(body);
}

/**
 * The pinned group's rows: the open project's own (live) row where the
 * sidebar has one, the daemon's row otherwise; in pin order.
 */
export function pinnedForSidebar(own: SessionLike[]): SessionLike[] {
  const live = new Map(own.filter((row) => row.id).map((row) => [row.id as string, row]));
  return pinnedRows.value.map((row) => live.get(row.id as string) || row);
}
