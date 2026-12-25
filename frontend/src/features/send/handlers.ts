/**
 * F-11 WS types: problem cards, step, plan, permission, candidate.
 *
 * Port of app.js:5206-5216 and 5277-5310. `frame_update` stays F-06; this
 * lane injects the turn-ticket body through `setFrameUpdateTurnHandler`.
 * Do not register `action_timeline` / `frame_update` / `replay_begin` /
 * `text_chunk`.
 */

import { t } from "../../i18n/runtime";
import { _openGen } from "../../stores/session";
import { running } from "../../stores/stream";
import { autoModeHint } from "../automode/hints";
import { forgetStopLine } from "../compute/monitor";
import { isMemoryStep, noteLiveMemoryStep } from "../messages/memoryNote";
import { notePassingHint, syncTurnStatus } from "../messages/turnStatus";
import { hint } from "../sessions/chrome";
import { enableComposer } from "../sessions/dom";
import { scheduleWorkbenchRefresh } from "../timeline/island";
import { noteQueuedTurnStarted } from "../timeline/queue";
import { eventFrameId, isStaleTurnEvent, mine } from "../ws/guards";
import { registerWsHandler } from "../ws/registry";
import type { WsMessage } from "../ws/types";
import {
  applyCandidateResolution,
  applyFinalReviewStatus,
  markCandidateReady,
} from "./candidate";
import { handleEnvironmentReadinessTerminal } from "./environment";
import { setCancelHidden } from "./host";
import { renderPermissionCard, resolvePermissionCard } from "./permission";
import { renderPlanCard, updatePlanProgress } from "./plan";
import { remindQuestion, renderQuestionRequest, settleQuestion } from "./questionCard";
import { noteQuestionAsked } from "../sessions/notify";
import { renderAttachmentProblems, renderRefProblems } from "./problems";
import { addLiveStep, updateLiveStep } from "./step";
import { activateTurnTicket, resumeWatch } from "./ticket";
import { takeStopCarry, turnDone } from "./turn";

const TERMINAL_FRAME_STATUS = [
  "completed",
  "failed",
  "cancelled",
  "blocked_by_guardian",
  "success",
  "done",
  "ready",
];

/**
 * Installed once, and only for the types this lane owns.
 *
 * Skipping a type that is already present would make idempotence and *theft*
 * look the same: if a later lane registers `step` first, this lane would go
 * quietly unregistered and its cards would simply never appear. The flag
 * gives idempotence; anything registered by someone else still raises the
 * registry's duplicate error, which is what F-06 built it for.
 */
let installed = false;

/** Test seam. Call after `resetWsHandlers()`, which this cannot observe. */
export function resetSendHandlers(): void {
  installed = false;
}

function rec(m: WsMessage): Record<string, unknown> {
  return m as Record<string, unknown>;
}

function handleArtifactRefProblems(m: WsMessage): void {
  if (mine(eventFrameId(m))) renderRefProblems(m.problems || []);
}

function handleAttachmentProblems(m: WsMessage): void {
  if (mine(eventFrameId(m))) renderAttachmentProblems(m.problems || []);
}

function handleStep(m: WsMessage): void {
  if (!mine(eventFrameId(m)) || isMemoryStep(m)) return; // H-51: drawn by its update
  addLiveStep(rec(m));
  // A tool started: the conversation's status row says so.
  syncTurnStatus();
}

function handleStepUpdate(m: WsMessage): void {
  if (!mine(eventFrameId(m)) || noteLiveMemoryStep(rec(m))) return; // H-51: the memory line
  updateLiveStep(rec(m));
  syncTurnStatus();
}

function handlePlanReady(m: WsMessage): void {
  if (mine(eventFrameId(m))) {
    renderPlanCard(m.plan, m.status != null ? String(m.status) : undefined);
  }
}

function handlePlanProgress(m: WsMessage): void {
  if (mine(eventFrameId(m))) updatePlanProgress(rec(m));
}

/** G-61: the agent's questions, and their resolution in every open tab. */
function handleQuestionRequest(m: WsMessage): void {
  if (!mine(eventFrameId(m))) return;
  renderQuestionRequest(rec(m));
  // G-42: a question while the tab is hidden notifies (once per question).
  if (typeof m.question_id === "string") noteQuestionAsked(m.question_id);
}

function handleQuestionResolved(m: WsMessage): void {
  if (mine(eventFrameId(m)) && typeof m.question_id === "string") {
    settleQuestion(m.question_id, typeof m.outcome === "string" ? m.outcome : undefined);
  }
}

