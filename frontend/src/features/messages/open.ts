import { beginNavigation, resetSessionDirectory } from "../sessions/navigation";
/**
 * Generation-scoped history reads. Navigation isolates sessions; background
 * reloads retain confirmed content until an off-DOM, framed render is ready.
 * Recovery is GET-only and reports messages, steps and run state separately.
 */

import { isReady } from "../../compat/stub";
import { LANG, onLanguageChange } from "../../i18n/runtime";
import { historyT as t } from "./copy";
import { _tbl, dockArtifact, _projArtFor, _editing } from "../../stores/artifacts";
import {
  _liveCell,
  cells,
  execSources,
  kernelFilter,
  kernels,
  lineage,
  liveCells,
  _lineageFor,
  variableInspector,
} from "../../stores/notebook";
import {
  _openGen,
  historyLoad,
  historyContent,
  historyMutation,
  historyUnconfirmed,
  openedFrameId,
  resetHistorySubmissions,
  type HistoryLoadResult,
  _msgEarlierLoading,
  _titleName,
  annotations,
  currentId,
  feedback,
  msgCursor,
  msgHasEarlier,
  project,
  sessions,
  sessionsLoading,
  foldersLoading,
} from "../../stores/session";
import {
  permCards,
  planPending,
  planPendingTurn,
  planReady,
  planStatus,
  running,
  stepEls,
  stream as liveStream,
  _resumeTimer,
  _seqSeen,
  _streamEpoch,
  _replayGap,
} from "../../stores/stream";
import {
  _branchActionLoading,
  _branchConversationTimer,
  _recoveryActionLoading,
  _timelineHistoryLoading,
  _timelineHistoryReq,
  _timelineRestoreFocusGroupId,
  _timelineView,
  _workbenchLoading,
  _workbenchReq,
  _workbenchTimer,
  actionTimeline,
  actionTimelineSelectedBranchId,
  actionTimelineSelectedGroupId,
  branchState,
  branchUndo,
  computeStatus,
  contextState,
  delegationState,
  executionIdentity,
  executionQueue,
  recoveryActions,
  recoveryState,
  securityState,
  workbenchErrors,
} from "../../stores/timeline";
import { activeTab, openTabs, provMode } from "../../stores/ui";
import { renderDockTabs, showDockPane } from "../artifacts/ui";
import { forgetStopLine, noteStart, recentStopLine } from "../compute/monitor";
import { resetNotebookCellCaches } from "../notebook/chrome";
import { invalidateKernelCache } from "../notebook/kernel";
import { renderPlanCard } from "../send/plan";
import { closeTurnTicket, resumeWatch } from "../send/ticket";
import { failureHint, lastTerminalFailure } from "../send/turn";
import {
  destroyActionTimelineView,
  renderActionTimeline,
  resetComputeTasks,
} from "../timeline/island";
import { holdDraft } from "../chrome/drafts";
import { closeMenu, hint, keepLastingHint, underWayText } from "../sessions/chrome";
import { refreshComputeStatus } from "../sessions/compute";
import { showDashboard, showWorkspace } from "../sessions/dashboard";
import { leaveDeletedSession } from "../sessions/deleted";
import {
  enableComposer,
  framePath,
  isMobile,
  navURL,
  setSidebar,
  setTitle,
  showConv,
} from "../sessions/dom";
import { loadSessions, renderSessions } from "../sessions/load";
import { openProject, renderProjMenu } from "../sessions/projects";
import { sub, unsub } from "../ws/connect";
import { apiGet, fetchRecentMessages, recordRows, uniqueMessages, MESSAGE_PAGE_SIZE } from "./fetch";
import { syncPendingApproval, waitingText } from "./approval";
import { ensureMessageDom, messagesHost } from "./dom";
import {
  cancelFramedRender,
  chatStep,
  interleaveHistory,
  lastStoredTurnKey,
  renderEmptySession,
  renderMissingSession,
  scheduleFramedRender,
  type StoredMessage,
} from "./list";
import { ApiError } from "../sessions/api";
import { chatCells, type StoredCell } from "./cellCard";
import { down, updateJumpPill } from "./scroll";
import { flushRender, type LiveStream } from "./stream";
import { noteResumingHint } from "./turnStatus";

function callLane(name: string, ...args: unknown[]): unknown {
  const fn = (globalThis as Record<string, unknown>)[name];
  if (!isReady(fn)) return undefined;
  return (fn as (...a: unknown[]) => unknown)(...args);
}

function hideCancel(): void {
  try {
    const btn = document.getElementById("cancel-btn");
    if (btn) btn.classList.add("hidden");
  } catch {
    /* tests have no document */
  }
}

