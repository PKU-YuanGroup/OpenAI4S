/**
 * G-41: the composer's `#` session picker listed bare names, and a session's
 * name is often a whole first prompt. It now groups the rows -- this project
 * first, then the other projects -- and each row says when the session was
 * last active and what state it is in ("Example project · 3m ago · Running").
 *
 * The current project's rows are the sidebar's list (no request). The other
 * projects' come from one `/frames?limit=50` read, kept for a minute; a slow
 * or failed read lists this project alone rather than holding the picker.
 */

import { t } from "../../i18n";
import { projects as projectStore } from "../../stores/session";
import type { AcItem } from "../autocomplete/rank";
import { api } from "./api";
import { dashCopy, displayProjectName, lastTurnOutcome } from "./copy";
import { ago } from "./dom";
import { approvalCopy } from "../messages/approval";
import { filterRootFrames, type SessionLike } from "./paging";

type ProjectRow = { project_id?: string; id?: string; name?: string };

/** How long the other projects' sessions are reused before they are read again. */
export const OTHER_SESSIONS_TTL_MS = 60_000;
/** How long the picker waits for that read before it shows this project alone. */
export const OTHER_SESSIONS_WAIT_MS = 1_500;

let cache: { at: number; rows: SessionLike[] } | null = null;
let inFlight: Promise<SessionLike[]> | null = null;

/** Tests: forget the cached read. */
export function resetPickerSessions(): void {
  cache = null;
  inFlight = null;
}

function readOthers(now: number): Promise<SessionLike[]> {
  if (cache && now - cache.at < OTHER_SESSIONS_TTL_MS) return Promise.resolve(cache.rows);
  if (inFlight) return inFlight;
  inFlight = api("/frames?limit=50")
    .then((page) => {
      const frames = page && typeof page === "object" ? (page as { frames?: unknown }).frames : null;
      const rows = Array.isArray(frames) ? filterRootFrames(frames as SessionLike[]) : [];
      cache = { at: Date.now(), rows };
      return rows;
    })
    .catch(() => [] as SessionLike[])
    .finally(() => {
      inFlight = null;
    });
  return inFlight;
}

/** The other projects' sessions, or [] when the read does not answer in time. */
export function otherProjectSessions(
  now = Date.now(),
  waitMs = OTHER_SESSIONS_WAIT_MS,
): Promise<SessionLike[]> {
  const read = readOthers(now);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve([]), waitMs);
    void read.then((rows) => {
      clearTimeout(timer);
      resolve(rows);
    });
  });
}

/** "Running", "Waiting for approval", "Failed", "Stopped", "Finished", or "". */
export function sessionStateLabel(f: SessionLike): string {
  if (f.awaiting_approval) return approvalCopy("badge");
  if (f.awaiting_answer) return approvalCopy("question.badge");
  if (f.running) return t("dash.badge.running");
  const outcome = lastTurnOutcome(f.status, f.status_reason);
  if (outcome) return outcome.label;
  if (f.status === "done") return dashCopy("dash.status.done");
  return "";
}

function projectName(projectId: string | undefined, rows: ProjectRow[]): string {
  if (!projectId) return "";
  return displayProjectName(rows.find((p) => (p.project_id || p.id) === projectId));
}

function item(f: SessionLike, group: string, project: string): AcItem {
  const label = f.name || f.task_summary || "session";
  const sub = [project, ago(f.updated_at), sessionStateLabel(f)].filter(Boolean).join(" · ");
  return { label, insert: label, sub, group };
}

/**
 * The picker's rows: this project's sessions, then the other projects'
 * (each named with its project), never one twice and never a child frame.
 */
export function sessionPickerItems(
  own: SessionLike[],
  others: SessionLike[],
  currentProject: string | null,
  projectRows: ProjectRow[] = (projectStore.value as ProjectRow[]) || [],
): AcItem[] {
  const seen = new Set<string>();
  const out: AcItem[] = [];
  for (const f of own) {
    if (!f || f.parent_frame_id) continue;
    if (f.id) seen.add(f.id);
    out.push(item(f, dashCopy("picker.thisProject"), ""));
  }
  for (const f of others) {
    if (!f || !f.id || f.parent_frame_id || seen.has(f.id)) continue;
    if (currentProject && f.project_id === currentProject) continue;
    seen.add(f.id);
    out.push(item(f, dashCopy("picker.otherProjects"), projectName(f.project_id, projectRows)));
  }
  return out;
}
