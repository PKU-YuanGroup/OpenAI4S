import {
  _artBust,
  _tbl,
  artifacts as artifactsSignal,
  artifactsFrameId,
  artifactsFrameGeneration,
} from "../../stores/artifacts";
import { _openGen, currentId, project, sessions as sessionsSignal, type HistoryLoadResult } from "../../stores/session";
import { _replayGap, _seqSeen, _streamEpoch } from "../../stores/stream";
import { leaveDeletedSession } from "../sessions/deleted";
import { eventFrameId, mine, tryLane } from "./guards";
import { hasWsHandler, registerWsHandler } from "./registry";
import type { WsHandler, WsMessage } from "./types";

export const LOAD_SESSIONS_DEBOUNCE_MS = 300;
export const LOAD_ARTIFACTS_DEBOUNCE_MS = 150;

const TERMINAL_FRAME_STATUS = [
  "completed",
  "failed",
  "cancelled",
  "blocked_by_guardian",
  "success",
  "done",
  "ready",
];

let loadSessionsImpl: (() => void | Promise<void>) | null = null;
let loadArtifactsImpl: ((id: string) => void | Promise<void>) | null = null;
let frameUpdateTurnHandler: WsHandler | null = null;
let artifactCreatedSideEffects: WsHandler | null = null;
let sessionsTimer: ReturnType<typeof setTimeout> | null = null;
let artifactsTimer: ReturnType<typeof setTimeout> | null = null;

/** F-13 assigns the REST session walk. Until then the debounce is a no-op. */
export function setLoadSessionsImpl(fn: (() => void | Promise<void>) | null): void {
  loadSessionsImpl = fn;
}

/** F-17 assigns the REST artifact list fetch. */
export function setLoadArtifactsImpl(
  fn: ((id: string) => void | Promise<void>) | null,
): void {
  loadArtifactsImpl = fn;
}

/**
 * F-11 owns turn-ticket / turnDone inside `frame_update`. One handler per
 * type: later lanes must not `registerWsHandler("frame_update", …)` again.
 */
export function setFrameUpdateTurnHandler(handler: WsHandler | null): void {
  frameUpdateTurnHandler = handler;
}

/**
 * F-17 owns the rest of `artifact_created` (syncArtifactVersion, viewer,
 * live cell figures). Runs after the incremental upsert.
 */
export function setArtifactCreatedSideEffects(handler: WsHandler | null): void {
  artifactCreatedSideEffects = handler;
}

export function scheduleLoadSessions(): void {
  if (sessionsTimer !== null) clearTimeout(sessionsTimer);
  sessionsTimer = setTimeout(() => {
    sessionsTimer = null;
    const fn = loadSessionsImpl;
    if (fn) void fn();
  }, LOAD_SESSIONS_DEBOUNCE_MS);
}

export function scheduleLoadArtifacts(): void {
  if (artifactsTimer !== null) clearTimeout(artifactsTimer);
  artifactsTimer = setTimeout(() => {
    artifactsTimer = null;
    const id = currentId.value;
    const fn = loadArtifactsImpl;
    if (id && fn) void fn(id);
  }, LOAD_ARTIFACTS_DEBOUNCE_MS);
}

export function clearWsDebouncers(): void {
  if (sessionsTimer !== null) {
    clearTimeout(sessionsTimer);
    sessionsTimer = null;
  }
  if (artifactsTimer !== null) {
    clearTimeout(artifactsTimer);
    artifactsTimer = null;
  }
}

/** In-place patch of `S.sessions` from a `frame_update` payload. Array identity kept. */
export function patchSessionFromFrameUpdate(m: WsMessage): void {
  const fid = String(m.frame_id || m.root_frame_id || "");
  if (!fid) return;
  const rows = sessionsSignal.value;
  if (!Array.isArray(rows)) return;
  const row = rows.find((item) => {
    return Boolean(item && typeof item === "object" && (item as { id?: unknown }).id === fid);
  }) as Record<string, unknown> | undefined;
  if (!row) return;
  const status = m.status;
  if (status === "processing") row.running = true;
  if (typeof status === "string" && TERMINAL_FRAME_STATUS.includes(status)) {
    row.running = false;
    row.awaiting_approval = false;
    row.awaiting_answer = false;
  }
  // `session_status` for an approval request opening or being answered: the
  // row says "waiting for approval" rather than "running" while one is open.
  if (status === "approval" && typeof m.awaiting_approval === "boolean") {
    row.awaiting_approval = m.awaiting_approval;
    if (m.awaiting_approval) row.running = true;
  }
  // H-80: the same for a question the agent put to the user.
  if (status === "question" && typeof m.awaiting_answer === "boolean") {
    row.awaiting_answer = m.awaiting_answer;
    if (m.awaiting_answer) row.running = true;
  }
  if (status === "titled" && m.task_summary) row.task_summary = m.task_summary;
  if (status === "updated") {
    if (m.name) row.name = m.name;
    if (m.task_summary) row.task_summary = m.task_summary;
  }
}