function resetSessionScoped(): void {
  liveStream.value = null;
  running.value = false;
  msgCursor.value = null;
  msgHasEarlier.value = false;
  _msgEarlierLoading.value = false;
  cells.value = [];
  kernels.value = [];
  liveCells.value = [];
  _liveCell.value = null;
  dockArtifact.value = null;
  kernelFilter.value = null;
  actionTimeline.value = null;
  // C2: a session switch must not keep the previous session's remote tasks.
  resetComputeTasks();
  actionTimelineSelectedGroupId.value = null;
  actionTimelineSelectedBranchId.value = null;
  executionQueue.value = null;
  executionIdentity.value = null;
  recoveryState.value = null;
  recoveryActions.value = null;
  delegationState.value = null;
  execSources.value = null;
  branchState.value = null;
  branchUndo.value = null;
  contextState.value = null;
  securityState.value = null;
  workbenchErrors.value = {};
  _timelineHistoryReq.value = (_timelineHistoryReq.value || 0) + 1;
  _timelineHistoryLoading.value = null;
  _recoveryActionLoading.value = null;
  _branchActionLoading.value = null;
  _timelineRestoreFocusGroupId.value = null;
  variableInspector.value = {
    language: "python",
    results: {},
    loading: null,
    error: "",
    request: 0,
  };
  if (_workbenchTimer.value != null) {
    clearTimeout(_workbenchTimer.value as ReturnType<typeof setTimeout>);
  }
  _workbenchReq.value = (_workbenchReq.value || 0) + 1;
  _workbenchLoading.value = null;
  _tbl.value = {};
  openTabs.value = [];
  activeTab.value = "notebook";
  provMode.value = false;
  lineage.value = null;
  _lineageFor.value = null;
  stepEls.value = Object.create(null);
  permCards.value = Object.create(null);
  planReady.value = null;
  planStatus.value = null;
  planPending.value = false;
  planPendingTurn.value = null;
  computeStatus.value = null;
  annotations.value = [];
  _editing.value = null;
  // Destroyed before it is dropped: its document keydown listener and its
  // ResizeObserver can only be released through the view object itself.
  destroyActionTimelineView();
  _timelineView.value = null;
  // The previous session's open approval no longer titles the tab or
  // badges its row from this view.
  syncPendingApproval();
}

/**
 * A same-frame reset (branch activate/revert/undo) keeps the dock on the pane
 * the user was using and repaints it. The reset closes every artifact tab, so
 * only the built-in panes can be kept. Switching `activeTab` to the Notebook
 * without touching the DOM left the Timeline on screen frozen: its renders are
 * all gated on `activeTab === "timeline"`.
 */
function keepDockPane(tab: string): void {
  const pane = tab === "timeline" || tab === "files" ? tab : "notebook";
  activeTab.value = pane;
  renderDockTabs();
  showDockPane(pane);
  if (pane === "timeline") renderActionTimeline();
  else if (pane === "notebook") callLane("renderNotebook");
}

const incomplete = (): HistoryLoadResult => ({
  messagesLoaded: false, stepsLoaded: false, runStateLoaded: false, superseded: false,
});
const obsolete = (): HistoryLoadResult => ({ ...incomplete(), superseded: true });
const current = (fid: string, gen: number): boolean => currentId.value === fid && _openGen.value === gen;

async function fetchSteps(fid: string): Promise<Array<Record<string, unknown>>> {
  const rows = recordRows(await apiGet(`/frames/${encodeURIComponent(fid)}/steps`), "steps");
  // list_steps projects these identity/order fields from every stored row.
  // Nullable descriptive fields and unknown kind/status values remain valid
  // for old records and extensions; input/output keep their existing payloads.
  if (rows.some((row) => typeof row.step_id !== "string" || typeof row.kind !== "string" ||
      !Number.isInteger(row.seq) || !Number.isInteger(row.created_at) ||
      ["title", "summary", "status"].some((key) => row[key] != null && typeof row[key] !== "string"))) {
    throw new ApiError({ error: "Invalid step record", code: "invalid_history_response" }, 200);
  }
  return rows;
}
/**
 * Every approval this session asked for, decided or not. Optional history: a
 * failed read keeps the cards already confirmed rather than failing the
 * transcript, which is complete without them.
 */
async function fetchApprovals(fid: string): Promise<Array<Record<string, unknown>>> {
  const rows = recordRows(await apiGet(`/frames/${encodeURIComponent(fid)}/approvals`), "approvals");
  return rows.filter((row) => typeof row.decision_id === "string" && !!row.decision_id);
}
/**
 * The session's Cells, for their cards in the conversation (M-69). Optional
 * history like the approvals: without them the transcript is still complete
 * prose and steps, as it was before the cards were restored.
 */
