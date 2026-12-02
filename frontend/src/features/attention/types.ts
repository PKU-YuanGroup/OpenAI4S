/**
 * B-05 GET /api/v1/attention item shape.
 *
 * `target.surface` / `target.dock` are closed sets. The client builds
 * navigation locally and never follows a server URL.
 */

export const SOURCE_KINDS = [
  "running",
  "queued",
  "approval",
  "question",
  "recovery",
  "blocked",
  "compute",
  // H-88: a turn that failed, was stopped or was blocked, not opened since.
  "failed",
  // H-89: a turn that finished, not opened since.
  "finished",
] as const;

export const SURFACES = ["session"] as const;

/** `conversation` (H-88) opens the session itself and no pane. */
export const DOCKS = ["timeline", "recovery", "security", "compute", "conversation"] as const;

export const SEVERITIES = ["high", "medium", "low"] as const;

export const DEFAULT_LIMIT = 50;

export type AttentionSourceKind = (typeof SOURCE_KINDS)[number];
export type AttentionSurface = (typeof SURFACES)[number];
export type AttentionDock = (typeof DOCKS)[number];
export type AttentionSeverity = (typeof SEVERITIES)[number];

/** Exact dock the six B-05 source kinds navigate to. */
export const DOCK_FOR: Record<AttentionSourceKind, AttentionDock> = {
  running: "timeline",
  queued: "timeline",
  approval: "security",
  question: "security",
  recovery: "recovery",
  blocked: "recovery",
  compute: "compute",
  failed: "conversation",
  finished: "conversation",
};

export const HINT_FOR: Record<AttentionSourceKind, string> = {
  running: "watch",
  queued: "watch",
  approval: "approve",
  question: "answer",
  recovery: "restore",
  blocked: "inspect",
  compute: "inspect",
  failed: "open",
  finished: "open",
};

export const SEVERITY_FOR: Record<AttentionSourceKind, AttentionSeverity> = {
  running: "medium",
  queued: "low",
  approval: "high",
  question: "high",
  recovery: "high",
  blocked: "medium",
  compute: "medium",
  // The server sends `medium` for a Stop (the person's own act).
  failed: "high",
  finished: "low",
};

/**
 * H-88/H-89: kinds that report how a session's turn ended, not a decision it
 * waits on. They leave the board when the session is opened and do not count
 * towards "N waiting on you".
 */
export const UNREAD_ENDING_KINDS: readonly AttentionSourceKind[] = ["failed", "finished"];

/** H-88/H-89: the card reports an ending to look at, not a decision. */
export function isUnreadEnding(card: { sourceKind: AttentionSourceKind }): boolean {
  return UNREAD_ENDING_KINDS.includes(card.sourceKind);
}

/** Right-dock pane that hosts every attention dock (timeline island). */
export const ATTENTION_PANE = "timeline";

/** Selector inside `#dock-timeline` for exact-dock focus after navigation. */
export const DOCK_FOCUS: Record<AttentionDock, string> = {
  timeline: "#dock-timeline",
  recovery: "#dock-timeline [data-action-kind='recovery']",
  security: "#dock-timeline .security-panel",
  compute: "#dock-timeline .compute-panel",
  conversation: "#conv-view",
};

export type AttentionTarget = {
  surface: AttentionSurface;
  dock: AttentionDock;
  frame_id: string;
};

export type AttentionItem = {
  id: string;
  source_kind: AttentionSourceKind;
  source_id: string;
  state: string;
  severity: AttentionSeverity;
  frame_id: string;
  project_id: string | null;
  title: string;
  updated_at: number;
  target: AttentionTarget;
  action_hint: string;
  /** G-34: a pending approval's tool and safe target; H-87: a question's topic; null otherwise. */
  step: { tool: string; target: string | null; askedByApp?: true } | null;
};

export type AttentionPage = {
  items: AttentionItem[];
  next_cursor: string | null;
  has_more: boolean;
};

export type AttentionNavigation = {
  surface: AttentionSurface;
  dock: AttentionDock;
  frameId: string;
  projectId: string | null;
  pane: typeof ATTENTION_PANE;
  focusSelector: string;
};

export type AttentionCardModel = {
  id: string;
  sourceKind: AttentionSourceKind;
  sourceId: string;
  state: string;
  severity: AttentionSeverity;
  frameId: string;
  projectId: string | null;
  projectName: string;
  title: string;
  updatedAt: number;
  updatedLabel: string;
  actionHint: string;
  actionLabel: string;
  kindLabel: string;
  /** G-34: "Stuck at: <step> · waiting <for>" for a decision; "" for progress. */
  stuckLabel: string;
  /** R1-UIC-5: a question the app itself asks (the daemon's mark); absent otherwise. */
  askedByApp?: true;
  navigation: AttentionNavigation;
};

export type ProjectLike = {
  project_id?: string;
  id?: string;
  name?: string;
};