function artifactPayload(m: WsMessage): Record<string, unknown> {
  const nested = m.artifact;
  if (nested && typeof nested === "object" && !Array.isArray(nested)) return nested;
  return {};
}

/**
 * Incremental upsert from any of the four `artifact_created` shapes.
 * Bare refresh (no id) is a no-op here; the debounced REST reload follows.
 */
export function upsertArtifactFromEvent(m: WsMessage): Record<string, unknown> | null {
  const nested = artifactPayload(m);
  // Root identity wins over a producing child frame. Late events from a
  // previous subscription must not enter the current session snapshot.
  const root = m.root_frame_id || nested.root_frame_id || m.frame_id;
  if (root && String(root) !== currentId.value) return null;
  const aid = nested.id || nested.artifact_id || m.artifact_id;
  if (!aid) return null;
  const id = String(aid);
  const row: Record<string, unknown> = { ...nested, id };
  if (row.artifact_id == null) row.artifact_id = id;
  if (row.filename == null && m.filename != null) row.filename = m.filename;
  if (row.producing_cell_id == null && m.producing_cell_id != null) {
    row.producing_cell_id = m.producing_cell_id;
  }
  if (artifactsFrameId.value !== currentId.value || artifactsFrameGeneration.value !== _openGen.value) {
    artifactsSignal.value = [];
    artifactsFrameId.value = currentId.value;
    artifactsFrameGeneration.value = _openGen.value;
  }
  // New values, never edits of the old ones: a signal compares by reference,
  // so a pushed row or a busted key written in place reached no subscriber
  // (the Files grid, a figure URL rendered from `_artBust`).
  const list = artifactsSignal.value;
  const rows: unknown[] = Array.isArray(list) ? list : [];
  const idx = rows.findIndex((item) => {
    if (!item || typeof item !== "object") return false;
    const rec = item as { id?: unknown; artifact_id?: unknown };
    return rec.id === id || rec.artifact_id === id;
  });
  artifactsSignal.value = idx >= 0
    ? rows.map((item, at) => (at === idx ? { ...(item as object), ...row } : item))
    : [...rows, row];
  _artBust.value = { ..._artBust.value, [id]: row.version_id || String(Date.now()) };
  const fn = String(row.filename || "");
  const tbl = _tbl.value;
  const base = fn.split("/").pop();
  if (tbl && base) {
    // A table parse still in flight writes into the cache it started from, so
    // a stale read cannot land in this one.
    const kept: Record<string, unknown> = Object.create(null);
    let busted = false;
    for (const k in tbl) {
      if (k.includes("/artifacts/versions/") || !k.includes(base)) kept[k] = tbl[k];
      else busted = true;
    }
    if (busted) _tbl.value = kept;
  }
  return row;
}

function handleReplayBegin(m: WsMessage): void {
  const fid = eventFrameId(m);
  // A restarted daemon issues a new epoch; every cursor we hold describes a
  // stream it never produced, so drop them all rather than resuming from a
  // position it cannot interpret.
  if (m.epoch && m.epoch !== _streamEpoch.value) {
    _streamEpoch.value = m.epoch;
    _seqSeen.value = {};
  }
  if (mine(fid)) {
    // A reconnect is not proof that the currently visible stream is invalid.
    // Preserve it until a complete, quiet REST read can replace the transcript.
    // `gap` means the server could not serve our cursor contiguously -- the
    // buffer had aged past it, or some numbers were never buffered (an idle
    // delta). Replaying from a hole we cannot see would leave the transcript
    // quietly wrong, so reload it.
    //
    // The cursor stays where it is. Everything up to it is still on screen
    // (that is what "preserve" means), so it is still the dedupe line: this
    // replay's newer events apply, older ones drop. Resetting it to 0 here
    // made the next reconnect ask for the whole buffer while the running turn
    // kept the REST reload deferred, and the narration was appended a second
    // time. A cursor from another daemon run was already dropped above.
    if (m.gap) _replayGap.value = fid;
  }
}