async function fetchCells(fid: string): Promise<StoredCell[]> {
  const raw = await apiGet(`/frames/${encodeURIComponent(fid)}/execution-log`);
  const entries = raw && typeof raw === "object" ? (raw as { entries?: unknown }).entries : null;
  return chatCells(entries);
}
type RunState = { running: boolean; status?: string; kernel?: { alive?: boolean; r?: { alive?: boolean } } };
async function fetchRunState(fid: string): Promise<RunState> {
  const raw = await apiGet(`/frames/${encodeURIComponent(fid)}/status`);
  if (!raw || typeof raw !== "object" || Array.isArray(raw) ||
      typeof (raw as { running?: unknown }).running !== "boolean" ||
      ("status" in raw && typeof raw.status !== "string")) {
    throw new ApiError({ error: "Invalid running state", code: "invalid_history_response" }, 200);
  }
  return raw as RunState;
}
function readError(error: unknown, fallback = "history.networkFailed"): string {
  const status = error instanceof ApiError ? error.status : 0;
  const key = status === 401 || status === 403 ? "history.authFailed"
    : status >= 500 ? "history.serviceUnavailable"
    : error instanceof ApiError ? "history.invalidResponse" : fallback;
  const detail = error instanceof Error && typeof error.message === "string"
    ? error.message.replace(/[\r\n]+/g, " ").slice(0, 180) : "";
  const id = error instanceof ApiError ? error.requestId.slice(0, 96) : "";
  return [t(key), detail, id ? `[${id}]` : ""].filter(Boolean).join(" ");
}

/** A previous successful empty read is not evidence for the new read. */
function removeEmptyHistoryDecoration(): void {
  messagesHost()?.querySelector?.(":scope > .empty-session")?.remove();
}

