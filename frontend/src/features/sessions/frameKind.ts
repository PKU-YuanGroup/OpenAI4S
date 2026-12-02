/**
 * R1-UIC-13: whether a frame is a delegated sub-agent's (a child) or a
 * session of its own (a root).
 *
 * Some views belong to a session, never to one of its sub-frames:
 * `GET /frames/{id}/{branches,context,security,delegations}` answer a child
 * `404 not_a_session_root`. The workbench read all four on every open of a
 * child's page, and the browser logged each 404 as a console error. A frame
 * the session list shows as a root is a root; any other frame is read once
 * (`GET /frames/{id}`, 200 for every frame), and the answer is kept: a
 * frame's parent never changes.
 */

import { sessions } from "../../stores/session";
import { API } from "./api";
import type { SessionLike } from "./paging";

/** The resources only a session's root frame has. */
export const ROOT_ONLY_VIEWS = ["branches", "context", "security", "delegations"] as const;

const kinds = new Map<string, Promise<boolean>>();

/**
 * R1-UIC-6: the session list names root sessions (no `parent_frame_id`); a
 * child never appears there as one.
 */
export function knownRoot(fid: string, rows: unknown): boolean {
  if (!Array.isArray(rows)) return false;
  return (rows as SessionLike[]).some((row) => !!row && row.id === fid && !row.parent_frame_id);
}

async function readKind(fid: string): Promise<boolean> {
  try {
    const response = await fetch(`${API}/frames/${encodeURIComponent(fid)}`);
    if (!response.ok) throw new Error(String(response.status));
    const row = (await response.json()) as { parent_frame_id?: unknown } | null;
    return !!row && typeof row.parent_frame_id === "string" && row.parent_frame_id !== "";
  } catch {
    // Not known: read again next time; until then it is treated as a root.
    kinds.delete(fid);
    return false;
  }
}

/** Whether `fid` is a sub-agent's frame: from the session list, else one read. */
export function isChildFrame(fid: string): Promise<boolean> {
  if (!fid || knownRoot(fid, sessions.peek())) return Promise.resolve(false);
  let kind = kinds.get(fid);
  if (!kind) {
    kind = readKind(fid);
    kinds.set(fid, kind);
  }
  return kind;
}

/**
 * The answer `isChildFrame` has, or is reading, for `fid`, without starting a
 * read: false when nobody asked. The sub-agent watcher (subagent.ts) asks on
 * every open of a frame the session list does not show as a root, before the
 * open reads the workbench.
 */
export function childFrameIfAsked(fid: string): Promise<boolean> {
  if (!fid || knownRoot(fid, sessions.peek())) return Promise.resolve(false);
  return kinds.get(fid) || Promise.resolve(false);
}