let replayEndSideEffects: ((fid: string) => void) | null = null;

/**
 * F-11 re-reads the approval cards still shown as pending once a
 * subscription's replay is over: a decision made while this tab was away
 * reaches it through neither the replay nor the pending snapshot.
 */
export function setReplayEndSideEffects(fn: ((fid: string) => void) | null): void {
  replayEndSideEffects = fn;
}

let replayRecovery: { fid: string; gen: number; promise: Promise<unknown> } | null = null;
function handleReplayEnd(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (!mine(fid) || typeof fid !== "string") return;
  try {
    if (replayEndSideEffects) replayEndSideEffects(fid);
  } catch {
    /* a side effect never blocks the gap recovery below */
  }
  try {
    // P0-2: the subscription is in place, so the manual Cell the Notebook's
    // REPL waits for reports its end from here on, or is no longer queued:
    // one that ended before the subscription told nobody (F-14 checks).
    tryLane("reconcilePendingRepl", fid);
  } catch {
    /* nor does the REPL's check */
  }
  if (_replayGap.value === fid) {
    const gen = _openGen.value;
    if (replayRecovery?.fid !== fid || replayRecovery.gen !== gen) {
      const host = globalThis as Record<string, unknown>;
      const fn = host.recoverConversation || host.openConversation;
      if (typeof fn === "function") {
        const promise = Promise.resolve().then(() =>
          host.recoverConversation === fn ? fn(fid, gen) : fn(fid, project.value),
        ).then((raw: unknown) => {
          const result = raw as HistoryLoadResult | undefined;
          if (currentId.value === fid && _openGen.value === gen && result &&
            !result.superseded && result.messagesLoaded && result.stepsLoaded && result.runStateLoaded) {
            _replayGap.value = null;
          }
        }).catch(() => { /* preserve the gap and the existing history error */ });
        const own = { fid, gen, promise };
        replayRecovery = own;
        void promise.finally(() => { if (replayRecovery === own) replayRecovery = null; });
      }
    }
  }
  tryLane("down");
}

function handleFrameUpdate(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (mine(m.frame_id) || mine(fid)) {
    if (frameUpdateTurnHandler) frameUpdateTurnHandler(m);
  }
  patchSessionFromFrameUpdate(m);
  scheduleLoadSessions();
}

/**
 * Another session in this sidebar's directory started, stopped, was renamed
 * or deleted (`view_directory`). Only the tabs viewing a session receive its
 * `frame_update`, so every other tab's sidebar kept a stopped session
 * spinning, and a session started elsewhere appeared only after this tab
 * happened to reload its list.
 */
function handleSessionStatus(m: WsMessage): void {
  patchSessionFromFrameUpdate(m);
  // The session this tab shows was deleted elsewhere: leave it, with a notice.
  if (m.status === "deleted" && typeof m.frame_id === "string") {
    void leaveDeletedSession(m.frame_id, typeof m.project_id === "string" ? m.project_id : null);
  }
  scheduleLoadSessions();
}

function handleArtifactCreated(m: WsMessage): void {
  upsertArtifactFromEvent(m);
  if (artifactCreatedSideEffects) artifactCreatedSideEffects(m);
  scheduleLoadArtifacts();
}

function registerUnlessPresent(type: string, handler: WsHandler): void {
  if (!hasWsHandler(type)) registerWsHandler(type, handler);
}

export function registerBuiltinHandlers(): void {
  registerUnlessPresent("replay_begin", handleReplayBegin);
  registerUnlessPresent("replay_end", handleReplayEnd);
  registerUnlessPresent("frame_update", handleFrameUpdate);
  registerUnlessPresent("session_status", handleSessionStatus);
  registerUnlessPresent("artifact_created", handleArtifactCreated);
}