/** Prepare away from the live transcript; commit only a quiet, current read. */
async function loadHistory(fid: string, gen: number): Promise<HistoryLoadResult> {
  if (!current(fid, gen)) return obsolete();
  removeEmptyHistoryDecoration();
  const previous = historyLoad.value;
  const wasDeferred = previous?.fid === fid && previous.deferred;
  historyLoad.value = { ...incomplete(), fid, generation: gen, status: "loading", errors: {}, deferred: !!wasDeferred };
  const mutation = historyMutation.value;
  const seen = _seqSeen.value[fid];
  const epoch = _streamEpoch.value;
  const unchanged = (): boolean => current(fid, gen) && historyMutation.value === mutation &&
    _seqSeen.value[fid] === seen && _streamEpoch.value === epoch;
  const streamAtRead = liveStream.value;
  // Live notebook state at read time. A stopped read that still finds any of
  // it has missed the turn's terminal events, so it must finish their work.
  const liveAtRead = !!streamAtRead || (liveCells.value as unknown[]).length > 0 || !!_liveCell.value;
  const stopAtRead = recentStopLine();
  const runStateRead = fetchRunState(fid);
  // A residual stream may have missed its terminal event. Read its status
  // first, then fetch a fresh transcript after the authoritative stopped
  // response; a parallel transcript could still precede the final write.
  const historyReady = streamAtRead ? runStateRead.then(() => {}, () => {}) : null;
  const [page, steps, runState, approvals, cellRead] = await Promise.allSettled([
    historyReady ? historyReady.then(() => fetchRecentMessages(fid, MESSAGE_PAGE_SIZE)) : fetchRecentMessages(fid, MESSAGE_PAGE_SIZE),
    historyReady ? historyReady.then(() => fetchSteps(fid)) : fetchSteps(fid),
    runStateRead,
    historyReady ? historyReady.then(() => fetchApprovals(fid)) : fetchApprovals(fid),
    historyReady ? historyReady.then(() => fetchCells(fid)) : fetchCells(fid),
  ]);
  if (!current(fid, gen)) return obsolete();
  const result = {
    messagesLoaded: page.status === "fulfilled",
    stepsLoaded: steps.status === "fulfilled",
    runStateLoaded: runState.status === "fulfilled",
    superseded: false,
  };
  const errors: Record<string, string> = {};
  if (page.status === "rejected") errors.messages = readError(page.reason);
  if (steps.status === "rejected") errors.steps = readError(steps.reason);
  if (runState.status === "rejected") errors.runState = readError(runState.reason);
  const cached = historyContent.value?.fid === fid ? historyContent.value : null;
  // Without identities ordinary WS text cannot be joined to a REST tail.
  // Keep the confirmed DOM and the live stream until a stopped, unchanged GET.
  const stopped = runState.status === "fulfilled" && runState.value.running === false;
  const orphanedStream = (): boolean => !!streamAtRead && liveStream.value === streamAtRead && stopped;
  const busy = (): boolean => historyUnconfirmed.value > 0 || (!!liveStream.value && !orphanedStream());
  // A previously deferred transcript stays deferred while the turn it waited
  // for is still running. When the run state could not be read at all, the
  // client's own belief decides: with nothing running, the successful page
  // is the best evidence there is and must not be discarded.
  const runUnknown = runState.status !== "fulfilled" && !running.value;
  let deferred = !unchanged() || busy() || (!!wasDeferred && !stopped && !runUnknown);
  const retireOrphanedStream = (): void => {
    if (orphanedStream() && unchanged()) {
      flushRender(streamAtRead as LiveStream, true);
      liveStream.value = null;
    }
  };
  if (page.status === "fulfilled" && !deferred) {
    const newest = uniqueMessages(page.value.messages);
    const lower = Math.min(...newest.map((row) => typeof row.seq === "number" ? row.seq : Infinity));
    const cachedBelow = page.value.has_earlier !== false && Number.isFinite(lower)
      ? cached?.messages.filter((row) => typeof row.seq === "number" && row.seq < lower) || [] : [];
    // Reuse loaded earlier pages only when they reach the newest page: they
    // overlap it, or (seq is dense per frame) end exactly one row below it.
    // A cached window that stops short would be spliced under a hole.
    const overlap = cachedBelow.length > 0 && !!cached?.messages.some((row) => typeof row.seq === "number" && row.seq >= lower);
    const abuts = cachedBelow.length > 0 && Math.max(...cachedBelow.map((row) => row.seq as number)) + 1 === lower;
    const prefix = overlap || abuts ? cachedBelow : [];
    const messages = [...prefix, ...newest];
    const earlierCursor = prefix.length ? msgCursor.value : page.value.next_before_seq ?? null;
    const hasEarlier = prefix.length ? msgHasEarlier.value : !!page.value.has_earlier;
    const stepRows = steps.status === "fulfilled" ? steps.value : cached?.steps || [];
    const approvalRows = approvals.status === "fulfilled" ? approvals.value : cached?.approvals || [];
    const cellRows = cellRead.status === "fulfilled" ? cellRead.value : cached?.cells || [];
    const chatSteps = stepRows.filter(chatStep);
    const stage = typeof document !== "undefined" ? document.createDocumentFragment() : null;
    const host = messagesHost();
    const stagedSteps: Record<string, unknown> = Object.create(null);
    const stagedPerms: Record<string, unknown> = Object.create(null);
    await new Promise<void>((resolve, reject) => {
      scheduleFramedRender(interleaveHistory(messages as StoredMessage[], chatSteps, approvalRows, cellRows), {
        host: stage,
        stillCurrent: unchanged,
        onCancel: resolve,
        onDone: resolve,
        onError: reject,
        // A running session's last turn is finished by its live replay.
        openTail: runState.status === "fulfilled" ? runState.value.running : !!running.value,
        around: (paint) => {
          // The step and approval renderers' compatibility registries must
          // keep pointing at live cards while an off-DOM batch is prepared.
          const liveSteps = stepEls.value;
          const livePerms = permCards.value;
          stepEls.value = stagedSteps;
          permCards.value = stagedPerms;
          try { paint(); }
          finally { stepEls.value = liveSteps; permCards.value = livePerms; }
        },
      });
    });
    if (!current(fid, gen)) return obsolete();
    deferred = !unchanged() || busy();
    if (!deferred) {
      retireOrphanedStream();
      if (host && stage) {
        // Only history items and the retired stream are replaced. Artifact
        // tile strips, plan cards and other transcript-hosted UI keep their
        // nodes: the GET-only paths (turn end, replay gap, Retry) never
        // repaint them, unlike a full openConversation.
        // A message still waiting in the queue is not stored yet, so no
        // history read can draw it again (timeline/queue.ts draws it).
        const waiting = (node: Element): boolean =>
          !!node.classList?.contains("queued") && !node.classList?.contains("cancelled");
        const keep = (host.children ? Array.from(host.children) : []).filter((node) => waiting(node) || (
          !node.classList?.contains("msg") && !node.classList?.contains("step") &&
          !node.classList?.contains("perm-card") &&
          node.id !== "msgs-earlier" && !node.classList?.contains("empty-session") &&
          node !== (streamAtRead as LiveStream | null)?.wrap));
        host.replaceChildren(stage, ...keep);
      }
      stepEls.value = stagedSteps;
      permCards.value = stagedPerms;
      historyContent.value = { fid, messages, steps: stepRows, approvals: approvalRows, cells: cellRows };
      msgCursor.value = earlierCursor;
      msgHasEarlier.value = hasEarlier;
      callLane("paintEarlierControl");
      // Failed auxiliary history is not evidence for a truly empty session,
      // and the welcome is only for a transcript with nothing in it at all.
      if (!messages.length && !chatSteps.length && !approvalRows.length &&
          result.stepsLoaded && result.runStateLoaded && stopped) renderEmptySession();
      // A transcript with nothing confirmed before it (an open, a branch
      // reset) starts at its newest message, as app.js's down(true) did.
      // Unforced, the updateJumpPill() below measured the emptied host at
      // the top in the same frame and a long session opened at its oldest
      // loaded row. A re-read of the transcript on screen leaves a reader
      // who scrolled up where they are.
      down(!cached);
      // A session waiting on an approval opens on that card, not below it.
      syncPendingApproval({ reveal: true });
    }
  }
  if (deferred) {
    result.messagesLoaded = false;
    errors.messages = t(historyUnconfirmed.value > 0 ? "history.submissionPending" : "history.livePending");
  } else if (page.status !== "fulfilled") {
    // The transcript could not be re-read, but the run is over: the stream
    // it belonged to still gets its cursor removed and message actions.
    retireOrphanedStream();
  }
  if (!current(fid, gen)) return obsolete();
  // Status failure never implies task completion or unlocks a running composer.
  if (runState.status === "fulfilled" && unchanged() && (runState.value.running || !busy())) {
    // A stop that is confirmed left no turn and no kernel: one that is there
    // now has started since, and the socket was away for it.
    const { kernel } = runState.value;
    if (stopAtRead.frameId === fid && !stopAtRead.error && stopAtRead === recentStopLine() &&
        (runState.value.running || kernel?.alive || kernel?.r?.alive)) noteStart();
    running.value = runState.value.running;
    enableComposer(!runState.value.running);
    if (runState.value.running) {
      const btn = typeof document !== "undefined" && document.getElementById("cancel-btn");
      if (btn) btn.classList.remove("hidden");
      // That it waits for the person, or what is under way in it, is the news.
      if (waitingText() || underWayText()) hint("");
      else {
        hint(t("conv.resuming.hint"), false, true);
        // True for a moment only: the stream's first event, or the status
        // row, takes over (turnStatus.ts).
        noteResumingHint();
      }
      resumeWatch(fid, gen);
    } else {
      closeTurnTicket(); hideCancel();
      // Mirrors turnDone: the "Stopping…"/"Resuming…" spinner belongs to the
      // turn this read just found finished, whichever path reached here.
      // A failure this page was not watching is history: the failed turn says
      // so in the conversation, and repeating it in red under the composer
      // on every reopen read as an error happening now. Only a turn that was
      // live here, whose terminal event was missed, gets the line.
      const last =
        liveAtRead && runState.value.status === "failed" ? lastTerminalFailure() : null;
      if (last) hint(failureHint(last), true);
      else if (!keepLastingHint()) hint("");
      if (liveAtRead) {
        // The terminal events were missed (replay gap, watchdog): finish
        // what they would have done for the Notebook and the Files pane.
        liveCells.value = [];
        _liveCell.value = null;
        callLane("loadExecutionLog", fid);
        callLane("loadArtifacts", fid);
      }
    }
  }
  const complete = result.messagesLoaded && result.stepsLoaded && result.runStateLoaded;
  historyLoad.value = { ...result, fid, generation: gen,
    // A deferred read failed nothing; it is waiting, which is "partial".
    status: complete ? "loaded" : deferred || result.messagesLoaded || cached ? "partial" : "error",
    errors, deferred };
  if (complete && _replayGap.value === fid) _replayGap.value = null;
  updateJumpPill();
  return result;
}

