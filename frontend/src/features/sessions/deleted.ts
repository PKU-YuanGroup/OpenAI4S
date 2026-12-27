/**
 * The session on screen was deleted in another tab or window (SYNC-17).
 *
 * The `session_status` `deleted` directory event reached every sidebar, which
 * dropped the row, but the tab showing that session kept it open: a usable
 * composer, the old title, no notice. A message sent from there was accepted
 * and ran as an orphan turn. The server now refuses it (404); this leaves the
 * session as soon as the event says it is gone.
 */

import { LANG } from "../../i18n/runtime";
import { currentId, project, sessions } from "../../stores/session";
import { teamUser } from "../chrome/team-identity";
import { hintThroughReread } from "./chrome";

const COPY: Record<"en" | "zh", string> = {
  en: "This session was deleted in another window or tab. Nothing more can be sent to it; anything you typed is still in the message box.",
  zh: "该会话已在另一个窗口或标签页中删除，无法再向它发送消息；你输入的内容仍保留在输入框里。",
};

export function sessionDeletedElsewhereText(): string {
  return COPY[LANG === "en" ? "en" : "zh"];
}

/**
 * Deletions this tab started, of a session or of a project with its sessions,
 * and whether an event has said that it is gone. The tab moves on by itself,
 * and those events -- which can arrive before the DELETE's response -- must not
 * also say it happened somewhere else.
 */
const ownDeletions = new Map<string, boolean>();

export function expectOwnDeletion(id: string): void {
  ownDeletions.set(id, false);
}

/** Its request has failed. True when it is gone all the same: the server sends the event after that. */
export function forgetOwnDeletion(id: string): boolean {
  const gone = ownDeletions.get(id) === true;
  ownDeletions.delete(id);
  return gone;
}

type OpenConversation = (fid: string, pid: string | null, options: { gone: true }) => unknown;

/**
 * Leave a session another tab deleted. Re-opening it lands on the "Session
 * not found" view, at once because nobody has to be asked, which disables the
 * composer without clearing it and offers the way back; the hint says why.
 * `told` is false when the server only does not find it any more.
 */
export async function leaveDeletedSession(fid: string, projectId?: string | null, told = true): Promise<void> {
  const own = [fid, projectId || ""].find((id) => ownDeletions.has(id));
  if (own) ownDeletions.set(own, true);
  if (!fid || own || currentId.value !== fid) return;
  // Out of the list, which the open draws again: the next reading of it is not there yet.
  const rows = sessions.value as Array<{ id?: unknown }>;
  if (Array.isArray(rows) && rows.some((row) => row?.id === fid)) {
    sessions.value = rows.filter((row) => row?.id !== fid);
  }
  const open = (globalThis as Record<string, unknown>).openConversation;
  if (typeof open !== "function") return;
  try {
    await (open as OpenConversation)(fid, projectId || project.value || null, { gone: true });
  } catch {
    /* the notice below is still the one thing worth showing */
  }
  if (currentId.value) return; // another one was opened meanwhile
  // For a member of a team "not found" can also mean that its owner keeps it private now: the view names both.
  if (told || !teamUser.value) hintThroughReread(sessionDeletedElsewhereText, true, null);
}