/** H-80: the question is about to be left to the agent; remind once. */
function handleQuestionReminder(m: WsMessage): void {
  if (mine(eventFrameId(m))) remindQuestion(rec(m));
}

function handleAwaitPermission(m: WsMessage): void {
  if (mine(eventFrameId(m))) {
    renderPermissionCard(m as Parameters<typeof renderPermissionCard>[0]);
    scheduleWorkbenchRefresh();
  }
}

function handlePermissionResolved(m: WsMessage): void {
  if (mine(eventFrameId(m))) {
    resolvePermissionCard(m as Parameters<typeof resolvePermissionCard>[0]);
    scheduleWorkbenchRefresh();
  }
}

// `candidate_ready` and `auto_run_terminal` are two of the seven canonical
// Auto Mode events, and the registry takes one handler per type. These two
// keep their own work and also hand the event to the read-only Auto Mode
// status as a refresh hint; `autoModeHint` never throws, and `finally` keeps
// the hint even when the card work fails.
function handleCandidateReady(m: WsMessage): void {
  try {
    // The original branch is `type === "candidate_ready" && m.gates_completion`.
    if (!m.gates_completion) return;
    const fid = eventFrameId(m);
    if (mine(fid) || mine(m.root_frame_id)) markCandidateReady(m);
  } finally {
    autoModeHint(m);
  }
}

function handleAutoRunTerminal(m: WsMessage): void {
  try {
    const fid = eventFrameId(m);
    if (mine(fid) || mine(m.root_frame_id)) scheduleWorkbenchRefresh(60);
  } finally {
    autoModeHint(m);
  }
}

function handleCandidateResolved(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (mine(fid) || mine(m.root_frame_id)) applyCandidateResolution(m, fid);
}

/**
 * Turn-ticket / turnDone body of `frame_update` (app.js:5296-5310).
 * F-06 already gated on `mine(frame_id) || mine(fid)` before calling this.
 */
export function handleFrameUpdateTurn(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (m.status === "processing") {
    activateTurnTicket(m.request_id, m.execution_id);
    forgetStopLine();
  }
  if (m.status === "processing" && !running.value) {
    running.value = true;
    enableComposer(false);
    setCancelHidden(false);
    // A follow-up this tab queued is the turn starting now (after the one
    // before it finished or was stopped): say so, or a Stop with a queue
    // looked like it had not worked.
    // ...and that line is about this moment only (it used to stay for minutes).
    const carry = takeStopCarry();
    if (noteQueuedTurnStarted(m.execution_id, carry)) notePassingHint();
    else {
      // Every tab says the same of a turn that started. The tab that pressed
      // Stop kept "Stopping… the queued message runs next" while that message
      // ran, and a tab only watching said nothing at all (SYNC-7).
      hint(carry ? carry + "；" + t("toast.running") : t("toast.running"), false, true);
      if (carry) notePassingHint();
    }
    if (fid) resumeWatch(String(fid), _openGen.value);
  }
  if (typeof m.status === "string" && TERMINAL_FRAME_STATUS.includes(m.status)) {
    if (isStaleTurnEvent(m)) scheduleWorkbenchRefresh();
    else {
      if (m.review_status) applyFinalReviewStatus(m, fid);
      handleEnvironmentReadinessTerminal(m);
      turnDone(m.status, m);
      scheduleWorkbenchRefresh();
    }
  }
}

export function registerSendHandlers(): void {
  if (installed) return;
  registerWsHandler("artifact_ref_problems", handleArtifactRefProblems);
  registerWsHandler("attachment_problems", handleAttachmentProblems);
  registerWsHandler("step", handleStep);
  registerWsHandler("step_update", handleStepUpdate);
  registerWsHandler("plan_ready", handlePlanReady);
  registerWsHandler("plan_progress", handlePlanProgress);
  registerWsHandler("question_request", handleQuestionRequest);
  registerWsHandler("question_resolved", handleQuestionResolved);
  registerWsHandler("question_reminder", handleQuestionReminder);
  registerWsHandler("await_permission", handleAwaitPermission);
  registerWsHandler("permission_resolved", handlePermissionResolved);
  registerWsHandler("candidate_ready", handleCandidateReady);
  registerWsHandler("auto_run_terminal", handleAutoRunTerminal);
  registerWsHandler("candidate_resolved", handleCandidateResolved);
  installed = true;
}