let recovery: { fid: string; gen: number; promise: Promise<HistoryLoadResult> } | null = null;
let terminalAlignment: { fid: string; gen: number } | null = null;
/** Automatic re-reads left for a conversation deferred while nothing is running. */
let idleRetries: { fid: string; gen: number; left: number } | null = null;
const IDLE_RETRIES = 2;

const idle = (): boolean => !liveStream.value && historyUnconfirmed.value === 0 && !running.value;

/**
 * SYNC-13: a turn whose live prose is not what was stored is shown as a reload
 * would show it. Text streamed but never stored (a retry notice, a sentence cut
 * by a Stop) stayed on screen until the next reload. At the turn's end the
 * newest page is read, and only when the stored turn's prose differs from what
 * streamed is the transcript re-read (one atomic swap, the reader's scroll
 * position kept, as every GET-only re-read is). A turn that started meanwhile
 * owns the screen, and nothing is repainted.
 */
export async function reconcileFinishedTurn(fid: string, gen: number, liveKey: string): Promise<boolean> {
  if (!liveKey || !current(fid, gen) || !idle()) return false;
  let page: Awaited<ReturnType<typeof fetchRecentMessages>>;
  try {
    page = await fetchRecentMessages(fid, MESSAGE_PAGE_SIZE);
  } catch {
    return false;
  }
  if (!current(fid, gen) || !idle()) return false;
  const stored = lastStoredTurnKey(uniqueMessages(page.messages) as StoredMessage[]);
  if (stored === null || stored === liveKey) return false;
  await recoverConversation(fid, gen);
  return true;
}

/** One terminal event can request one fresh read after an in-flight GET settles. */
export function alignHistoryAfterTurn(fid: string, gen = _openGen.value): void {
  if (!current(fid, gen) || !(historyLoad.value?.deferred || historyLoad.value?.status === "loading")) return;
  if (recovery?.fid === fid && recovery.gen === gen) terminalAlignment = { fid, gen };
  else void recoverConversation(fid, gen);
}

/** GET-only retry, coalesced for one conversation/opening generation. */
export function recoverConversation(fid: string, gen = _openGen.value): Promise<HistoryLoadResult> {
  if (!current(fid, gen)) return Promise.resolve(obsolete());
  if (recovery?.fid === fid && recovery.gen === gen) return recovery.promise;
  const promise = loadHistory(fid, gen).catch((error: unknown) => {
    if (!current(fid, gen)) return obsolete();
    const result = incomplete();
    historyLoad.value = { ...result, fid, generation: gen,
      status: historyContent.value?.fid === fid ? "partial" : "error",
      errors: { messages: readError(error, "history.renderFailed") }, deferred: false };
    return result;
  });
  const own = { fid, gen, promise };
  recovery = own;
  void promise.then(() => {
    if (recovery !== own) return;
    recovery = null;
    const stillDeferred = current(fid, gen) && !!historyLoad.value?.deferred && idle();
    if (!historyLoad.value?.deferred) idleRetries = null;
    if (terminalAlignment?.fid === fid && terminalAlignment.gen === gen) {
      terminalAlignment = null;
      if (stillDeferred) void recoverConversation(fid, gen);
      return;
    }
    // Every frame event carries a seq (kernel status, queue, background
    // artifacts), so a read can be deferred on a session where no turn will
    // ever end to realign it. Re-read a bounded number of times; the banner
    // and its Retry button remain for anything that keeps moving.
    if (stillDeferred) {
      if (idleRetries?.fid !== fid || idleRetries.gen !== gen) idleRetries = { fid, gen, left: IDLE_RETRIES };
      if (idleRetries.left > 0) {
        idleRetries.left -= 1;
        void recoverConversation(fid, gen);
      }
    }
  });
  return promise;
}

let transcriptLanguage: (() => void) | null = null;

/**
 * I18N-1: a running session in the new language, now. Its live turn is not in
 * the stored history yet, so a history read cannot repaint it: the view is
 * rebuilt as a reload builds it -- the transcript from history, the running
 * turn from its replay from the start, the Notebook, files and timeline from
 * fresh reads. The composer's draft is left alone and the queue is read again.
 */
function reopenInLanguage(fid: string): void {
  try {
    unsub(fid);
  } catch {
    /* no socket yet */
  }
  // `openConversation` rebuilds a view that is not this frame's (`rescoping`).
  openedFrameId.value = null;
  void openConversation(fid, project.value || null);
}

/**
 * SYNC-20: a language switch repaints the open conversation from its stored
 * history. The sidebar, composer and menus followed at once, but every card,
 * status line and button the transcript had drawn ("Reading … · 201 lines",
 * "Stopped by user", "Branch from this question", Continue, the action row)
 * kept the old language until a reload -- which is exactly this read.
 *
 * I18N-1: a running session waited for its turn to end, so for minutes the
 * transcript mixed both languages -- in the tab that switched, and in every
 * other tab, which follows the pick (`i18n/runtime.ts` storage listener) and
 * then drew each new card in the new language beside the old ones. A running
 * session is now rebuilt at once (`reopenInLanguage`). Idempotent; returns the
 * unbinding.
 */
export function bindTranscriptLanguage(): () => void {
  if (transcriptLanguage) return transcriptLanguage;
  let painted = LANG;
  const stopHook = onLanguageChange((lang) => {
    if (lang === painted) return;
    painted = lang;
    const fid = currentId.value;
    if (!fid) missing?.();
    if (!fid || openedFrameId.value !== fid) return;
    if (running.value) reopenInLanguage(fid);
    else void recoverConversation(fid);
  });
  transcriptLanguage = () => {
    stopHook();
    transcriptLanguage = null;
  };
  return transcriptLanguage;
}

/**
 * The session record behind an id the list does not show. `null` when there
 * is no such session (`GET /frames/{id}` answers `{}`, or 404 for one this
 * login may not see); `undefined` when the read itself failed, which is not
 * evidence either way, so the open proceeds as it always did.
 */
async function locateSession(
  fid: string,
): Promise<{ id: string; name?: string; task_summary?: string; project_id?: string | null } | null | undefined> {
  try {
    const raw = await apiGet(`/frames/${encodeURIComponent(fid)}`);
    if (raw && typeof raw === "object" && typeof (raw as { id?: unknown }).id === "string") {
      return raw as { id: string; name?: string; task_summary?: string; project_id?: string | null };
    }
    return null;
  } catch (error) {
    return error instanceof ApiError && error.status === 404 ? null : undefined;
  }
}

/** The message box and its button are off while there is no session here to send to. */
function setSending(on: boolean): void {
  if (typeof document === "undefined") return;
  for (const id of ["composer", "send-btn"]) {
    const node = document.getElementById(id) as HTMLButtonElement | null;
    if (node) node.disabled = !on;
  }
}

/** Draws the view of a session that is not there, once more for another language. Null when one is opened. */
let missing: (() => void) | null = null;

/**
 * A link to a session that does not exist, or one that was deleted in another
 * window: say so and offer the way back. No session is open then, so nothing on
 * the page -- the title, a menu, the side panel, an upload -- acts on one that
 * is not there.
 */
function showMissingSession(pid: string | null): void {
  holdDraft();
  currentId.value = null;
  historyLoad.value = null;
  closeMenu();
  renderSessions();
  keepDockPane("notebook");
  // The project may have been deleted with it, and the list in memory has only the first ones.
  const toProject = pid ? {
    open: () => { void openProject(pid).catch(() => showDashboard()); },
    there: apiGet(`/projects/${encodeURIComponent(pid)}`)
      .then((row) => (row as { project_id?: unknown } | null)?.project_id === pid, () => false),
  } : null;
  missing = () => {
    const host = messagesHost();
    if (host) host.innerHTML = "";
    _titleName.value = t("history.missing.title");
    setTitle(_titleName.value);
    renderMissingSession(host, { project: toProject, home: () => showDashboard() });
    keepLastingHint();
  };
  missing();
  setSending(false);
}

/**
 * After a loss of the connection. What was deleted meanwhile is not told again,
 * so the page asks whether the open session is still there.
 */
export async function leaveIfGone(): Promise<void> {
  const fid = currentId.value;
  if (fid && (await locateSession(fid)) === null) await leaveDeletedSession(fid, project.value, false);
}

/**
 * Open another conversation, or reload this one while preserving confirmed
 * content. `replaceUrl` is for routing: the address being resolved is
 * replaced rather than stacked under the one it resolves to. `gone`: it is not
 * there, so nobody has to be asked.
 */
export async function openConversation(
  fid: string, pid?: string | null, options?: { resetHistory?: boolean; replaceUrl?: boolean; gone?: boolean },
): Promise<HistoryLoadResult> {
  if (_branchConversationTimer.value != null) clearTimeout(_branchConversationTimer.value as ReturnType<typeof setTimeout>);
  missing = null;
  const previousFid = currentId.value;
  const switching = previousFid !== fid;
  // What is on screen can belong to another session even when `currentId`
  // already names this one: a new session is published before it is opened
  // (adoptCreatedFrame), so it looked like its own predecessor and kept the
  // previous session's Notebook cells, merged with its own. Home clears
  // `currentId` without clearing that state either.
  const shownFid = openedFrameId.value;
  const rescoping = switching || shownFid !== fid || !!options?.gone;
  if (previousFid && switching) unsub(previousFid);
  // With no current conversation, the one still shown (Home, a delete that
  // emptied the list) is released the same way, even when it is the one being
  // reopened: this read must not race its live events, and the `sub` at the
  // end then replays what arrived since, exactly as after a switch.
  else if (!previousFid && shownFid) unsub(shownFid);
  if (rescoping) {
    resetNotebookCellCaches(switching ? previousFid : shownFid, fid);
    // What starts in a session that is not open is not seen from here.
    forgetStopLine();
  }
  if (pid && pid !== project.value) {
    // The sidebar is now scoped to another project, so its confirmed rows are
    // for the old one. Clear them, or the `!sessions.value.length` test below
    // keeps them and never re-reads for this project.
    project.value = pid; _projArtFor.value = null; resetSessionDirectory();
  }
  const found = (sessions.value as Array<{ id?: string; project_id?: string }>).find((x) => x?.id === fid);
  navURL(framePath(fid, pid || project.value || found?.project_id), !!options?.replaceUrl);
  showWorkspace(); showConv(); renderProjMenu();
  if (isMobile()) setSidebar(true);
  ensureMessageDom();
  currentId.value = fid;
  cancelFramedRender();
  const directoryPending = sessionsLoading.value || foldersLoading.value;
  const gen = beginNavigation();
  // The previous generation's paging request can no longer publish or clear
  // its loading flag, including a background reopen of this same session.
  _msgEarlierLoading.value = false;
  removeEmptyHistoryDecoration();
  historyLoad.value = { ...incomplete(), fid, generation: gen, status: "loading", errors: {},
    deferred: !rescoping && !options?.resetHistory && !!historyLoad.value?.deferred };
  if (options?.resetHistory && !rescoping) {
    // Branch activation/revert changes which records are visible within the
    // same frame: messages, but also cells, artifacts, plan and dock state.
    // Its previous transcript cannot seed the replacement page, and the
    // execution-log merge keeps any local cell the server no longer lists.
    const host = messagesHost();
    if (host) host.innerHTML = "";
    if (liveStream.value) flushRender(liveStream.value as LiveStream, true);
    const tab = activeTab.value;
    resetSessionScoped();
    historyContent.value = null;
    historyMutation.value += 1;
    keepDockPane(tab);
  }
  if (rescoping) {
    const host = messagesHost();
    if (host) host.innerHTML = "";
    // The view is emptied, so this session's resume cursor no longer
    // describes what is on screen: text a running turn streamed before the
    // switch (or the trip Home) is gone, and resubscribing from that cursor
    // would not send it again. From zero the daemon replays the running
    // turn's live buffer, as for a fresh page load; an idle session's replay
    // is empty.
    delete _seqSeen.value[fid];
    closeTurnTicket(); resetSessionScoped();
    historyContent.value = null; historyMutation.value = 0; resetHistorySubmissions();
    enableComposer(true); setSending(true); hideCancel(); hint("");
    if (_resumeTimer.value != null) clearTimeout(_resumeTimer.value as ReturnType<typeof setTimeout>);
    showDockPane("notebook"); invalidateKernelCache();
    if (typeof document !== "undefined") {
      document.getElementById("compute-badge")?.remove();
      document.getElementById("compute-lost")?.remove();
      const viewer = document.getElementById("dock-viewer");
      if (viewer) viewer.innerHTML = "";
    }
    callLane("closeAnnotDraft"); callLane("closeAnnotPop"); callLane("updateAnnotBadge");
    callLane("edacTeardown"); callLane("_molTeardown"); renderDockTabs();
  }
  openedFrameId.value = fid;
  if (options?.gone) {
    showMissingSession(pid || project.value || null);
    return incomplete();
  }
  // Deliberately not awaited: a session must open even where the route is missing.
  void refreshComputeStatus(fid);
  if (!sessions.value.length || directoryPending) {
    try { await loadSessions(); } catch { /* history has its own independently reported reads */ }
    if (!current(fid, gen)) return obsolete();
  } else renderSessions();
  type SessionRow = { id?: string; name?: string; task_summary?: string; project_id?: string | null };
  let row: SessionRow | undefined = (sessions.value as SessionRow[]).find((x) => x?.id === fid);
  if (!row) {
    // Not in this project's list: a session nobody has used yet (the list
    // hides those), one that belongs to another project (a link with the
    // wrong project id), or no session at all (a stale or mistyped link).
    const located = await locateSession(fid);
    if (!current(fid, gen)) return obsolete();
    if (located === null) return openConversation(fid, pid, { ...options, gone: true });
    if (located?.project_id && located.project_id !== project.value) {
      // Put the address, the project name and the sidebar on the project the
      // session belongs to, instead of rendering it under one it is not in.
      project.value = located.project_id; _projArtFor.value = null; resetSessionDirectory();
      navURL(framePath(fid, located.project_id), true);
      renderProjMenu();
      try { await loadSessions(); } catch { /* the transcript still opens */ }
      if (!current(fid, gen)) return obsolete();
    }
    row = located || undefined;
  }
  _titleName.value = row?.name || row?.task_summary || t("conv.title.default");
  setTitle(_titleName.value);
  try {
    const fb = await apiGet(`/frames/${encodeURIComponent(fid)}/feedback`) as { feedback?: Record<string, unknown> };
    if (!current(fid, gen)) return obsolete();
    feedback.value = fb?.feedback || Object.create(null);
  } catch {
    if (!current(fid, gen)) return obsolete();
    if (rescoping) feedback.value = Object.create(null);
  }
  const result = await recoverConversation(fid, gen);
  if (!current(fid, gen)) return obsolete();
  callLane("loadArtifacts", fid); callLane("loadExecutionLog", fid); callLane("loadWorkbenchState", fid);
  // P0-2: manual Cells whose answer was lost before this page (re)opened.
  const replReceipts = Promise.resolve(callLane("reconcileReplReceipts", fid)).catch(() => {});
  void (async () => {
    try {
      await Promise.resolve(callLane("loadAnnotations", fid));
      if (current(fid, gen)) await Promise.resolve(callLane("reconcileLastAdmission", fid));
    } catch { /* annotation restoration is optional */ }
  })();
  try {
    const pj = await apiGet(`/frames/${encodeURIComponent(fid)}/plan`) as { plan?: unknown; status?: string };
    if (!current(fid, gen)) return obsolete();
    if (pj?.plan && pj.status && pj.status !== "discarded") renderPlanCard(pj.plan, pj.status);
  } catch {
    if (!current(fid, gen)) return obsolete();
  }
  if (!current(fid, gen)) return obsolete();
  try { sub(fid); } catch { /* no socket yet */ }
  // P0-2: subscribed, and the receipts read: the manual Cell the REPL still
  // waits for is checked against the queue. One that ended while this page
  // was not subscribed (a reload, another session) told nobody here; the
  // subscription's replay_end checks again (ws/handlers.ts).
  void replReceipts
    .then(() => (current(fid, gen) ? callLane("reconcilePendingRepl", fid) : undefined))
    .catch(() => {});
  return result;
}
