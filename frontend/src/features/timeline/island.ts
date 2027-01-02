/**
 * Imperative Action Timeline island.
 * Port of app.js:2920-5154: workbench load, overview SVG, virtualized
 * ledger (46px / overscan / signature reuse / translateY), inspector, and the
 * branch / recovery / context / security / delegation / compute panels. The
 * queue strip is in queue.ts.
 *
 * Components only supply #dock-timeline and a mount/unmount. This module owns
 * `_timelineView` identity and the window-exported function names.
 */

import { LANG, tOptional } from "../../i18n/runtime";
import {
  branchDisplayName,
  changedFilesText,
  checkpointLabel,
  deletedFilesText,
  kernelGapText,
  kernelOutcome,
  recoveryActionWords,
  restoreBranchKernel,
  stateGapText,
  switchedText,
  type KernelOutcome,
} from "../execution/branch";
import { isNoCheckpointText } from "../execution/conflict";
import { branchT, provenanceT } from "../execution/copy";
import { publicText } from "../scrub/scrub";
import { artifacts, artifactsFrameGeneration, artifactsFrameId } from "../../stores/artifacts";
import { pendingReplIdentity } from "../../stores/notebook";
import { _openGen, currentId } from "../../stores/session";
import { nbFindCell } from "../notebook/cells";
import {
  invalidateKernelCache,
  noteReplTerminal,
  runtimeStatusText,
  runtimeSummary,
  shortRuntime,
} from "../notebook/kernel";
import { nbRender } from "../notebook/scroll";
import {
  ACTION_TIMELINE_OVERSCAN,
  ACTION_TIMELINE_OVERVIEW_WIDTH,
  ACTION_TIMELINE_PAGE_SIZE,
  ACTION_TIMELINE_ROW_HEIGHT,
} from "../../stores/timeline";
import {
  api,
  ApiError,
  apiErrorText,
  dropHint,
  hint,
  hintRefusal,
  hintThroughReread,
  keepLastingHint,
  laneCall,
  optionalApi,
} from "./api";
import { $, bytes, el, ghostIconBtn, iconEl, svgElement } from "./dom";
import {
  ACTION_TIMELINE_BOTTOM_THRESHOLD,
  ACTION_TIMELINE_OVERVIEW_HEIGHT,
  ACTION_TIMELINE_OVERVIEW_HOVER_DELAY,
  ACTION_TIMELINE_TOP_THRESHOLD,
  actionTimelineEntryKey,
  actionTimelineLedgerEntries,
  actionTimelineOverviewModel,
  actionTimelineOverviewVisualExtent,
  actionTimelineSelectionOverlaps,
  latestActionTimelineAttempt,
  timelineCellTitle,
  timelineCost,
  timelineDurationValue,
  timelineEpochMs,
  timelineGroupDurationMs,
  timelineLocalClock,
  timelineOverviewExactDuration,
  timelineOverviewExactTime,
  timelineOverviewItemPaths,
  timelineOverviewTimeToX,
  timelineOverviewXToDomainTime,
  timelineOverviewXToTime,
  timelineTokenTotal,
} from "./model";
import { noteExecutionStarted, renderQueueStrip } from "./queue";
import { childFrameIfAsked, ROOT_ONLY_VIEWS } from "../sessions/frameKind";
import { S } from "./s";
import { ago, localDateTime } from "../chrome/dom";
import { askConfirm, askText } from "../chrome/dialog";
import { nbLabelT } from "../notebook/copy";
import {
  actionErrorText,
  computeCancelQuestion,
  computeCancelText,
  computeMayStillRun,
  computeReasonText,
  computeRecordsT,
  computeStatusText,
  restartDecisionTitle,
  sandboxMayBill,
  timelineStatusText,
  timelineT,
  workbenchT,
  workbenchWord,
} from "./copy";
import { stepTitleText } from "../send/step-title";

/**
 * The island's lookup: the dictionary, except where the Timeline's own table
 * replaces an English-in-Chinese or jargon label (I18N-1, `timelineT`).
 */
const t = timelineT;
import {
  branchUndoFromProjection,
  carryRevertPreview,
  keepUnchanged,
  mergeActionTimelines,
  RECOVERY_ACTION_IDS,
  sanitizeActionTimeline,
  sanitizeBranches,
  sanitizeContext,
  sanitizeDelegations,
  sanitizeExecutionQueue,
  computeTaskAnswer,
  computeTaskEnded,
  mergeComputeTaskPages,
  readComputeTaskPage,
  refreshFirstComputeTaskPage,
  updateComputeTask,
  sanitizeRecovery,
  sanitizeRecoveryActions,
  sanitizeRevertMutationResult,
  sanitizeRevertPreview,
  sanitizeSecurity,
  timelineOrdinal,
} from "./sanitize";
import type {
  ActionTimeline,
  ComputeTask,
  ComputeTaskFilter,
  ComputeTasks,
  ComputeTasksView,
  DelegationState,
  TimelineGroup,
} from "./types";

type View = any;
type Group = TimelineGroup & Record<string, any>;

/**
 * VIEW-1: an approval is waited for only while it is. The permission events
 * stay in a row's ledger after the decision, and an install the user had
 * declined still read "Permission Pause". The sanitized `permission` is
 * "state · scope"; a raw one is `{state, scope}`.
 */
function timelinePermissionPending(group: any): boolean {
  const permission = group && group.permission;
  const state =
    typeof permission === "string"
      ? permission.split("·")[0]
      : permission && typeof permission === "object"
        ? permission.state
        : "";
  const status = String((group && group.status) || "").toLowerCase();
  return String(state || "").trim().toLowerCase() === "pending" && ["pending", "running"].includes(status);
}

export function timelineKind(group: any): string {
  const kind = String((group && group.kind) || "").toLowerCase();
  // The permission events are the request's history, not the row's kind.
  const eventKinds = ((group && group.events) || [])
    .map((event: any) => String(event.type || "").toLowerCase())
    .filter((type: string) => !type.startsWith("permission_"))
    .join(" ");
  const latestAttempt = latestActionTimelineAttempt(group),
    linkedCell = latestAttempt && nbFindCell(latestAttempt.producing_cell_id);
  const language = String(
    group.language || (linkedCell && linkedCell.language) || "",
  ).toLowerCase();
  if (/final/.test(kind + " " + eventKinds)) return "finalize";
  // VIEW-1b: an approval decided across a restart is a record, not a pause.
  if (group && group.restart_decision && !timelinePermissionPending(group)) return "permission_record";
  if (/permission|approval/.test(kind) || timelinePermissionPending(group)) return "permission";
  if (/recover|restore|bootstrap/.test(kind + " " + eventKinds)) return "recovery";
  if (/delegat|subagent/.test(kind + " " + eventKinds)) return "delegate";
  if (/background|remote|compute|job/.test(kind + " " + eventKinds)) return "background";
  if (/dynamic/.test(kind + " " + eventKinds)) return "dynamic_tool";
  if (language === "r" || /\br\b|r_cell|rcode/.test(kind)) return "r";
  if (/code|python|cell/.test(kind)) return "python";
  if (/tool/.test(kind + " " + eventKinds)) return "native_tool";
  return "action";
}

/**
 * VIEW-1: the row's title in the chat's words. A tool batch's calls come as
 * the step cards' English titles ("Listing .", "Installing pydeseq2"),
 * translated by the chat's own table; anything else keeps its title.
 */
export function timelineGroupTitle(group: any): string {
  // VIEW-1b: a decision made after a restart, in the UI language and with
  // the tool's own name, not the server's English "…after restart: env_setup".
  const decision = group && group.restart_decision;
  if (decision && typeof decision === "object")
    return restartDecisionTitle(String(decision.decision || ""), String(decision.tool || ""));
  const steps: string[] = Array.isArray(group && group.step_titles)
    ? group.step_titles.filter((title: unknown) => typeof title === "string" && title)
    : [];
  if (steps.length) return steps.map((title) => stepTitleText(title)).join(" · ");
  // G-55: a Cell's row by the Cell's own title, never its first line of code.
  const cellTitle = timelineCellTitle(group, (id) => nbFindCell(id)?.title);
  if (cellTitle) return cellTitle;
  return (group && group.title) || t("timeline.kind." + timelineKind(group || {}));
}

function timelineKindIcon(kind: string): string {
  if (kind === "delegate") return "users";
  if (kind === "permission" || kind === "permission_record") return "lock";
  if (kind === "recovery") return "refresh";
  if (kind === "finalize") return "check";
  if (kind === "native_tool" || kind === "dynamic_tool") return "sliders";
  return "terminal";
}

export function rememberExecutionQueue(payload: unknown): any {
  S.executionQueue = keepUnchanged(S.executionQueue, sanitizeExecutionQueue(payload));
  const ticket = S.executionQueue.owner;
  S.executionIdentity = keepUnchanged(
    S.executionIdentity,
    ticket && ticket.execution_id && ticket.owner && ticket.owner.kind && ticket.owner.id
      ? { execution_id: ticket.execution_id, owner: { kind: ticket.owner.kind, id: ticket.owner.id } }
      : null,
  );
  renderQueueStrip();
  return S.executionQueue;
}

export function rememberExecutionState(event: any): void {
  const status = String((event && event.status) || "").toLowerCase();
  const identity =
    event && event.execution_id && event.owner && event.owner.kind && event.owner.id
      ? {
          execution_id: publicText(event.execution_id, 96),
          owner: {
            kind: publicText(event.owner.kind, 48),
            id: publicText(event.owner.id, 96),
          },
        }
      : null;
  // A queued bubble whose execution started is not a dropped one (queue.ts).
  if (identity && ["running", "finalizing", "completed", "failed"].includes(status))
    noteExecutionStarted(identity.execution_id);
  if (identity && ["running", "finalizing"].includes(status)) S.executionIdentity = identity;
  else if (identity && status === "queued" && !S.executionIdentity)
    S.executionIdentity = identity;
  if (
    S.executionIdentity &&
    event &&
    event.execution_id === S.executionIdentity.execution_id &&
    ["completed", "failed", "cancelled"].includes(status)
  )
    S.executionIdentity = null;
  // P0-2: a manual Cell can end before its 202 names it, when there is no id
  // yet to match below; the REPL looks here when it adopts the id.
  if (identity && identity.owner.kind === "user_repl" && ["completed", "failed", "cancelled"].includes(status))
    noteReplTerminal(event.execution_id);
  const pending = pendingReplIdentity.value as any;
  if (
    pending &&
    event &&
    event.execution_id === pending.execution_id &&
    ["completed", "failed", "cancelled"].includes(status)
  ) {
    const frameId = pending.frame_id;
    pendingReplIdentity.value = null;
    invalidateKernelCache();
    if (S.currentId === frameId) {
      const loadLog = laneCall("loadExecutionLog", frameId);
      if (loadLog && typeof (loadLog as Promise<unknown>).catch === "function") {
        (loadLog as Promise<unknown>).catch(() => {});
      }
      laneCall("loadArtifacts", frameId);
      scheduleWorkbenchRefresh();
      // No window name: `scheduleNotebookRender` was never assigned, so the
      // Notebook kept its busy REPL row until something else repainted it.
      nbRender();
    }
  }
}

export function mergeDelegationChildEvent(m: any): void {
  const child = m && m.child && typeof m.child === "object" ? m.child : null;
  if (!child || !child.child_id) return;
  const clean = sanitizeDelegations({ children: [child] }).children[0];
  if (!clean) return;
  const state: DelegationState =
    S.delegationState &&
    typeof S.delegationState === "object" &&
    Array.isArray(S.delegationState.children)
      ? S.delegationState
      : {
          root_frame_id: publicText(m.root_frame_id, 96),
          initialized: true,
          budget: null,
          stats: { total: 0, pending: 0, running: 0, done: 0, failed: 0, stopped: 0 },
          children: [],
        };
  // A new state object (and children array): writing back the mutated one
  // would not notify anything subscribed to delegationState.
  const at = state.children.findIndex((item) => item.child_id === clean.child_id);
  const children =
    at >= 0
      ? state.children.map((item, index) => (index === at ? Object.assign({}, item, clean) : item))
      : state.children.concat(clean);
  const stats: DelegationState["stats"] = {
    total: children.length,
    pending: 0,
    running: 0,
    done: 0,
    failed: 0,
    stopped: 0,
  };
  children.forEach((item) => {
    const key = String(item.status || "");
    const bag = stats as Record<string, number>;
    if (Object.prototype.hasOwnProperty.call(bag, key)) bag[key] = (bag[key] || 0) + 1;
  });
  S.delegationState = { ...state, children, stats };
}

export function actionTimelineBranchScope(
  timeline: any = S.actionTimeline,
  groups: any[] | null = null,
): string {
  const items = groups || ((timeline && timeline.groups) || []);
  return publicText(
    (timeline && timeline.branch_id) || (items[0] && items[0].branch_id) || S.currentId,
    96,
  );
}

export function actionTimelineRootScope(timeline: any = S.actionTimeline): string {
  return publicText((timeline && timeline.root_frame_id) || S.currentId, 96);
}

function actionTimelineHistoryIsLoading(timeline: any = S.actionTimeline): boolean {
  const loading = S._timelineHistoryLoading;
  return (
    !!loading &&
    loading.frameId === S.currentId &&
    loading.branchId === actionTimelineBranchScope(timeline)
  );
}

export async function loadEarlierActionTimeline(): Promise<void> {
  const id = S.currentId,
    timeline = S.actionTimeline;
  const branchId = actionTimelineBranchScope(timeline);
  if (!id || !timeline || !branchId || !timeline.has_more_before || S._timelineHistoryLoading)
    return;
  const first = timelineOrdinal(timeline.first_ordinal);
  if (first == null || first < 0) return;
  const request = (S._timelineHistoryReq = (S._timelineHistoryReq || 0) + 1);
  const loading = { frameId: id, branchId, firstOrdinal: first };
  S._timelineHistoryLoading = loading;
  delete S.workbenchErrors.timelineHistory;
  if (S.activeTab === "timeline") syncActionTimelineHistoryState();
  try {
    const page = await api(
      `/frames/${encodeURIComponent(id)}/action-timeline?before_ordinal=${first}&limit=${ACTION_TIMELINE_PAGE_SIZE}&branch_id=${encodeURIComponent(branchId)}`,
    );
    const current = S.actionTimeline,
      incoming = sanitizeActionTimeline(page);
    if (
      request !== S._timelineHistoryReq ||
      id !== S.currentId ||
      actionTimelineBranchScope(current) !== branchId ||
      (incoming.branch_id && incoming.branch_id !== branchId)
    )
      return;
    const view = S._timelineView;
    const matchingView =
      view &&
      view.scroll &&
      view.rootFrameId === actionTimelineRootScope(current) &&
      view.branchId === branchId;
    const prependSnapshot =
      S.activeTab === "timeline" && matchingView
        ? {
            node: view.scroll,
            scrollHeight: view.scroll.scrollHeight,
            scrollTop: view.scroll.scrollTop,
            followTail:
              actionTimelineBottomDistance(view) <= ACTION_TIMELINE_BOTTOM_THRESHOLD,
          }
        : null;
    const pendingPrependRestore =
      S.activeTab !== "timeline" && matchingView
        ? actionTimelineFilterScrollSnapshot(view)
        : null;
    S.actionTimeline = mergeActionTimelines(current, incoming, "before");
    if (S.activeTab === "timeline")
      updateActionTimelineLedger({ direction: "before", prependSnapshot });
    else if (pendingPrependRestore) view.pendingPrependRestore = pendingPrependRestore;
  } catch (error) {
    if (
      request === S._timelineHistoryReq &&
      id === S.currentId &&
      actionTimelineBranchScope() === branchId
    ) {
      S.workbenchErrors.timelineHistory = publicText(
        (error as { message?: string }) && (error as { message?: string }).message,
        240,
      );
    }
  } finally {
    if (
      request === S._timelineHistoryReq &&
      id === S.currentId &&
      S._timelineHistoryLoading === loading
    ) {
      S._timelineHistoryLoading = null;
      if (S.activeTab === "timeline") syncActionTimelineHistoryState();
    }
  }
}

/* --- C2: the remote-task list is its own read (PLAN §6 C2 / appendix B.1) --
 *
 * `optionalApi` turns a failed workbench read into `undefined`; for this part
 * that used to render as "no tasks" and could keep another session's rows.
 * `S.computeTasks` is the view state the plan names: `null` (unknown / not
 * loaded), `{status:"ok", fid, state, data, nextCursor}` or
 * `{status:"error", fid, state, error, stale?}`. The transient in-flight flags
 * below are not part of that contract — they only pick the loading / load-more
 * rendering.
 */
let computeTasksSeq = 0;
let computeTasksLoading = false;
let computeTasksLoadingMore = false;
/** A failed "load more": page 1 is still a successful read, so it stays `ok`. */
let computeTasksMoreError = "";
type ComputeTasksScope = { fid: string; state: ComputeTaskFilter };
/**
 * The list the user is looking at: one object per opened session and chosen
 * filter. It is known before the first page arrives, so a reread follows the
 * filter just chosen; and a refresh or cancel that took it along can tell,
 * when its answer comes, whether that list is still the one on screen.
 */
let computeTasksScope: ComputeTasksScope | null = null;
/** Counts what was written into the list, so an answer knows it was overtaken. */
let computeTasksWrites = 0;
/**
 * The end state of each job that a list or an answer has shown as ended. A job
 * never leaves its end state, so this holds for as long as the page is open:
 * once the row is gone, on another branch and in another session too.
 */
const computeTasksEnds = new Map<string, string>();
type ComputeWord = { text: string; warning: boolean };
/** What the status line was last told about a job, and what it would be told now. */
let computeTaskSaid: (ComputeWord & { jobId: string; again: () => ComputeWord }) | null = null;
/** Jobs with a request on its way. A repaint builds new buttons from these. */
const computeRefreshInFlight = new Set<string>();
const computeCancelInFlight = new Set<string>();
/** Jobs whose cancel is being asked about, before any request. */
const computeCancelAsking = new Set<string>();

function computeTasksPath(
  fid: string,
  state: ComputeTaskFilter,
  cursor: string | null,
): string {
  const query = new URLSearchParams();
  if (state === "live") query.set("state", "live");
  if (cursor) query.set("cursor", cursor);
  const suffix = query.toString();
  return `/frames/${encodeURIComponent(fid)}/compute/tasks${suffix ? "?" + suffix : ""}`;
}

/** Only a view that belongs to the open session may render. */
function computeTasksForCurrent(): ComputeTasksView | null {
  const view = S.computeTasks as ComputeTasksView | null;
  return view && view.fid === S.currentId ? view : null;
}

function computeTasksFilterFor(fid: string | null): ComputeTaskFilter {
  return computeTasksScope && computeTasksScope.fid === fid ? computeTasksScope.state : "all";
}

/** The pages read last for this list, also after a later read failed. */
function heldComputeTasks(
  fid: string,
  state: ComputeTaskFilter,
): { data: ComputeTasks; at: number; pages: number } | null {
  const view = S.computeTasks as ComputeTasksView | null;
  if (!view || view.fid !== fid || view.state !== state) return null;
  const held = view.status === "ok" ? view : view.stale;
  return held ? { data: held.data, at: held.at ?? 0, pages: held.pages ?? 1 } : null;
}

function scheduleComputeTasksRender(): void {
  if (S.activeTab === "timeline") scheduleActionTimelineRender();
}

/** Session reset: drop the view and retire any in-flight read. */
export function resetComputeTasks(): void {
  computeTasksSeq += 1;
  computeTasksLoading = false;
  computeTasksLoadingMore = false;
  computeTasksMoreError = "";
  computeTasksScope = null;
  S.computeTasks = null;
}

/** Tests give the same few ids to other jobs. */
export function resetComputeTaskEndsForTests(): void {
  computeTasksEnds.clear();
}

function noteComputeTaskEnds(tasks: ComputeTask[]): void {
  for (const task of tasks) if (computeTaskEnded(task)) computeTasksEnds.set(task.job_id, task.status);
}

function computeTasksSectionKey(): string {
  const view = computeTasksForCurrent();
  return [
    String(S.currentId),
    view ? view.fid : "",
    computeTasksFilterFor(S.currentId),
    view ? view.status : "",
    view && view.status === "error" ? view.error : "",
    view && view.status === "error" && view.stale ? identityKey(view.stale.data) : "",
    view && view.status === "ok" ? identityKey(view.data) : "",
    computeTasksLoading ? "loading" : "",
    computeTasksLoadingMore ? "more" : "",
    computeTasksMoreError,
    [...computeRefreshInFlight].join(","),
    [...computeCancelInFlight].join(","),
  ].join("|");
}

/**
 * Read one page of the session's remote-task record. Never `optionalApi`: a
 * 503, a network failure or any other non-2xx becomes `{status:"error"}`, and
 * a previous success for the same session/filter is kept aside as `stale`
 * instead of being replaced by "no tasks". An answer without a list is such a
 * failure too. `cursor` appends the next page; session, filter and a monotonic
 * request token own the answer.
 *
 * A same-scope first-page reread (every workbench refresh) refreshes the rows
 * it read and keeps the older rows a "load more" already appended, so a
 * background refresh never takes the user back to page one, unless the
 * service says that the first page is now the whole list.
 */
async function readComputeTasks(
  fid: string,
  state: ComputeTaskFilter,
  cursor: string | null = null,
): Promise<void> {
  if (!fid || fid !== S.currentId) return;
  const append = cursor != null;
  const seq = ++computeTasksSeq;
  const previous = S.computeTasks as ComputeTasksView | null;
  const sameScope = !!previous && previous.fid === fid && previous.state === state;
  if (computeTasksScope?.fid !== fid || computeTasksScope.state !== state)
    computeTasksScope = { fid, state };
  // Switching session or filter starts from unknown; a same-scope reread keeps
  // the held page visible until the answer arrives.
  if (!append && !sameScope) S.computeTasks = null;
  computeTasksMoreError = "";
  if (append) computeTasksLoadingMore = true;
  else computeTasksLoading = true;
  scheduleComputeTasksRender();
  const writes = computeTasksWrites;
  try {
    const payload = await api(computeTasksPath(fid, state, cursor));
    if (seq !== computeTasksSeq || fid !== S.currentId) return;
    const read = readComputeTaskPage(payload);
    if (!read) throw new Error(computeRecordsT("compute.recordsBroken"));
    // A refresh or cancel answered while this page was on its way: the page
    // may show that job as it was before.
    const overlapped = writes !== computeTasksWrites;
    const held = heldComputeTasks(fid, state);
    let data = read.page;
    let pages = 1;
    if (held && append) {
      data = mergeComputeTaskPages(held.data, read.page, overlapped);
      pages = held.pages + 1;
    } else if (held) {
      pages = read.whole ? 1 : held.pages;
      data = refreshFirstComputeTaskPage(held.data, read.page, {
        onePage: pages === 1,
        overlapped,
      });
    }
    computeTasksWrites += 1;
    S.computeTasks = {
      status: "ok",
      fid,
      state,
      data,
      nextCursor: data.next_cursor,
      pages,
      at: Date.now(),
    };
    noteComputeTaskEnds(data.tasks);
    reviseComputeTaskWord();
  } catch (error) {
    if (seq !== computeTasksSeq || fid !== S.currentId) return;
    const view = computeTasksForCurrent();
    if (append && view?.status === "ok" && view.state === state) {
      // The page already shown was read successfully; only the next one failed.
      computeTasksMoreError = apiErrorText(error);
      return;
    }
    // The last successful read survives repeated failures, with the time it
    // was actually read rather than the time it stopped being refreshable.
    const stale = heldComputeTasks(fid, state);
    S.computeTasks = {
      status: "error",
      fid,
      state,
      error: apiErrorText(error),
      ...(stale ? { stale } : {}),
    };
  } finally {
    if (seq === computeTasksSeq) {
      computeTasksLoading = false;
      computeTasksLoadingMore = false;
    }
    scheduleComputeTasksRender();
  }
}

/** Workbench load / explicit refresh: first page of the current filter. */
export function loadComputeTasks(fid: string): Promise<void> {
  if (!fid) return Promise.resolve();
  return readComputeTasks(fid, computeTasksFilterFor(fid));
}

/** The workbench projections, each read from its own endpoint. */
export const WORKBENCH_PARTS = [
  "timeline",
  "execution",
  "branches",
  "context",
  "security",
  "delegations",
  "recovery",
  "recoveryActions",
  "computeTasks",
] as const;
export type WorkbenchPart = (typeof WORKBENCH_PARTS)[number];

let workbenchLoadsInFlight = 0;

/**
 * R1-UIA-22: the open frame, when the workbench read found it a sub-agent's
 * (R1-UIC-13). Create checkpoint, fork, activate, revert and the recovery
 * actions all belong to the session: on a child each could only be refused
 * (`not_a_session_root`, and a 500 for a fresh restart), and the branch panel
 * said "no branch or checkpoint information yet" as though one might come.
 */
let childFrameOpen: string | null = null;

function onChildFrame(): boolean {
  return !!S.currentId && childFrameOpen === S.currentId;
}

export async function loadWorkbenchState(
  id: string | null,
  force = false,
  parts: readonly WorkbenchPart[] = WORKBENCH_PARTS,
): Promise<void> {
  if (!id || id !== S.currentId) return;
  const wanted = new Set(parts);
  // Only a read of everything is "the" workbench load that the loading flag,
  // the empty-state text and non-forced callers wait on.
  const full = WORKBENCH_PARTS.every((part) => wanted.has(part));
  if (!force && full && S._workbenchLoading === id) return;
  const request = (S._workbenchReq = (S._workbenchReq || 0) + 1);
  if (full) S._workbenchLoading = id;
  workbenchLoadsInFlight += 1;
  try {
    const base = `/frames/${id}`;
    // R1-UIC-13: a sub-agent's frame has no views of its own here (404).
    const child = await childFrameIfAsked(id);
    const rootOnly: readonly string[] = ROOT_ONLY_VIEWS;
    const read = (part: WorkbenchPart, paths: string[]) =>
      wanted.has(part) && !(child && rootOnly.includes(part)) ? optionalApi(paths) : Promise.resolve(null);
    const [
      timeline,
      execution,
      branches,
      context,
      security,
      delegation,
      recovery,
      recoveryActions,
    ] = await Promise.all([
      read("timeline", [base + `/action-timeline?limit=${ACTION_TIMELINE_PAGE_SIZE}`]),
      read("execution", [base + "/execution-queue", base + "/execution"]),
      read("branches", [base + "/branches?outline=1"]),
      read("context", [base + "/context"]),
      read("security", [base + "/security"]),
      read("delegations", [base + "/delegations"]),
      read("recovery", [base + "/recovery"]),
      read("recoveryActions", [base + "/recovery/actions"]),
      // A dedicated read, not `read()`: its failure is a visible "records
      // unavailable", and its state lives in the controller above.
      wanted.has("computeTasks") ? loadComputeTasks(id) : Promise.resolve(),
    ]);
    if (request !== S._workbenchReq || id !== S.currentId) return;
    if (full) S._workbenchLoading = null;
    childFrameOpen = child ? id : null;
    if (timeline)
      S.actionTimeline = mergeActionTimelines(
        S.actionTimeline,
        sanitizeActionTimeline(timeline),
        "latest",
      );
    if (execution) rememberExecutionQueue(execution);
    // What did not change keeps its object, so nothing keyed on it is rebuilt.
    if (branches) {
      S.branchState = keepUnchanged(
        S.branchState,
        carryRevertPreview(S.branchState, sanitizeBranches(branches)),
      );
      S.branchUndo = keepUnchanged(S.branchUndo, branchUndoFromProjection(S.branchState));
    }
    if (context) S.contextState = keepUnchanged(S.contextState, sanitizeContext(context));
    if (security) S.securityState = keepUnchanged(S.securityState, sanitizeSecurity(security));
    if (delegation)
      S.delegationState = keepUnchanged(S.delegationState, sanitizeDelegations(delegation));
    if (recovery) S.recoveryState = keepUnchanged(S.recoveryState, sanitizeRecovery(recovery));
    if (recoveryActions)
      S.recoveryActions = keepUnchanged(
        S.recoveryActions,
        sanitizeRecoveryActions(recoveryActions),
      );
    if (S.activeTab === "timeline") scheduleActionTimelineRender();
    if (S.activeTab === "notebook") laneCall("renderNotebook");
  } finally {
    workbenchLoadsInFlight -= 1;
    if (!workbenchLoadsInFlight) refreshAfterWorkbenchLoad();
  }
}

/**
 * Scheduled refreshes. Every relevant socket event (and every finished cell)
 * asks for one; they used to re-read all nine endpoints each time, on top of
 * any read still in flight. Requests now accumulate the parts they need until
 * the timer fires, and a refresh due while a read is in flight waits for it.
 * The timer stays in S._workbenchTimer, so clearing it (a session reset)
 * still cancels the refresh.
 */
let pendingWorkbenchParts: Set<WorkbenchPart> | null = null;
let pendingWorkbenchScope = "";
let workbenchRefreshAfterLoad: { parts: Set<WorkbenchPart>; generation: number } | null = null;

export function scheduleWorkbenchRefresh(
  delay = 180,
  parts: readonly WorkbenchPart[] = WORKBENCH_PARTS,
): void {
  // Parts asked for before a full read (which served them) or a session
  // reset (which cleared their timer and voided them) are not carried over.
  const scope = String(S.currentId) + "#" + String(S._workbenchReq || 0);
  const pending =
    pendingWorkbenchParts && pendingWorkbenchScope === scope
      ? pendingWorkbenchParts
      : new Set<WorkbenchPart>();
  parts.forEach((part) => pending.add(part));
  pendingWorkbenchParts = pending;
  pendingWorkbenchScope = scope;
  clearTimeout(S._workbenchTimer);
  S._workbenchTimer = setTimeout(runScheduledWorkbenchRefresh, delay);
}

function runScheduledWorkbenchRefresh(): void {
  const parts = pendingWorkbenchParts || new Set<WorkbenchPart>(WORKBENCH_PARTS);
  pendingWorkbenchParts = null;
  if (workbenchLoadsInFlight) {
    const follow = workbenchRefreshAfterLoad
      ? workbenchRefreshAfterLoad.parts
      : new Set<WorkbenchPart>();
    parts.forEach((part) => follow.add(part));
    workbenchRefreshAfterLoad = { parts: follow, generation: S._workbenchReq };
    return;
  }
  void loadWorkbenchState(S.currentId, true, [...parts]);
}

function refreshAfterWorkbenchLoad(): void {
  const follow = workbenchRefreshAfterLoad;
  workbenchRefreshAfterLoad = null;
  // A newer full read, or a session reset, since it was asked for covers it.
  if (follow && follow.generation === S._workbenchReq)
    scheduleWorkbenchRefresh(0, [...follow.parts]);
}

export function scheduleConversationResync(fid: string, delay = 120, resetHistory = false): void {
  clearTimeout(S._branchConversationTimer);
  S._branchConversationTimer = setTimeout(() => {
    if (S.currentId !== fid) return;
    if (resetHistory) laneCall("openConversation", fid, S.project, { resetHistory: true });
    else laneCall("openConversation", fid, S.project);
  }, delay);
}

export function scheduleBranchConversationResync(fid: string, delay = 120): void {
  scheduleConversationResync(fid, delay, true);
}

function runtimeSummaryNode(compact = false, runtime = runtimeSummary()): HTMLElement {
  const root = el("div", "runtime-summary" + (compact ? " compact" : ""));
  // The Notebook badge's words: "not started" / "exited" / "stopped" rather
  // than "Ended · view only" for a kernel that never ran.
  const state = el("span", "runtime-state " + runtime.status, runtimeStatusText(runtime.status));
  root.appendChild(state);
  const item = (key: string, value: string, title?: string, parent: HTMLElement = root) => {
    const chip = el("span", "runtime-chip");
    chip.appendChild(el("span", "runtime-key", t(key)));
    const val = el("span", "runtime-val", value);
    if (title) val.title = publicText(title, 160);
    chip.appendChild(val);
    parent.appendChild(chip);
  };
  // In words: who is using the kernel and what is queued. The branch,
  // generation, revision and job ids are diagnostics (NAV-6): they sit under
  // a closed "Technical details".
  if (runtime.owner) item("runtime.owner", nbLabelT("nb.owner." + runtime.owner));
  if (runtime.queue) item("runtime.queue", String(runtime.queue));
  if (runtime.viewOnly && runtime.trustState === "quarantined")
    item("runtime.trust", t("runtime.trust.quarantined"));
  const ids = el("details", "runtime-ids");
  ids.appendChild(el("summary", null, workbenchT("wb.details")));
  item("runtime.branch", shortRuntime(runtime.branch), runtime.branch, ids);
  item("runtime.python", shortRuntime(runtime.python), runtime.python, ids);
  item("runtime.r", shortRuntime(runtime.r), runtime.r, ids);
  item(
    "runtime.revision",
    runtime.revision == null ? t("runtime.none") : "S" + runtime.revision,
    undefined,
    ids,
  );
  item(
    "runtime.owner",
    runtime.owner
      ? runtime.owner + (runtime.ownerId ? " · " + shortRuntime(runtime.ownerId) : "")
      : t("runtime.none"),
    runtime.ownerId,
    ids,
  );
  detailsKey(ids, "runtime-ids");
  root.appendChild(ids);
  return root;
}

function timelineMeta(label: string, value: any): HTMLElement | null {
  if (value == null || value === "" || (Array.isArray(value) && !value.length)) return null;
  const row = el("div", "timeline-meta");
  row.appendChild(el("span", "timeline-meta-key", label));
  const values = Array.isArray(value) ? value : [value];
  const body = el("span", "timeline-meta-value");
  values.slice(0, 24).forEach((item) =>
    body.appendChild(el("span", "timeline-pill", publicText(item, 160))),
  );
  row.appendChild(body);
  return row;
}

function actionTimelineDetails(group: Group): any {
  const latest = latestActionTimelineAttempt(group);
  const resources: string[] = [],
    artifacts: string[] = [];
  (group.events || []).forEach((event: any) => {
    (event.resource_keys || []).forEach((value: string) => {
      if (!resources.includes(value)) resources.push(value);
    });
    (event.artifacts || []).forEach((value: string) => {
      if (!artifacts.includes(value)) artifacts.push(value);
    });
  });
  return {
    latest,
    resources,
    artifacts,
    owner: group.owner || "",
    permission:
      group.permission ||
      (group.events || []).map((event: any) => event.side_effect_class).filter(Boolean),
    replay: group.replay_policy || (latest && latest.replayed_from_cell_id ? "replayed" : "original"),
    duration: timelineDurationValue(timelineGroupDurationMs(group)),
    tokens: t(
      "timeline.tokensValue",
      (group.usage || {}).input_tokens || 0,
      (group.usage || {}).output_tokens || 0,
    ),
    cost: timelineCost(group.cost),
  };
}

function appendActionTimelineDetails(container: HTMLElement, group: Group): any {
  const details = actionTimelineDetails(group);
  [
    timelineMeta(t("timeline.owner"), details.owner),
    timelineMeta(t("timeline.permission"), details.permission),
    timelineMeta(t("timeline.resources"), details.resources),
    timelineMeta(t("timeline.artifacts"), details.artifacts),
    timelineMeta(t("timeline.generation"), details.latest && details.latest.generation_id),
    timelineMeta(t("timeline.replay"), details.replay),
    timelineMeta(t("timeline.duration"), details.duration),
    timelineMeta(t("timeline.tokens"), details.tokens),
    timelineMeta(t("timeline.cost"), details.cost),
  ]
    .filter(Boolean)
    .forEach((node) => container.appendChild(node as Node));
  if (details.latest && details.latest.error)
    container.appendChild(el("div", "timeline-error", details.latest.error));
  return details;
}

/** app.js:3542. One action group as a card: the project research Timeline's rows. */
export function actionTimelineCard(group: Group): HTMLElement {
  const kind = timelineKind(group),
    status = String(group.status || "completed").toLowerCase();
  const card = el("article", "timeline-card kind-" + kind + " status-" + status);
  card.setAttribute("data-action-kind", kind);
  const head = el("div", "timeline-card-head");
  const kindLabel = el("span", "timeline-kind");
  kindLabel.appendChild(iconEl(timelineKindIcon(kind), 14));
  kindLabel.appendChild(el("span", null, t("timeline.kind." + kind)));
  head.appendChild(kindLabel);
  head.appendChild(
    el("span", "timeline-status " + status, timelineStatusText(publicText(status || "completed", 32))),
  );
  card.appendChild(head);
  card.appendChild(el("div", "timeline-card-title", timelineGroupTitle(group)));
  appendActionTimelineDetails(card, group);
  return card;
}

function actionTimelineInspector(group: Group): HTMLElement {
  const kind = timelineKind(group),
    status = String(group.status || "completed").toLowerCase();
  const panel = el("section", "timeline-inspector kind-" + kind + " status-" + status);
  panel.id = "timeline-action-inspector";
  panel.dataset.groupId = group.group_id;
  panel.setAttribute("role", "region");
  panel.setAttribute("aria-labelledby", "timeline-inspector-label");
  const inspectorHead = el("div", "timeline-inspector-head");
  const inspectorLabel = el("div", "timeline-inspector-label", t("timeline.inspector"));
  inspectorLabel.id = "timeline-inspector-label";
  inspectorHead.appendChild(inspectorLabel);
  const close = ghostIconBtn("x", t("timeline.inspector.close"));
  close.setAttribute("aria-label", t("timeline.inspector.close"));
  close.onclick = (event) => {
    event.stopPropagation();
    S._timelineRestoreFocusGroupId = group.group_id;
    S.actionTimelineSelectedGroupId = null;
    S.actionTimelineSelectedBranchId = null;
    updateActionTimelineLedger();
  };
  inspectorHead.appendChild(close);
  panel.appendChild(inspectorHead);
  const cardHead = el("div", "timeline-card-head");
  const kindLabel = el("span", "timeline-kind");
  kindLabel.appendChild(iconEl(timelineKindIcon(kind), 14));
  kindLabel.appendChild(el("span", null, t("timeline.kind." + kind)));
  cardHead.appendChild(kindLabel);
  cardHead.appendChild(
    el("span", "timeline-status " + status, timelineStatusText(publicText(status || "completed", 32))),
  );
  panel.appendChild(cardHead);
  panel.appendChild(el("div", "timeline-card-title", timelineGroupTitle(group)));
  appendActionTimelineDetails(panel, group);
  appendActionTimelineTimingDetails(panel, group);
  (panel as any)._timelineGroup = group;
  (panel as any)._timelineLanguage = LANG;
  return panel;
}

function appendActionTimelineTimingDetails(container: HTMLElement, group: Group): void {
  const attempt = latestActionTimelineAttempt(group);
  if (!attempt || timelineEpochMs(attempt.allocated_at) == null) return;
  [
    timelineMeta(t("timeline.overview.allocated"), timelineOverviewExactTime(attempt.allocated_at)),
    timelineMeta(t("timeline.overview.started"), timelineOverviewExactTime(attempt.started_at)),
    timelineMeta(t("timeline.overview.response"), timelineOverviewExactTime(attempt.response_at)),
    timelineMeta(t("timeline.overview.finished"), timelineOverviewExactTime(attempt.finished_at)),
    timelineMeta(
      t("timeline.overview.queue"),
      timelineOverviewExactDuration(attempt.allocated_at, attempt.started_at),
    ),
    timelineMeta(
      t("timeline.overview.ttft"),
      timelineOverviewExactDuration(attempt.started_at, attempt.response_at),
    ),
    timelineMeta(
      t("timeline.overview.decode"),
      timelineOverviewExactDuration(attempt.response_at, attempt.finished_at),
    ),
  ]
    .filter(Boolean)
    .forEach((node) => container.appendChild(node as Node));
}

function normalizeActionTimelineSearch(value: unknown): string {
  return String(value || "").trim().toLocaleLowerCase();
}

function actionTimelineSearchDocument(group: Group): string {
  const kind = timelineKind(group || {});
  const fields = [
    group && group.title,
    group && timelineGroupTitle(group),
    group && group.kind,
    kind,
    t("timeline.kind." + kind),
  ];
  ((group && group.events) || []).forEach((event: any) => {
    (event.resource_keys || []).forEach((value: string) => fields.push(value));
    (event.artifacts || []).forEach((value: string) => fields.push(value));
  });
  return fields
    .filter((value) => value != null && value !== "")
    .map((value) => String(value).toLocaleLowerCase())
    .join("\u0000");
}

function syncActionTimelineSearchIndex(view: View, groups: Group[]): void {
  const previous = view.searchIndex || new Map(),
    next = new Map();
  groups.forEach((group) => {
    const cached = previous.get(group.group_id);
    next.set(
      group.group_id,
      cached && cached.group === group && cached.lang === LANG
        ? cached
        : { group, lang: LANG, text: actionTimelineSearchDocument(group) },
    );
  });
  view.searchIndex = next;
}

function searchActionTimelineGroups(view: View, groups: Group[]): Group[] {
  syncActionTimelineSearchIndex(view, groups);
  if (!view.searchNeedle) return groups;
  return groups.filter((group) => {
    const indexed = view.searchIndex.get(group.group_id);
    return !!indexed && indexed.text.includes(view.searchNeedle);
  });
}

function filteredActionTimelineGroups(view: View, groups: Group[]): Group[] {
  const selection = view && view.overview && view.overview.selection;
  if (!selection) return groups;
  return groups.filter((group) =>
    actionTimelineSelectionOverlaps(
      view.overview.model.byId.get(group.group_id),
      selection,
      group,
    ),
  );
}

function actionTimelineLiveScrollTop(view: View): number {
  return view.scroll.clientHeight > 0 ? view.scroll.scrollTop : view.scrollTop;
}

function actionTimelineHeaderHeight(view: View): number {
  const measured = view.thead.offsetHeight;
  if (measured > 0) {
    view.headerHeight = measured;
    return measured;
  }
  return view.headerHeight || 30;
}

function actionTimelineFilterScrollSnapshot(view: View): any {
  const headerHeight = actionTimelineHeaderHeight(view),
    scrollTop = actionTimelineLiveScrollTop(view);
  const entries = view.entries || [],
    index = Math.max(
      0,
      Math.min(
        entries.length - 1,
        Math.floor(Math.max(0, scrollTop - headerHeight) / ACTION_TIMELINE_ROW_HEIGHT),
      ),
    );
  const entry = entries[index];
  return {
    entryKey: actionTimelineEntryKey(entry),
    groupId: entry && entry.type === "group" ? entry.group.group_id : null,
    turnId: entry && (entry.turnId || (entry.group && entry.group.turn_id)),
    offset: scrollTop - (headerHeight + index * ACTION_TIMELINE_ROW_HEIGHT),
    followTail: view.followTail,
  };
}

function clearActionTimelineOverviewHover(view: View): void {
  const overview = view && view.overview;
  if (!overview) return;
  if (overview.hoverTimer) clearTimeout(overview.hoverTimer);
  if (overview.hoverLeaveTimer) clearTimeout(overview.hoverLeaveTimer);
  overview.hoverTimer = 0;
  overview.hoverLeaveTimer = 0;
  overview.tooltipHovered = false;
  overview.hoverCandidateId = null;
  overview.hoverGroupId = null;
  overview.tooltip.replaceChildren();
  overview.tooltip.classList.add("hidden");
  overview.tooltip.setAttribute("aria-hidden", "true");
  overview.hoverPath.setAttribute("d", "");
}

function cancelActionTimelineOverviewHoverClear(view: View): void {
  const overview = view && view.overview;
  if (!overview || !overview.hoverLeaveTimer) return;
  clearTimeout(overview.hoverLeaveTimer);
  overview.hoverLeaveTimer = 0;
}

function scheduleActionTimelineOverviewHoverClear(view: View): void {
  const overview = view && view.overview;
  if (!overview) return;
  cancelActionTimelineOverviewHoverClear(view);
  overview.hoverLeaveTimer = setTimeout(() => {
    overview.hoverLeaveTimer = 0;
    if (!overview.tooltipHovered) clearActionTimelineOverviewHover(view);
  }, 150);
}

function positionActionTimelineOverviewTooltip(
  overview: any,
  clientX: number,
  clientY: number,
): void {
  const rect = overview.shell.getBoundingClientRect();
  const width = overview.tooltip.offsetWidth || 220,
    height = overview.tooltip.offsetHeight || 120;
  const pointerX = clientX - rect.left,
    pointerY = clientY - rect.top;
  const left = Math.max(8, Math.min(Math.max(8, rect.width - width - 8), pointerX - width / 2));
  let top = pointerY + 8;
  if (top + height > rect.height - 8) top = Math.max(8, pointerY - height - 8);
  overview.tooltip.style.left = left + "px";
  overview.tooltip.style.top = top + "px";
}

function showActionTimelineOverviewTooltip(
  view: View,
  groupId: string,
  clientX: number,
  clientY: number,
): void {
  const overview = view && view.overview,
    item = overview && overview.model && overview.model.byId.get(groupId);
  if (!overview || !item || overview.hoverCandidateId !== groupId) return;
  const ordinal = timelineOrdinal(item.group.ordinal),
    title = timelineGroupTitle(item.group);
  const head = el(
    "div",
    "timeline-overview-tooltip-title",
    (ordinal == null ? "" : "#" + ordinal + " · ") + title,
  );
  const body = el("div", "timeline-overview-tooltip-grid");
  const row = (label: string, value: string) => {
    body.appendChild(el("span", "timeline-overview-tooltip-key", label));
    body.appendChild(el("code", null, value));
  };
  row(t("timeline.overview.allocated"), timelineOverviewExactTime(item.times.allocated));
  row(t("timeline.overview.started"), timelineOverviewExactTime(item.times.started));
  row(t("timeline.overview.response"), timelineOverviewExactTime(item.times.response));
  row(t("timeline.overview.finished"), timelineOverviewExactTime(item.times.finished));
  row(
    t("timeline.overview.queue"),
    timelineOverviewExactDuration(item.times.allocated, item.times.started),
  );
  row(
    t("timeline.overview.ttft"),
    timelineOverviewExactDuration(item.times.started, item.times.response),
  );
  row(
    t("timeline.overview.decode"),
    timelineOverviewExactDuration(item.times.response, item.times.finished),
  );
  if (item.running)
    body.appendChild(el("span", "timeline-overview-running", t("timeline.overview.running")));
  overview.tooltip.replaceChildren(head, body);
  overview.tooltip.classList.remove("hidden");
  overview.tooltip.setAttribute("aria-hidden", "false");
  overview.hoverGroupId = groupId;
  positionActionTimelineOverviewTooltip(overview, clientX, clientY);
  overview.hoverPath.setAttribute("d", timelineOverviewItemPaths(overview, item).highlight);
}

function actionTimelineOverviewHit(view: View, event: PointerEvent): any {
  const overview = view && view.overview,
    model = overview && overview.model;
  if (!overview || !model || !model.items.length) return null;
  const rect = overview.svg.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const x = Math.max(
    0,
    Math.min(
      ACTION_TIMELINE_OVERVIEW_WIDTH,
      ((event.clientX - rect.left) / rect.width) * ACTION_TIMELINE_OVERVIEW_WIDTH,
    ),
  );
  const y = Math.max(
    0,
    Math.min(
      ACTION_TIMELINE_OVERVIEW_HEIGHT - 0.0001,
      ((event.clientY - rect.top) / rect.height) * ACTION_TIMELINE_OVERVIEW_HEIGHT,
    ),
  );
  const rank = Math.floor((y / ACTION_TIMELINE_OVERVIEW_HEIGHT) * model.laneCount);
  const radius = Math.min(256, Math.max(2, Math.ceil((5 / rect.height) * model.laneCount)));
  const tolerance = (6 / rect.width) * ACTION_TIMELINE_OVERVIEW_WIDTH;
  let best = null,
    bestDistance = Infinity;
  for (
    let candidateRank = Math.max(0, rank - radius);
    candidateRank <= Math.min(model.laneCount - 1, rank + radius);
    candidateRank += 1
  ) {
    const item = model.items[candidateRank];
    if (!item) continue;
    const markerAt = item.markerAt != null ? item.markerAt : item.pointAt;
    const markerX = markerAt == null ? null : timelineOverviewTimeToX(overview, markerAt);
    const onMarker = markerX != null && Math.abs(markerX - x) <= tolerance;
    const onSegment = item.segments.some((segment: any) => {
      const x1 = timelineOverviewTimeToX(overview, segment.start),
        x2 = timelineOverviewTimeToX(overview, segment.end);
      return (
        x1 != null &&
        x2 != null &&
        x >= Math.min(x1, x2) - tolerance &&
        x <= Math.max(x1, x2) + tolerance
      );
    });
    const distance = Math.abs(candidateRank - rank);
    if ((onMarker || onSegment) && distance < bestDistance) {
      best = item;
      bestDistance = distance;
    }
  }
  return best;
}

function actionTimelineOverviewPointerMove(view: View, event: PointerEvent): void {
  const overview = view && view.overview;
  if (!overview) return;
  cancelActionTimelineOverviewHoverClear(view);
  if (overview.gesture) {
    moveActionTimelineOverviewGesture(view, event);
    return;
  }
  const hit = actionTimelineOverviewHit(view, event),
    groupId = hit && hit.groupId;
  if (overview.hoverGroupId) {
    if (groupId === overview.hoverGroupId) return;
    scheduleActionTimelineOverviewHoverClear(view);
    return;
  }
  if (!groupId) {
    clearActionTimelineOverviewHover(view);
    return;
  }
  if (overview.hoverCandidateId === groupId) {
    overview.hoverPoint = { clientX: event.clientX, clientY: event.clientY };
    return;
  }
  clearActionTimelineOverviewHover(view);
  overview.hoverCandidateId = groupId;
  overview.hoverPoint = { clientX: event.clientX, clientY: event.clientY };
  overview.hoverTimer = setTimeout(() => {
    overview.hoverTimer = 0;
    const point = overview.hoverPoint || { clientX: event.clientX, clientY: event.clientY };
    showActionTimelineOverviewTooltip(view, groupId, point.clientX, point.clientY);
  }, ACTION_TIMELINE_OVERVIEW_HOVER_DELAY);
}

function timelineOverviewEventX(overview: any, event: PointerEvent): number {
  const rect = overview.svg.getBoundingClientRect();
  if (!rect.width) return 0;
  return Math.max(
    0,
    Math.min(
      ACTION_TIMELINE_OVERVIEW_WIDTH,
      ((event.clientX - rect.left) / rect.width) * ACTION_TIMELINE_OVERVIEW_WIDTH,
    ),
  );
}

function syncActionTimelineOverviewDecorations(view: View): void {
  const overview = view.overview,
    activeSelection = overview.draftSelection || overview.selection;
  const selected = overview.model.byId.get(S.actionTimelineSelectedGroupId);
  overview.selectedPath.setAttribute(
    "d",
    selected ? timelineOverviewItemPaths(overview, selected).highlight : "",
  );
  if (activeSelection && overview.viewStart != null && overview.viewEnd != null) {
    const x1 = timelineOverviewTimeToX(
      overview,
      Math.min(activeSelection.start, activeSelection.end),
    );
    const x2 = timelineOverviewTimeToX(
      overview,
      Math.max(activeSelection.start, activeSelection.end),
    );
    const left = Math.max(0, Math.min(ACTION_TIMELINE_OVERVIEW_WIDTH, x1 as number));
    const right = Math.max(0, Math.min(ACTION_TIMELINE_OVERVIEW_WIDTH, x2 as number));
    overview.selectionRect.setAttribute("x", String(Math.min(left, right)));
    overview.selectionRect.setAttribute("width", String(Math.abs(right - left)));
    overview.selectionRect.classList.remove("hidden");
  } else {
    overview.selectionRect.classList.add("hidden");
    overview.selectionRect.setAttribute("width", "0");
  }
  if (overview.selection) {
    overview.selectionStatus.textContent = t(
      "timeline.overview.selection",
      timelineOverviewExactTime(overview.selection.start),
      timelineOverviewExactTime(overview.selection.end),
    );
    overview.clearButton.classList.remove("hidden");
    overview.clearButton.disabled = false;
  } else {
    overview.selectionStatus.textContent = "";
    overview.clearButton.classList.add("hidden");
    overview.clearButton.disabled = true;
  }
}

function syncActionTimelineOverviewControls(view: View): void {
  const overview = view && view.overview,
    timeline = S.actionTimeline || {};
  if (!overview) return;
  const span =
    overview.viewStart != null && overview.viewEnd != null
      ? Math.max(0, overview.viewEnd - overview.viewStart)
      : 0;
  const tolerance = span / ACTION_TIMELINE_OVERVIEW_WIDTH;
  const includesLoadedStart =
    overview.dataStart != null &&
    overview.viewStart != null &&
    overview.viewEnd != null &&
    overview.viewStart <= overview.dataStart + tolerance &&
    overview.viewEnd >= overview.dataStart - tolerance;
  const visible = !!timeline.has_more_before && (overview.dataStart == null || includesLoadedStart);
  const loading = actionTimelineHistoryIsLoading(timeline);
  const restoreFocus = !visible && document.activeElement === overview.prefixButton;
  const restoreAfterLoad = !!overview.restoreFocusAfterPrefix && !loading;
  overview.prefixButton.classList.toggle("hidden", !visible);
  overview.prefixButton.disabled = !visible || loading;
  overview.prefixButton.setAttribute("aria-busy", loading ? "true" : "false");
  overview.prefixButton.setAttribute(
    "aria-label",
    t(loading ? "timeline.overview.omittedLoading" : "timeline.overview.omitted"),
  );
  const x = overview.dataStart == null ? 0 : timelineOverviewTimeToX(overview, overview.dataStart);
  overview.prefixButton.style.left =
    Math.max(0, Math.min(100, ((x == null ? 0 : x) / ACTION_TIMELINE_OVERVIEW_WIDTH) * 100)) +
    "%";
  if (restoreFocus || restoreAfterLoad) {
    overview.restoreFocusAfterPrefix = false;
    const target = visible ? overview.prefixButton : overview.shell;
    try {
      target.focus({ preventScroll: true });
    } catch {
      target.focus();
    }
  }
}

function clearActionTimelineOverviewSelection(view: View, options: any = {}): boolean {
  const overview = view && view.overview;
  if (!overview || (!overview.selection && !overview.draftSelection)) return false;
  const restoreControlFocus = document.activeElement === overview.clearButton;
  overview.selection = null;
  overview.draftSelection = null;
  const restore = options.restore !== false && !view.searchNeedle ? view.preFilterScroll : null;
  if (!view.searchNeedle) view.preFilterScroll = null;
  view.autoLoadArmed = false;
  clearActionTimelineOverviewHover(view);
  if (options.update !== false)
    updateActionTimelineLedger({
      direction: "filter",
      filterChanged: true,
      filterRestore: restore,
    });
  else syncActionTimelineOverviewDecorations(view);
  if (restoreControlFocus) {
    try {
      overview.shell.focus({ preventScroll: true });
    } catch {
      overview.shell.focus();
    }
  }
  return true;
}

export function commitActionTimelineOverviewSelection(
  view: View,
  start: number | null,
  end: number | null,
): void {
  const overview = view && view.overview;
  if (!overview || start == null || end == null) return;
  if (!overview.selection && !view.searchNeedle)
    view.preFilterScroll = actionTimelineFilterScrollSnapshot(view);
  overview.selection = {
    start: Math.floor(Math.min(start, end)),
    end: Math.ceil(Math.max(start, end)),
  };
  overview.draftSelection = null;
  view.autoLoadArmed = false;
  clearActionTimelineOverviewHover(view);
  updateActionTimelineLedger({ direction: "filter", filterChanged: true });
}

function selectActionTimelineGroup(
  groupId: string,
  branchScope: string,
  fromOverview = false,
): void {
  const view = S._timelineView;
  const targetGroup = view && view.allGroups.find((group: Group) => group.group_id === groupId);
  if (!view || !groupId || !targetGroup) return;
  let filterChanged = false,
    filterRestore = null as any;
  if (
    fromOverview &&
    view.overview.selection &&
    !view.groups.some((group: Group) => group.group_id === groupId)
  ) {
    filterChanged = clearActionTimelineOverviewSelection(view, {
      update: false,
      restore: false,
    });
  }
  if (
    fromOverview &&
    targetGroup.turn_id &&
    view.collapsedTurns.has(targetGroup.turn_id) &&
    !view.searchNeedle
  ) {
    filterRestore = actionTimelineFilterScrollSnapshot(view);
    view.collapsedTurns.delete(targetGroup.turn_id);
    filterChanged = true;
  }
  S._timelineRestoreFocusGroupId = groupId;
  S.actionTimelineSelectedGroupId = groupId;
  S.actionTimelineSelectedBranchId = branchScope;
  updateActionTimelineLedger({ direction: "selection", filterChanged, filterRestore });
  if (fromOverview) {
    const current = S._timelineView,
      index = current && current.groups.findIndex((group: Group) => group.group_id === groupId);
    if (current && index >= 0) focusActionTimelineGroup(current, index);
  } else {
    const current = S._timelineView;
    revealActionTimelineOverviewGroup(current, groupId);
    const close = current && current.inspectorHost.querySelector(".timeline-inspector button");
    if (close) {
      try {
        close.focus({ preventScroll: true });
      } catch {
        close.focus();
      }
    }
  }
}

function revealActionTimelineOverviewGroup(view: View, groupId: string): void {
  const overview = view && view.overview,
    item = overview && overview.model.byId.get(groupId);
  if (
    !item ||
    overview.viewStart == null ||
    overview.viewEnd == null ||
    overview.dataStart == null ||
    overview.dataEnd == null
  )
    return;
  const extent = actionTimelineOverviewVisualExtent(item);
  if (!extent) return;
  const itemStart = extent.start,
    itemEnd = extent.end;
  if (itemEnd >= overview.viewStart && itemStart <= overview.viewEnd) return;
  const domainSpan = overview.dataEnd - overview.dataStart,
    currentSpan = overview.viewEnd - overview.viewStart;
  if (domainSpan <= 0 || currentSpan <= 0) return;
  const span = Math.min(domainSpan, Math.max(currentSpan, itemEnd - itemStart));
  const center = itemStart + (itemEnd - itemStart) / 2;
  const start = Math.max(overview.dataStart, Math.min(center - span / 2, overview.dataEnd - span));
  overview.viewStart = start;
  overview.viewEnd = start + span;
  renderActionTimelineOverviewPaths(view);
}

function beginActionTimelineOverviewGesture(view: View, event: PointerEvent): void {
  const overview = view && view.overview;
  const button = event.button === 2 || (event.button === 0 && event.ctrlKey) ? 2 : event.button;
  if (!overview || ![0, 2].includes(button) || overview.viewStart == null || overview.viewEnd == null)
    return;
  clearActionTimelineOverviewHover(view);
  const x = timelineOverviewEventX(overview, event),
    time = timelineOverviewXToTime(overview, x);
  const hit = button === 0 ? actionTimelineOverviewHit(view, event) : null;
  overview.gesture = {
    pointerId: event.pointerId,
    button,
    startClientX: event.clientX,
    startX: x,
    startTime: time,
    lastTime: time,
    startViewStart: overview.viewStart,
    startViewEnd: overview.viewEnd,
    dragging: false,
    hitGroupId: hit && hit.groupId,
  };
  try {
    overview.svg.setPointerCapture(event.pointerId);
  } catch {
    /* capture optional */
  }
  event.preventDefault();
}

function moveActionTimelineOverviewGesture(view: View, event: PointerEvent): void {
  const overview = view && view.overview,
    gesture = overview && overview.gesture;
  if (!gesture || gesture.pointerId !== event.pointerId) return;
  const x = timelineOverviewEventX(overview, event);
  const time = timelineOverviewXToDomainTime(gesture.startViewStart, gesture.startViewEnd, x);
  if (!gesture.dragging && Math.abs(event.clientX - gesture.startClientX) >= 4)
    gesture.dragging = true;
  gesture.lastTime = time;
  if (gesture.dragging && gesture.button === 0) {
    const a = Number(gesture.startTime),
      b = Number(time);
    overview.draftSelection = {
      start: Math.floor(Math.min(a, b)),
      end: Math.ceil(Math.max(a, b)),
    };
    syncActionTimelineOverviewDecorations(view);
  } else if (gesture.dragging && gesture.button === 2) {
    const rect = overview.svg.getBoundingClientRect(),
      span = gesture.startViewEnd - gesture.startViewStart,
      domainSpan = overview.dataEnd - overview.dataStart;
    if (rect.width && span > 0 && span < domainSpan) {
      const shifted =
        gesture.startViewStart - ((event.clientX - gesture.startClientX) / rect.width) * span;
      overview.viewStart = Math.max(overview.dataStart, Math.min(shifted, overview.dataEnd - span));
      overview.viewEnd = overview.viewStart + span;
      scheduleActionTimelineOverviewPaths(view);
    }
  }
  event.preventDefault();
}

function finishActionTimelineOverviewGesture(view: View, event: PointerEvent): void {
  const overview = view && view.overview,
    gesture = overview && overview.gesture;
  if (!gesture || gesture.pointerId !== event.pointerId) return;
  overview.gesture = null;
  try {
    overview.svg.releasePointerCapture(event.pointerId);
  } catch {
    /* ignore */
  }
  if (gesture.button === 0 && gesture.dragging)
    commitActionTimelineOverviewSelection(view, gesture.startTime, gesture.lastTime);
  else if (gesture.button === 0 && gesture.hitGroupId)
    selectActionTimelineGroup(gesture.hitGroupId, view.branchId, true);
  else if (gesture.button === 2 && !gesture.dragging) clearActionTimelineOverviewSelection(view);
  else {
    overview.draftSelection = null;
    syncActionTimelineOverviewDecorations(view);
  }
  event.preventDefault();
}

function cancelActionTimelineOverviewGesture(view: View, event?: PointerEvent): void {
  const overview = view && view.overview,
    gesture = overview && overview.gesture;
  if (!gesture || (event && gesture.pointerId !== event.pointerId)) return;
  overview.gesture = null;
  overview.draftSelection = null;
  syncActionTimelineOverviewDecorations(view);
}

function renderActionTimelineOverviewPaths(view: View): void {
  const overview = view.overview,
    model = overview.model;
  if (!overview || !model) return;
  const aggregate: Record<string, string> = {
    queue: "",
    ttft: "",
    decode: "",
    marker: "",
    point: "",
  };
  model.items.forEach((item: any) => {
    const paths = timelineOverviewItemPaths(overview, item);
    Object.keys(aggregate).forEach((key) => {
      aggregate[key] += paths[key] || "";
    });
  });
  overview.queuePath.setAttribute("d", aggregate.queue);
  overview.ttftPath.setAttribute("d", aggregate.ttft);
  overview.decodePath.setAttribute("d", aggregate.decode);
  overview.markerPath.setAttribute("d", aggregate.marker);
  overview.pointPath.setAttribute("d", aggregate.point);
  syncActionTimelineOverviewDecorations(view);
  if (overview.hoverGroupId && !model.byId.has(overview.hoverGroupId))
    clearActionTimelineOverviewHover(view);
  else if (overview.hoverGroupId) {
    const point = overview.hoverPoint;
    if (point) showActionTimelineOverviewTooltip(view, overview.hoverGroupId, point.clientX, point.clientY);
    else
      overview.hoverPath.setAttribute(
        "d",
        timelineOverviewItemPaths(overview, model.byId.get(overview.hoverGroupId)).highlight,
      );
  }
  // Local time of day on the axis, the full local time and zone in the title:
  // a UTC slice with no zone read as the wrong hour.
  const axisClock = (value: number | null) =>
    value == null ? "—" : timelineLocalClock(Math.round(value));
  overview.axisStart.textContent = axisClock(overview.viewStart);
  overview.axisStart.title = timelineOverviewExactTime(overview.viewStart);
  overview.axisEnd.textContent = axisClock(overview.viewEnd);
  overview.axisEnd.title = timelineOverviewExactTime(overview.viewEnd);
  overview.shell.dataset.viewStart =
    overview.viewStart == null ? "" : String(Math.round(overview.viewStart));
  overview.shell.dataset.viewEnd =
    overview.viewEnd == null ? "" : String(Math.round(overview.viewEnd));
  syncActionTimelineOverviewControls(view);
}

function scheduleActionTimelineOverviewPaths(view: View): void {
  const overview = view && view.overview;
  if (!overview || view !== S._timelineView || overview.raf) return;
  overview.raf = requestAnimationFrame(() => {
    overview.raf = 0;
    if (view === S._timelineView && overview.shell.isConnected)
      renderActionTimelineOverviewPaths(view);
  });
}

function actionTimelineOverviewZoomAt(view: View, factor: number, anchorRatio: number): boolean {
  const overview = view && view.overview;
  if (
    !overview ||
    overview.dataStart == null ||
    overview.dataEnd == null ||
    overview.viewStart == null ||
    overview.viewEnd == null
  )
    return false;
  const domainSpan = overview.dataEnd - overview.dataStart,
    currentSpan = overview.viewEnd - overview.viewStart;
  if (domainSpan <= 0 || currentSpan <= 0 || !Number.isFinite(factor) || factor <= 0) return false;
  const minSpan = Math.max(1, domainSpan / 1000),
    nextSpan = Math.max(minSpan, Math.min(domainSpan, currentSpan * factor));
  if (Math.abs(nextSpan - currentSpan) < 0.001) return false;
  const ratio = Math.max(0, Math.min(1, anchorRatio)),
    anchor = overview.viewStart + currentSpan * ratio;
  let start = anchor - nextSpan * ratio;
  start = Math.max(overview.dataStart, Math.min(start, overview.dataEnd - nextSpan));
  overview.viewStart = start;
  overview.viewEnd = start + nextSpan;
  clearActionTimelineOverviewHover(view);
  scheduleActionTimelineOverviewPaths(view);
  return true;
}

function actionTimelineOverviewPanBy(view: View, delta: number): boolean {
  const overview = view && view.overview;
  if (
    !overview ||
    overview.dataStart == null ||
    overview.dataEnd == null ||
    overview.viewStart == null ||
    overview.viewEnd == null
  )
    return false;
  const span = overview.viewEnd - overview.viewStart,
    domainSpan = overview.dataEnd - overview.dataStart;
  if (span <= 0 || span >= domainSpan || !Number.isFinite(delta)) return false;
  const start = Math.max(
    overview.dataStart,
    Math.min(overview.viewStart + delta, overview.dataEnd - span),
  );
  if (Math.abs(start - overview.viewStart) < 0.001) return false;
  overview.viewStart = start;
  overview.viewEnd = start + span;
  clearActionTimelineOverviewHover(view);
  scheduleActionTimelineOverviewPaths(view);
  return true;
}

function actionTimelineOverviewWheel(view: View, event: WheelEvent): void {
  const overview = view && view.overview;
  if (!overview || !event.deltaY) return;
  const rect = overview.svg.getBoundingClientRect();
  if (!rect.width) return;
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rect.height : 1;
  const factor = Math.exp(event.deltaY * unit * 0.0015),
    ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  if (actionTimelineOverviewZoomAt(view, factor, ratio)) event.preventDefault();
}

function showActionTimelineOverviewKeyboardItem(view: View, groupId: string): boolean {
  const overview = view && view.overview,
    item = overview && overview.model.byId.get(groupId);
  if (!item) return false;
  revealActionTimelineOverviewGroup(view, groupId);
  clearActionTimelineOverviewHover(view);
  overview.keyboardGroupId = groupId;
  overview.hoverCandidateId = groupId;
  const rect = overview.svg.getBoundingClientRect();
  const extent = actionTimelineOverviewVisualExtent(item);
  const anchorTime = extent ? extent.start + (extent.end - extent.start) / 2 : item.start;
  const rawX = timelineOverviewTimeToX(overview, anchorTime);
  const point = {
    clientX:
      rect.left +
      (Math.max(0, Math.min(ACTION_TIMELINE_OVERVIEW_WIDTH, rawX == null ? 0 : rawX)) /
        ACTION_TIMELINE_OVERVIEW_WIDTH) *
        rect.width,
    clientY: rect.top + ((item.rank + 0.5) / item.laneCount) * rect.height,
  };
  overview.hoverPoint = point;
  showActionTimelineOverviewTooltip(view, groupId, point.clientX, point.clientY);
  return true;
}

function actionTimelineOverviewKeydown(view: View, event: KeyboardEvent): void {
  const overview = view && view.overview;
  if (!overview) return;
  if (
    event.target !== overview.shell &&
    (event.target as HTMLElement).closest &&
    (event.target as HTMLElement).closest("button")
  )
    return;
  if (event.key === "Escape") {
    if (overview.selection) clearActionTimelineOverviewSelection(view);
    else clearActionTimelineOverviewHover(view);
    event.preventDefault();
    return;
  }
  const items = overview.model.items;
  if (["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key) && items.length) {
    const current = Math.max(
      0,
      items.findIndex((item: any) => item.groupId === overview.keyboardGroupId),
    );
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? items.length - 1
          : Math.max(0, Math.min(items.length - 1, current + (event.key === "ArrowUp" ? -1 : 1)));
    event.preventDefault();
    showActionTimelineOverviewKeyboardItem(view, items[next].groupId);
    return;
  }
  if (event.key === "Enter" && overview.keyboardGroupId) {
    const item = overview.model.byId.get(overview.keyboardGroupId);
    if (!item) return;
    event.preventDefault();
    if (event.shiftKey) commitActionTimelineOverviewSelection(view, item.start, item.end);
    else {
      selectActionTimelineGroup(item.groupId, view.branchId, true);
      const close = view.inspectorHost.querySelector(".timeline-inspector button");
      if (close) {
        try {
          close.focus({ preventScroll: true });
        } catch {
          close.focus();
        }
      }
    }
    return;
  }
  if (event.key === "+" || event.key === "=") {
    if (actionTimelineOverviewZoomAt(view, 0.75, 0.5)) event.preventDefault();
    return;
  }
  if (event.key === "-") {
    if (actionTimelineOverviewZoomAt(view, 4 / 3, 0.5)) event.preventDefault();
    return;
  }
  const span =
    overview.viewEnd != null && overview.viewStart != null
      ? overview.viewEnd - overview.viewStart
      : 0;
  if (event.key === "ArrowLeft" && actionTimelineOverviewPanBy(view, -span * 0.1))
    event.preventDefault();
  else if (event.key === "ArrowRight" && actionTimelineOverviewPanBy(view, span * 0.1))
    event.preventDefault();
}

function drawActionTimelineOverview(
  view: View,
  groups: Group[],
  force = false,
  domainGroups: Group[] = groups,
): void {
  const overview = view.overview,
    model = actionTimelineOverviewModel(groups, domainGroups);
  const previousStart = overview.dataStart,
    previousEnd = overview.dataEnd;
  const wasFull =
    !overview.initialized ||
    (overview.viewStart === previousStart && overview.viewEnd === previousEnd);
  overview.model = model;
  overview.dataStart = model.dataStart;
  overview.dataEnd = model.dataEnd;
  if (!overview.gesture && (!overview.initialized || wasFull)) {
    overview.viewStart = model.dataStart;
    overview.viewEnd = model.dataEnd;
    overview.initialized = model.dataStart != null;
  } else if (!overview.gesture && model.dataStart != null && model.dataEnd != null) {
    const span = Math.max(0, overview.viewEnd - overview.viewStart);
    overview.viewStart = Math.max(
      model.dataStart,
      Math.min(overview.viewStart, model.dataEnd - span),
    );
    overview.viewEnd = Math.min(model.dataEnd, overview.viewStart + span);
  }
  renderActionTimelineOverviewPaths(view);
  overview.shell.dataset.itemCount = String(model.items.length);
  overview.label.textContent = t("timeline.overview");
  overview.svg.setAttribute("aria-label", t("timeline.overview"));
  overview.help.textContent = t("timeline.overview.help");
  overview.keyboardHelp.textContent = t("timeline.overview.keyboard");
  overview.clearButton.textContent = t("timeline.overview.clear");
  overview.clearButton.setAttribute("aria-label", t("timeline.overview.clear"));
  (
    [
      [overview.zoomInButton, "timeline.overview.zoomIn"],
      [overview.zoomOutButton, "timeline.overview.zoomOut"],
      [overview.panEarlierButton, "timeline.overview.panEarlier"],
      [overview.panLaterButton, "timeline.overview.panLater"],
    ] as Array<[HTMLButtonElement, string]>
  ).forEach(([button, key]) => {
    button.title = t(key);
    button.setAttribute("aria-label", t(key));
  });
  overview.legendQueue.lastChild.textContent = t("timeline.overview.queue");
  overview.legendTtft.lastChild.textContent = t("timeline.overview.ttft");
  overview.legendDecode.lastChild.textContent = t("timeline.overview.decode");
  overview.shell.classList.toggle("timeline-overview-empty", !model.items.length);
  if (
    (overview.hoverGroupId && !model.byId.has(overview.hoverGroupId)) ||
    (overview.hoverCandidateId && !model.byId.has(overview.hoverCandidateId))
  )
    clearActionTimelineOverviewHover(view);
  if (overview.keyboardGroupId && !model.byId.has(overview.keyboardGroupId))
    overview.keyboardGroupId = null;
  if (force) clearActionTimelineOverviewHover(view);
}

function createActionTimelineOverview(): any {
  const shell = el("section", "timeline-overview");
  shell.tabIndex = 0;
  shell.setAttribute("aria-labelledby", "timeline-overview-label");
  shell.setAttribute(
    "aria-describedby",
    "timeline-overview-help timeline-overview-keyboard-help timeline-overview-tooltip",
  );
  const head = el("div", "timeline-overview-head"),
    label = el("div", "timeline-overview-label", t("timeline.overview"));
  label.id = "timeline-overview-label";
  head.appendChild(label);
  const legend = el("div", "timeline-overview-legend");
  const legendItem = (className: string, text: string) => {
    const item = el("span", "timeline-overview-legend-item " + className);
    item.appendChild(el("i"));
    item.appendChild(el("span", null, text));
    legend.appendChild(item);
    return item;
  };
  const legendQueue = legendItem("queue", t("timeline.overview.queue"));
  const legendTtft = legendItem("ttft", t("timeline.overview.ttft"));
  const legendDecode = legendItem("decode", t("timeline.overview.decode"));
  head.appendChild(legend);
  const clearButton = el(
    "button",
    "timeline-overview-clear hidden",
    t("timeline.overview.clear"),
  ) as HTMLButtonElement;
  clearButton.type = "button";
  clearButton.disabled = true;
  clearButton.setAttribute("aria-label", t("timeline.overview.clear"));
  head.appendChild(clearButton);
  shell.appendChild(head);
  const help = el("div", "timeline-overview-help", t("timeline.overview.help"));
  help.id = "timeline-overview-help";
  shell.appendChild(help);
  const keyboardHelp = el(
    "div",
    "timeline-overview-keyboard-help",
    t("timeline.overview.keyboard"),
  );
  keyboardHelp.id = "timeline-overview-keyboard-help";
  shell.appendChild(keyboardHelp);
  const selectionStatus = el("div", "timeline-overview-selection-status");
  selectionStatus.setAttribute("aria-live", "polite");
  shell.appendChild(selectionStatus);
  const plot = el("div", "timeline-overview-plot");
  const svg = svgElement("svg", {
    viewBox: `0 0 ${ACTION_TIMELINE_OVERVIEW_WIDTH} ${ACTION_TIMELINE_OVERVIEW_HEIGHT}`,
    preserveAspectRatio: "none",
    role: "img",
    "aria-label": t("timeline.overview"),
  });
  svg.appendChild(
    svgElement("rect", {
      class: "timeline-overview-background",
      x: 0,
      y: 0,
      width: ACTION_TIMELINE_OVERVIEW_WIDTH,
      height: ACTION_TIMELINE_OVERVIEW_HEIGHT,
    }),
  );
  const queuePath = svgElement("path", { class: "timeline-overview-phase queue" });
  const ttftPath = svgElement("path", { class: "timeline-overview-phase ttft" });
  const decodePath = svgElement("path", { class: "timeline-overview-phase decode" });
  const pointPath = svgElement("path", { class: "timeline-overview-point" });
  const markerPath = svgElement("path", { class: "timeline-overview-running" });
  const selectionRect = svgElement("rect", {
    class: "timeline-overview-selection hidden",
    x: 0,
    y: 0,
    width: 0,
    height: ACTION_TIMELINE_OVERVIEW_HEIGHT,
  });
  const selectedPath = svgElement("path", { class: "timeline-overview-highlight selected" });
  const hoverPath = svgElement("path", { class: "timeline-overview-highlight hover" });
  [queuePath, ttftPath, decodePath, pointPath, markerPath, selectionRect, selectedPath, hoverPath].forEach(
    (node) => svg.appendChild(node),
  );
  plot.appendChild(svg);
  const prefixButton = el("button", "timeline-overview-prefix hidden", "…") as HTMLButtonElement;
  prefixButton.type = "button";
  prefixButton.setAttribute("data-action", "load-omitted-timeline");
  prefixButton.setAttribute("aria-label", t("timeline.overview.omitted"));
  prefixButton.setAttribute("aria-busy", "false");
  plot.appendChild(prefixButton);
  shell.appendChild(plot);
  const tooltip = el("div", "timeline-overview-tooltip hidden");
  tooltip.id = "timeline-overview-tooltip";
  tooltip.setAttribute("role", "tooltip");
  tooltip.setAttribute("aria-live", "polite");
  tooltip.setAttribute("aria-hidden", "true");
  shell.appendChild(tooltip);
  const axis = el("div", "timeline-overview-axis"),
    axisStart = el("time"),
    axisEnd = el("time"),
    nav = el("div", "timeline-overview-nav");
  const navButton = (text: string, key: string) => {
    const button = el("button", "timeline-overview-nav-button", text) as HTMLButtonElement;
    button.type = "button";
    button.title = t(key);
    button.setAttribute("aria-label", t(key));
    nav.appendChild(button);
    return button;
  };
  const panEarlierButton = navButton("←", "timeline.overview.panEarlier"),
    zoomOutButton = navButton("−", "timeline.overview.zoomOut");
  const zoomInButton = navButton("+", "timeline.overview.zoomIn"),
    panLaterButton = navButton("→", "timeline.overview.panLater");
  axis.appendChild(axisStart);
  axis.appendChild(nav);
  axis.appendChild(axisEnd);
  shell.appendChild(axis);
  return {
    shell,
    head,
    label,
    help,
    keyboardHelp,
    selectionStatus,
    clearButton,
    plot,
    svg,
    prefixButton,
    tooltip,
    axis,
    axisStart,
    axisEnd,
    nav,
    zoomInButton,
    zoomOutButton,
    panEarlierButton,
    panLaterButton,
    queuePath,
    ttftPath,
    decodePath,
    pointPath,
    markerPath,
    selectionRect,
    selectedPath,
    hoverPath,
    legendQueue,
    legendTtft,
    legendDecode,
    model: actionTimelineOverviewModel([]),
    dataStart: null,
    dataEnd: null,
    viewStart: null,
    viewEnd: null,
    initialized: false,
    selection: null,
    draftSelection: null,
    gesture: null,
    hoverTimer: 0,
    hoverLeaveTimer: 0,
    tooltipHovered: false,
    hoverCandidateId: null,
    hoverGroupId: null,
    hoverPoint: null,
    keyboardGroupId: null,
    restoreFocusAfterPrefix: false,
    raf: 0,
  };
}

function actionTimelineTurnToggle(
  turnId: string,
  stats: any,
  expanded: boolean,
  view: View,
): HTMLButtonElement {
  const label = t(
    expanded ? "timeline.turn.collapse" : "timeline.turn.expand",
    shortRuntime(turnId),
    stats.count,
    stats.duration,
  );
  const button = el("button", "timeline-turn-toggle") as HTMLButtonElement;
  button.type = "button";
  button.dataset.turnId = turnId;
  button.setAttribute("aria-expanded", expanded ? "true" : "false");
  button.setAttribute("aria-label", label);
  button.title = label;
  const chevron = el("span", "timeline-turn-chevron", expanded ? "▾" : "▸");
  chevron.setAttribute("aria-hidden", "true");
  button.appendChild(chevron);
  button.appendChild(el("span", "timeline-turn-marker", t("timeline.turnBoundary")));
  button.onclick = (event) => {
    event.stopPropagation();
    toggleActionTimelineTurn(view, turnId);
  };
  return button;
}

function actionTimelineLedgerRow(
  group: Group,
  reusableRow: HTMLTableRowElement | null,
  turnBoundary: boolean,
  selected: boolean,
  branchScope: string,
  firstRow = false,
  options: any = {},
): HTMLTableRowElement {
  const kind = timelineKind(group),
    status = String(group.status || "completed").toLowerCase();
  const statusClass = status.replace(/[^a-z0-9_-]/g, "-") || "completed";
  const row = (reusableRow || el("tr", "timeline-ledger-row")) as HTMLTableRowElement;
  row.className =
    "timeline-ledger-row kind-" +
    kind +
    " status-" +
    statusClass +
    (turnBoundary ? " turn-boundary" : "") +
    (selected ? " selected" : "") +
    (firstRow ? " timeline-first-row" : "") +
    (options.searchMatch ? " search-match" : "");
  row.setAttribute("role", "row");
  row.dataset.groupId = group.group_id;
  row.dataset.turnId = group.turn_id || "";
  row.dataset.actionKind = kind;
  row.dataset.status = statusClass;
  const ordinal = timelineOrdinal(group.ordinal),
    ordinalText = ordinal == null ? "—" : String(ordinal);
  row.replaceChildren();
  const cell = (className: string) => {
    const node = el("td", className);
    node.setAttribute("role", "cell");
    return node;
  };
  const ordinalCell = cell("timeline-ledger-ordinal");
  if (options.turnStart) {
    if (options.foldable && options.stats)
      ordinalCell.appendChild(
        actionTimelineTurnToggle(options.turnId, options.stats, true, S._timelineView),
      );
    else ordinalCell.appendChild(el("span", "timeline-turn-marker", t("timeline.turnBoundary")));
  }
  ordinalCell.appendChild(el("span", "timeline-ordinal-value", "#" + ordinalText));
  row.appendChild(ordinalCell);
  const kindCell = cell("timeline-ledger-kind");
  const kindIcon = el("span", "timeline-kind-icon");
  kindIcon.title = t("timeline.kind." + kind);
  kindIcon.setAttribute("aria-hidden", "true");
  kindIcon.appendChild(iconEl(timelineKindIcon(kind), 15));
  kindCell.appendChild(kindIcon);
  kindCell.appendChild(el("span", "timeline-kind-label", t("timeline.kind." + kind)));
  row.appendChild(kindCell);
  const title = timelineGroupTitle(group),
    titleCell = cell("timeline-ledger-title");
  const statusText = timelineStatusText(publicText(status || "completed", 32));
  const statusNoteworthy = statusClass !== "completed" && statusClass !== "recorded";
  if (statusNoteworthy)
    titleCell.appendChild(
      el("span", "timeline-ledger-status timeline-status " + statusClass, statusText),
    );
  const titleButton = el("button", "timeline-row-button", title) as HTMLButtonElement;
  titleButton.type = "button";
  const latest = latestActionTimelineAttempt(group),
    rowError = latest && latest.error;
  titleButton.title = rowError ? title + " — " + rowError : title;
  titleButton.setAttribute(
    "aria-label",
    statusNoteworthy
      ? t("timeline.row.open", ordinalText, title) +
          " · " +
          statusText +
          (rowError ? " · " + rowError : "")
      : t("timeline.row.open", ordinalText, title),
  );
  titleButton.setAttribute("aria-expanded", selected ? "true" : "false");
  if (selected) titleButton.setAttribute("aria-controls", "timeline-action-inspector");
  titleCell.appendChild(titleButton);
  row.appendChild(titleCell);
  const durationCell = cell("timeline-ledger-duration");
  durationCell.textContent = timelineDurationValue(timelineGroupDurationMs(group)) || "—";
  row.appendChild(durationCell);
  const tokens = cell("timeline-ledger-tokens");
  tokens.textContent = group.usage ? String(timelineTokenTotal(group.usage)) : "—";
  if (group.usage)
    tokens.title = t(
      "timeline.tokensValue",
      (group.usage || {}).input_tokens || 0,
      (group.usage || {}).output_tokens || 0,
    );
  row.appendChild(tokens);
  const groupId = group.group_id;
  row.onclick = () => selectActionTimelineGroup(groupId, branchScope, false);
  const bag = row as any;
  bag._timelineGroup = group;
  bag._timelineTurnBoundary = turnBoundary;
  bag._timelineSelected = selected;
  bag._timelineBranchScope = branchScope;
  bag._timelineLanguage = LANG;
  bag._timelineFirstRow = firstRow;
  bag._timelineTurnStart = !!options.turnStart;
  bag._timelineTurnSignature = options.stats ? options.stats.count + ":" + options.stats.duration : "";
  bag._timelineFoldable = !!options.foldable;
  bag._timelineSearchMatch = !!options.searchMatch;
  return row;
}

function actionTimelineTurnSummaryRow(
  entry: any,
  reusableRow: HTMLTableRowElement | null,
  branchScope: string,
  firstRow = false,
): HTMLTableRowElement {
  const row = (reusableRow ||
    el("tr", "timeline-ledger-row timeline-turn-summary")) as HTMLTableRowElement;
  row.className =
    "timeline-ledger-row timeline-turn-summary" +
    (entry.turnBoundary ? " turn-boundary" : "") +
    (firstRow ? " timeline-first-row" : "");
  row.setAttribute("role", "row");
  delete row.dataset.groupId;
  delete row.dataset.actionKind;
  delete row.dataset.status;
  row.dataset.turnId = entry.turnId;
  row.replaceChildren();
  const cell = (className: string, text?: string) => {
    const node = el("td", className, text);
    node.setAttribute("role", "cell");
    return node;
  };
  const ordinalCell = cell("timeline-ledger-ordinal");
  ordinalCell.appendChild(
    actionTimelineTurnToggle(entry.turnId, entry.stats, false, S._timelineView),
  );
  row.appendChild(ordinalCell);
  const kindCell = cell("timeline-ledger-kind");
  const chevron = el("span", "timeline-turn-summary-icon", "↳");
  chevron.setAttribute("aria-hidden", "true");
  kindCell.appendChild(chevron);
  row.appendChild(kindCell);
  row.appendChild(cell("timeline-ledger-title", t("timeline.turn.summary", entry.stats.count)));
  row.appendChild(cell("timeline-ledger-duration", entry.stats.duration));
  row.appendChild(cell("timeline-ledger-tokens", "—"));
  row.onclick = () => toggleActionTimelineTurn(S._timelineView, entry.turnId);
  const bag = row as any;
  bag._timelineTurnId = entry.turnId;
  bag._timelineTurnBoundary = entry.turnBoundary;
  bag._timelineTurnSignature = entry.stats.count + ":" + entry.stats.duration;
  bag._timelineBranchScope = branchScope;
  bag._timelineLanguage = LANG;
  bag._timelineFirstRow = firstRow;
  return row;
}

function actionTimelineEntryIndexForGroup(view: View, groupId: string): number {
  return (view.entries || []).findIndex((entry: any) =>
    entry.type === "group"
      ? entry.group.group_id === groupId
      : entry.groups.some((group: Group) => group.group_id === groupId),
  );
}

function focusActionTimelineEntry(view: View, index: number): void {
  if (!view || !view.entries.length) return;
  const targetIndex = Math.max(0, Math.min(view.entries.length - 1, index)),
    entry = view.entries[targetIndex];
  const viewportTop = targetIndex * ACTION_TIMELINE_ROW_HEIGHT;
  const headerHeight = actionTimelineHeaderHeight(view);
  const viewportBottom = viewportTop + ACTION_TIMELINE_ROW_HEIGHT + headerHeight;
  if (viewportTop < view.scroll.scrollTop) view.scroll.scrollTop = viewportTop;
  else if (viewportBottom > view.scroll.scrollTop + view.scroll.clientHeight)
    view.scroll.scrollTop = viewportBottom - view.scroll.clientHeight;
  view.scrollTop = view.scroll.scrollTop;
  if (entry.type === "group") S._timelineRestoreFocusGroupId = entry.group.group_id;
  else view.restoreFocusTurnId = entry.turnId;
  reconcileActionTimelineWindow(view);
}

function focusActionTimelineGroup(view: View, index: number): void {
  if (!view || !view.groups.length) return;
  const group = view.groups[Math.max(0, Math.min(view.groups.length - 1, index))];
  const entryIndex = group && actionTimelineEntryIndexForGroup(view, group.group_id);
  if (entryIndex >= 0) focusActionTimelineEntry(view, entryIndex);
}

function actionTimelineLedgerKeydown(view: View, event: KeyboardEvent): void {
  const target = event.target as HTMLElement | null;
  const row = target && target.closest ? target.closest(".timeline-ledger-row") : null;
  if (!row || !view || view !== S._timelineView) return;
  const index = view.entries.findIndex((entry: any) =>
    entry.type === "group"
      ? entry.group.group_id === (row as HTMLElement).dataset.groupId
      : entry.turnId === (row as HTMLElement).dataset.turnId,
  );
  if (index < 0) return;
  const page = Math.max(1, Math.floor(view.scroll.clientHeight / ACTION_TIMELINE_ROW_HEIGHT) - 1);
  const targets: Record<string, number> = {
    ArrowUp: index - 1,
    ArrowDown: index + 1,
    PageUp: index - page,
    PageDown: index + page,
    Home: 0,
    End: view.entries.length - 1,
  };
  if (!(event.key in targets)) return;
  event.preventDefault();
  focusActionTimelineEntry(view, targets[event.key]!);
}

export function sortedActionTimelineGroups(timeline: ActionTimeline | null = S.actionTimeline): Group[] {
  return ((timeline && timeline.groups) || [])
    .filter((group) => !!group.group_id)
    .slice()
    .sort((left, right) => {
      const leftOrdinal = timelineOrdinal(left.ordinal),
        rightOrdinal = timelineOrdinal(right.ordinal);
      if (leftOrdinal != null && rightOrdinal != null && leftOrdinal !== rightOrdinal)
        return leftOrdinal - rightOrdinal;
      if (leftOrdinal != null && rightOrdinal == null) return -1;
      if (leftOrdinal == null && rightOrdinal != null) return 1;
      const created = (+(left.created_at as number) || 0) - (+(right.created_at as number) || 0);
      return created || String(left.group_id).localeCompare(String(right.group_id));
    }) as Group[];
}

/**
 * The view this module created and has not destroyed yet. `S._timelineView`
 * is also cleared from outside -- messages/open.ts resets session state
 * before it asks for destroyActionTimelineView -- and a view nobody destroys
 * keeps its document keydown listener and ResizeObserver (and so its whole
 * DOM) alive for the page's lifetime.
 */
let liveTimelineView: View | null = null;

export function destroyActionTimelineView(view: View = S._timelineView || liveTimelineView): void {
  if (!view) return;
  if (view.raf) cancelAnimationFrame(view.raf);
  if (view.overview && view.overview.raf) cancelAnimationFrame(view.overview.raf);
  if (view.overview && view.overview.dismissKeydown)
    document.removeEventListener("keydown", view.overview.dismissKeydown);
  clearActionTimelineOverviewHover(view);
  if (view.resizeObserver) view.resizeObserver.disconnect();
  if (S._timelineView === view) S._timelineView = null;
  if (liveTimelineView === view) liveTimelineView = null;
}

function actionTimelineViewMatches(view: View, rootFrameId: string, branchId: string): boolean {
  return !!view && view.rootFrameId === rootFrameId && view.branchId === branchId;
}

function actionTimelineBottomDistance(view: View): number {
  return Math.max(0, view.scroll.scrollHeight - view.scroll.clientHeight - view.scroll.scrollTop);
}

function scheduleActionTimelineWindow(view: View): void {
  if (!view || view !== S._timelineView || view.raf) return;
  view.raf = requestAnimationFrame(() => {
    view.raf = 0;
    if (view === S._timelineView && view.region.isConnected) reconcileActionTimelineWindow(view);
  });
}

function actionTimelineViewportScrolled(view: View): void {
  if (!view || view !== S._timelineView) return;
  view.scrollTop = view.scroll.scrollTop;
  view.scrollLeft = view.scroll.scrollLeft;
  view.followTail = actionTimelineBottomDistance(view) <= ACTION_TIMELINE_BOTTOM_THRESHOLD;
  if (view.scroll.scrollTop > ACTION_TIMELINE_TOP_THRESHOLD) {
    view.autoLoadArmed = true;
    view.autoLoadCursor = null;
  }
  scheduleActionTimelineWindow(view);
  const timeline = S.actionTimeline || {},
    first = timelineOrdinal(timeline.first_ordinal);
  if (
    !view.overview.selection &&
    !view.searchNeedle &&
    view.scroll.scrollTop <= ACTION_TIMELINE_TOP_THRESHOLD &&
    timeline.has_more_before &&
    !S._timelineHistoryLoading &&
    view.autoLoadArmed &&
    first != null &&
    view.autoLoadCursor !== first
  ) {
    view.autoLoadArmed = false;
    view.autoLoadCursor = first;
    void loadEarlierActionTimeline();
  }
}

function createActionTimelineToolbar(): any {
  const shell = el("form", "timeline-toolbar") as HTMLFormElement;
  shell.setAttribute("role", "search");
  shell.onsubmit = (event) => event.preventDefault();
  const field = el("div", "timeline-search-field");
  const label = el("label", "timeline-search-label", t("timeline.search.label")) as HTMLLabelElement;
  label.htmlFor = "timeline-action-search";
  field.appendChild(label);
  const controls = el("div", "timeline-search-controls");
  const input = el("input", "timeline-search-input") as HTMLInputElement;
  input.id = "timeline-action-search";
  input.type = "search";
  input.maxLength = 256;
  input.autocomplete = "off";
  input.spellcheck = false;
  input.placeholder = t("timeline.search.placeholder");
  input.setAttribute("aria-describedby", "timeline-search-scope timeline-search-status");
  controls.appendChild(input);
  const clearButton = el(
    "button",
    "timeline-search-clear hidden",
    t("timeline.search.clear"),
  ) as HTMLButtonElement;
  clearButton.type = "button";
  clearButton.disabled = true;
  clearButton.setAttribute("aria-label", t("timeline.search.clear"));
  controls.appendChild(clearButton);
  field.appendChild(controls);
  shell.appendChild(field);
  const meta = el("div", "timeline-search-meta");
  const status = el("span", "timeline-search-status", t("timeline.search.loaded", 0));
  status.id = "timeline-search-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  meta.appendChild(status);
  const scope = el("span", "timeline-search-scope", t("timeline.search.scope", 0));
  scope.id = "timeline-search-scope";
  meta.appendChild(scope);
  shell.appendChild(meta);
  return { shell, label, input, clearButton, status, scope };
}

function syncActionTimelineSearchToolbar(
  view: View,
  loadedCount: number,
  matchCount: number,
  searchMatchCount = matchCount,
  force = false,
): void {
  const search = view.search,
    active = !!view.searchNeedle;
  if (search.input.value !== view.searchQuery) search.input.value = view.searchQuery;
  search.shell.dataset.matchCount = String(matchCount);
  search.shell.dataset.searchMatchCount = String(searchMatchCount);
  search.shell.dataset.loadedCount = String(loadedCount);
  search.status.textContent =
    active && view.overview.selection
      ? t("timeline.search.matchesInSelection", matchCount, searchMatchCount, loadedCount)
      : t(
          active ? "timeline.search.matches" : "timeline.search.loaded",
          active ? matchCount : loadedCount,
          loadedCount,
        );
  search.scope.textContent = t("timeline.search.scope", loadedCount);
  search.clearButton.classList.toggle("hidden", !active);
  search.clearButton.disabled = !active;
  if (force) {
    search.label.textContent = t("timeline.search.label");
    search.input.placeholder = t("timeline.search.placeholder");
    search.clearButton.textContent = t("timeline.search.clear");
    search.clearButton.setAttribute("aria-label", t("timeline.search.clear"));
  }
}

function changeActionTimelineSearch(view: View, rawQuery: string): void {
  if (!view || view !== S._timelineView) return;
  const query = String(rawQuery || "").slice(0, 256),
    needle = normalizeActionTimelineSearch(query);
  if (query === view.searchQuery && needle === view.searchNeedle) return;
  const wasFiltered = !!view.searchNeedle || !!view.overview.selection;
  if (!wasFiltered && needle) view.preFilterScroll = actionTimelineFilterScrollSnapshot(view);
  view.searchQuery = query;
  view.searchNeedle = needle;
  view.autoLoadArmed = false;
  let restore = null as any;
  if (!needle && !view.overview.selection) {
    restore = view.preFilterScroll;
    view.preFilterScroll = null;
  }
  clearActionTimelineOverviewHover(view);
  updateActionTimelineLedger({ direction: "search", filterChanged: true, filterRestore: restore });
}

export function toggleActionTimelineTurn(view: View, turnId: string): void {
  if (!view || view !== S._timelineView || !turnId || view.searchNeedle) return;
  const snapshot = actionTimelineFilterScrollSnapshot(view),
    collapsing = !view.collapsedTurns.has(turnId);
  if (collapsing) view.collapsedTurns.add(turnId);
  else view.collapsedTurns.delete(turnId);
  if (collapsing) {
    const selected = view.groups.find(
      (group: Group) => group.group_id === S.actionTimelineSelectedGroupId,
    );
    if (selected && selected.turn_id === turnId) {
      S.actionTimelineSelectedGroupId = null;
      S.actionTimelineSelectedBranchId = null;
    }
  }
  view.restoreFocusTurnId = turnId;
  view.autoLoadArmed = false;
  updateActionTimelineLedger({ direction: "fold", filterChanged: true, filterRestore: snapshot });
}

function createActionTimelineView(rootFrameId: string, branchId: string): View {
  if (liveTimelineView) destroyActionTimelineView(liveTimelineView);
  const region = el("div", "timeline-ledger-region");
  region.dataset.rootFrameId = rootFrameId;
  region.dataset.branchId = branchId;
  region.style.setProperty("--timeline-row-height", ACTION_TIMELINE_ROW_HEIGHT + "px");
  const search = createActionTimelineToolbar();
  region.appendChild(search.shell);
  const overview = createActionTimelineOverview();
  region.appendChild(overview.shell);
  const inspectorHost = el("div", "timeline-inspector-host hidden");
  region.appendChild(inspectorHost);
  const filterEmpty = el(
    "div",
    "workbench-empty timeline-filter-empty hidden",
    t("timeline.overview.emptySelection"),
  );
  region.appendChild(filterEmpty);
  const ledgerHelp = el("div", "timeline-ledger-keyboard-help", t("timeline.ledger.keyboard"));
  ledgerHelp.id = "timeline-ledger-keyboard-help";
  region.appendChild(ledgerHelp);
  const scroll = el("div", "timeline-ledger-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", t("timeline.title"));
  scroll.setAttribute("aria-describedby", ledgerHelp.id);
  const table = el("table", "timeline-ledger") as HTMLTableElement;
  table.setAttribute("role", "table");
  table.setAttribute("aria-colcount", "5");
  const thead = el("thead"),
    header = el("tr");
  thead.setAttribute("role", "rowgroup");
  header.setAttribute("role", "row");
  header.setAttribute("aria-rowindex", "1");
  const headerColumns: Array<[string, string]> = [
    ["timeline.column.ordinal", "timeline-ledger-ordinal"],
    ["timeline.column.kind", "timeline-ledger-kind"],
    ["timeline.column.action", "timeline-ledger-title"],
    ["timeline.duration", "timeline-ledger-duration"],
    ["timeline.tokens", "timeline-ledger-tokens"],
  ];
  headerColumns.forEach(([key, className], column) => {
    const th = el("th", className, t(key)) as HTMLTableCellElement;
    th.scope = "col";
    th.dataset.i18nKey = key;
    th.setAttribute("role", "columnheader");
    th.setAttribute("aria-colindex", String(column + 1));
    header.appendChild(th);
  });
  thead.appendChild(header);
  table.appendChild(thead);
  const tbody = el("tbody", "timeline-ledger-body");
  tbody.setAttribute("role", "rowgroup");
  table.appendChild(tbody);
  scroll.appendChild(table);
  region.appendChild(scroll);
  const view: View = {
    rootFrameId,
    branchId,
    region,
    search,
    overview,
    inspectorHost,
    filterEmpty,
    ledgerHelp,
    scroll,
    table,
    thead,
    tbody,
    allGroups: [],
    groups: [],
    entries: [],
    initialized: false,
    followTail: true,
    scrollTop: 0,
    scrollLeft: 0,
    headerHeight: 0,
    start: 0,
    end: 0,
    autoLoadArmed: true,
    autoLoadCursor: null,
    raf: 0,
    resizeObserver: null,
    language: LANG,
    searchQuery: "",
    searchNeedle: "",
    searchIndex: new Map(),
    collapsedTurns: new Set(),
    preFilterScroll: null,
    pendingPrependRestore: null,
    restoreFocusTurnId: null,
  };
  search.input.oninput = () => changeActionTimelineSearch(view, search.input.value);
  search.input.onkeydown = (event: KeyboardEvent) => {
    if (event.key === "Escape" && view.searchNeedle) {
      event.preventDefault();
      changeActionTimelineSearch(view, "");
    }
  };
  search.clearButton.onclick = (event: Event) => {
    event.preventDefault();
    search.input.focus();
    changeActionTimelineSearch(view, "");
  };
  overview.svg.addEventListener("pointermove", (event: PointerEvent) =>
    actionTimelineOverviewPointerMove(view, event),
  );
  overview.svg.addEventListener("pointerdown", (event: PointerEvent) =>
    beginActionTimelineOverviewGesture(view, event),
  );
  overview.svg.addEventListener("pointerup", (event: PointerEvent) =>
    finishActionTimelineOverviewGesture(view, event),
  );
  overview.svg.addEventListener("pointercancel", (event: PointerEvent) =>
    cancelActionTimelineOverviewGesture(view, event),
  );
  overview.svg.addEventListener("lostpointercapture", (event: PointerEvent) =>
    cancelActionTimelineOverviewGesture(view, event),
  );
  overview.svg.addEventListener("pointerleave", (event: PointerEvent) => {
    if (overview.gesture) return;
    if (
      event.relatedTarget === overview.tooltip ||
      overview.tooltip.contains(event.relatedTarget as Node)
    )
      return;
    scheduleActionTimelineOverviewHoverClear(view);
  });
  overview.tooltip.addEventListener("pointerenter", () => {
    overview.tooltipHovered = true;
    cancelActionTimelineOverviewHoverClear(view);
  });
  overview.tooltip.addEventListener("pointerleave", (event: PointerEvent) => {
    overview.tooltipHovered = false;
    if (event.relatedTarget === overview.svg || overview.svg.contains(event.relatedTarget as Node))
      return;
    scheduleActionTimelineOverviewHoverClear(view);
  });
  overview.svg.addEventListener(
    "wheel",
    (event: WheelEvent) => actionTimelineOverviewWheel(view, event),
    { passive: false },
  );
  overview.svg.addEventListener("contextmenu", (event: Event) => event.preventDefault());
  overview.shell.addEventListener("keydown", (event: KeyboardEvent) =>
    actionTimelineOverviewKeydown(view, event),
  );
  overview.shell.addEventListener("focus", () => {
    const groupId =
      overview.keyboardGroupId ||
      (overview.model.byId.has(S.actionTimelineSelectedGroupId)
        ? S.actionTimelineSelectedGroupId
        : (overview.model.items[0] || {}).groupId);
    if (groupId) showActionTimelineOverviewKeyboardItem(view, groupId);
  });
  overview.shell.addEventListener("focusout", (event: FocusEvent) => {
    if (!overview.shell.contains(event.relatedTarget as Node))
      clearActionTimelineOverviewHover(view);
  });
  overview.dismissKeydown = (event: KeyboardEvent) => {
    if (
      event.key === "Escape" &&
      view === S._timelineView &&
      (overview.hoverTimer || overview.hoverGroupId)
    ) {
      clearActionTimelineOverviewHover(view);
      event.preventDefault();
    }
  };
  document.addEventListener("keydown", overview.dismissKeydown);
  overview.clearButton.onclick = (event: Event) => {
    event.stopPropagation();
    clearActionTimelineOverviewSelection(view);
  };
  overview.zoomInButton.onclick = (event: Event) => {
    event.stopPropagation();
    actionTimelineOverviewZoomAt(view, 0.75, 0.5);
  };
  overview.zoomOutButton.onclick = (event: Event) => {
    event.stopPropagation();
    actionTimelineOverviewZoomAt(view, 4 / 3, 0.5);
  };
  overview.panEarlierButton.onclick = (event: Event) => {
    event.stopPropagation();
    const span = overview.viewEnd - overview.viewStart;
    actionTimelineOverviewPanBy(view, -span * 0.1);
  };
  overview.panLaterButton.onclick = (event: Event) => {
    event.stopPropagation();
    const span = overview.viewEnd - overview.viewStart;
    actionTimelineOverviewPanBy(view, span * 0.1);
  };
  overview.prefixButton.addEventListener("pointerdown", (event: Event) => event.stopPropagation());
  overview.prefixButton.onclick = (event: Event) => {
    event.stopPropagation();
    void loadEarlierActionTimeline();
    overview.restoreFocusAfterPrefix = !!S._timelineHistoryLoading;
  };
  scroll.addEventListener("scroll", () => actionTimelineViewportScrolled(view), { passive: true });
  scroll.addEventListener("keydown", (event: KeyboardEvent) => {
    if (
      event.target !== scroll ||
      !view.entries.length ||
      !["Enter", "ArrowDown", "Home"].includes(event.key)
    )
      return;
    const headerHeight = actionTimelineHeaderHeight(view);
    const firstVisible = Math.max(
      0,
      Math.min(
        view.entries.length - 1,
        Math.floor(Math.max(0, view.scroll.scrollTop - headerHeight) / ACTION_TIMELINE_ROW_HEIGHT),
      ),
    );
    event.preventDefault();
    focusActionTimelineEntry(view, event.key === "Home" ? 0 : firstVisible);
  });
  table.addEventListener("keydown", (event: KeyboardEvent) =>
    actionTimelineLedgerKeydown(view, event),
  );
  if (typeof ResizeObserver !== "undefined") {
    view.resizeObserver = new ResizeObserver(() => scheduleActionTimelineWindow(view));
    view.resizeObserver.observe(scroll);
  }
  S._timelineView = view;
  liveTimelineView = view;
  return view;
}

function actionTimelineLedger(
  _groups: Group[],
  branchScope: string,
  rootFrameScope: string,
): HTMLElement {
  let view = S._timelineView;
  if (!actionTimelineViewMatches(view, rootFrameScope, branchScope)) {
    destroyActionTimelineView(view);
    view = createActionTimelineView(rootFrameScope, branchScope);
  }
  return view.region;
}

function syncActionTimelineInspector(view: View, force = false): void {
  const selected =
    view.groups.find((group: Group) => group.group_id === S.actionTimelineSelectedGroupId) || null;
  const current = view.inspectorHost.firstElementChild;
  if (!selected) {
    view.inspectorHost.replaceChildren();
    view.inspectorHost.classList.add("hidden");
    return;
  }
  view.inspectorHost.classList.remove("hidden");
  if (
    force ||
    !current ||
    current._timelineGroup !== selected ||
    current._timelineLanguage !== LANG
  ) {
    const restoreCloseFocus = !!(current && current.contains(document.activeElement));
    const next = actionTimelineInspector(selected);
    view.inspectorHost.replaceChildren(next);
    if (restoreCloseFocus) {
      const close = next.querySelector("button");
      if (close) {
        try {
          close.focus({ preventScroll: true });
        } catch {
          close.focus();
        }
      }
    }
  }
}

function reconcileActionTimelineWindow(view: View, force = false): void {
  if (!view || view !== S._timelineView) return;
  const entries = view.entries,
    scroll = view.scroll;
  const viewportHeight = scroll.clientHeight || ACTION_TIMELINE_ROW_HEIGHT * 12;
  const headerHeight = actionTimelineHeaderHeight(view);
  const viewportStart = Math.max(0, scroll.scrollTop - headerHeight);
  const viewportEnd = Math.max(0, scroll.scrollTop + viewportHeight - headerHeight);
  const start = Math.max(
    0,
    Math.floor(viewportStart / ACTION_TIMELINE_ROW_HEIGHT) - ACTION_TIMELINE_OVERSCAN,
  );
  const end = Math.min(
    entries.length,
    Math.ceil(viewportEnd / ACTION_TIMELINE_ROW_HEIGHT) + ACTION_TIMELINE_OVERSCAN,
  );
  const activeEl = document.activeElement as HTMLElement | null;
  const activeRow =
    activeEl && activeEl.closest ? activeEl.closest(".timeline-ledger-row") : null;
  const activeGroupId = activeRow && (activeRow as HTMLElement).dataset.groupId,
    activeTurnId = activeRow && !activeGroupId && (activeRow as HTMLElement).dataset.turnId;
  const requestedFocusGroupId = S._timelineRestoreFocusGroupId;
  S._timelineRestoreFocusGroupId = null;
  const requestedFocusTurnId = view.restoreFocusTurnId;
  view.restoreFocusTurnId = null;
  const reusableRows = new Map<string, HTMLTableRowElement>(),
    reusableTurns = new Map<string, HTMLTableRowElement>();
  view.tbody
    .querySelectorAll(".timeline-ledger-row[data-group-id]")
    .forEach((row: HTMLTableRowElement) => {
      if (row.dataset.groupId) reusableRows.set(row.dataset.groupId, row);
    });
  view.tbody
    .querySelectorAll(".timeline-turn-summary[data-turn-id]")
    .forEach((row: HTMLTableRowElement) => {
      if (row.dataset.turnId) reusableTurns.set(row.dataset.turnId, row);
    });
  const fragment = document.createDocumentFragment();
  entries.slice(start, end).forEach((entry: any, offset: number) => {
    const index = start + offset,
      firstRow = index === 0;
    let row: HTMLTableRowElement;
    if (entry.type === "turn") {
      row = reusableTurns.get(entry.turnId)!;
      const signature = entry.stats.count + ":" + entry.stats.duration;
      if (
        force ||
        !row ||
        (row as any)._timelineTurnBoundary !== entry.turnBoundary ||
        (row as any)._timelineTurnSignature !== signature ||
        (row as any)._timelineBranchScope !== view.branchId ||
        (row as any)._timelineLanguage !== LANG ||
        (row as any)._timelineFirstRow !== firstRow
      ) {
        row = actionTimelineTurnSummaryRow(entry, row, view.branchId, firstRow);
      }
    } else {
      const group = entry.group,
        selected = group.group_id === S.actionTimelineSelectedGroupId;
      row = reusableRows.get(group.group_id)!;
      const signature = entry.stats ? entry.stats.count + ":" + entry.stats.duration : "";
      if (
        force ||
        !row ||
        (row as any)._timelineGroup !== group ||
        (row as any)._timelineTurnBoundary !== entry.turnBoundary ||
        (row as any)._timelineSelected !== selected ||
        (row as any)._timelineBranchScope !== view.branchId ||
        (row as any)._timelineLanguage !== LANG ||
        (row as any)._timelineFirstRow !== firstRow ||
        (row as any)._timelineTurnStart !== entry.turnStart ||
        (row as any)._timelineTurnSignature !== signature ||
        (row as any)._timelineFoldable !== entry.foldable ||
        (row as any)._timelineSearchMatch !== !!view.searchNeedle
      ) {
        row = actionTimelineLedgerRow(
          group,
          row,
          entry.turnBoundary,
          selected,
          view.branchId,
          firstRow,
          {
            turnStart: entry.turnStart,
            turnId: entry.turnId,
            stats: entry.stats,
            foldable: entry.foldable,
            searchMatch: !!view.searchNeedle,
          },
        );
      }
    }
    row.style.transform = `translateY(${index * ACTION_TIMELINE_ROW_HEIGHT}px)`;
    row.setAttribute("aria-rowindex", String(index + 2));
    fragment.appendChild(row);
  });
  view.tbody.replaceChildren(fragment);
  view.start = start;
  view.end = end;
  const focusGroupId = requestedFocusGroupId || activeGroupId,
    focusTurnId = requestedFocusTurnId || activeTurnId;
  if (focusGroupId) {
    const focusRow = (
      Array.from(
        view.tbody.querySelectorAll(".timeline-ledger-row[data-group-id]"),
      ) as HTMLElement[]
    ).find((row) => row.dataset.groupId === focusGroupId);
    const group = view.groups.find((item: Group) => item.group_id === focusGroupId);
    const summaryRow =
      !focusRow && group
        ? (
            Array.from(
              view.tbody.querySelectorAll(".timeline-turn-summary[data-turn-id]"),
            ) as HTMLElement[]
          ).find((row) => row.dataset.turnId === group.turn_id)
        : null;
    const focusTarget = focusRow
      ? focusRow.querySelector(".timeline-row-button")
      : summaryRow && summaryRow.querySelector(".timeline-turn-toggle");
    if (focusTarget && document.activeElement !== focusTarget) {
      try {
        (focusTarget as HTMLElement).focus({ preventScroll: true });
      } catch {
        (focusTarget as HTMLElement).focus();
      }
    }
  } else if (focusTurnId) {
    const turnRow = (
      Array.from(
        view.tbody.querySelectorAll(".timeline-ledger-row[data-turn-id]"),
      ) as HTMLElement[]
    ).find((row) => row.dataset.turnId === focusTurnId);
    const focusTarget =
      turnRow &&
      (turnRow.querySelector(".timeline-turn-toggle") ||
        turnRow.querySelector(".timeline-row-button"));
    if (focusTarget && document.activeElement !== focusTarget) {
      try {
        (focusTarget as HTMLElement).focus({ preventScroll: true });
      } catch {
        (focusTarget as HTMLElement).focus();
      }
    }
  }
}

export function updateActionTimelineLedger(options: any = {}): void {
  if (S.activeTab !== "timeline") return;
  const timeline = S.actionTimeline || {},
    allGroups = sortedActionTimelineGroups(timeline);
  const rootFrameScope = actionTimelineRootScope(timeline),
    branchScope = actionTimelineBranchScope(timeline, allGroups);
  const view = S._timelineView;
  if (
    !allGroups.length ||
    !actionTimelineViewMatches(view, rootFrameScope, branchScope) ||
    !view.region.isConnected
  ) {
    renderActionTimeline();
    return;
  }
  const previousVisibleGroups = view.groups;
  const force = view.language !== LANG;
  view.allGroups = allGroups;
  view.language = LANG;
  const searchGroups = searchActionTimelineGroups(view, allGroups);
  drawActionTimelineOverview(view, searchGroups, force, allGroups);
  const groups = filteredActionTimelineGroups(view, searchGroups),
    entries = actionTimelineLedgerEntries(view, groups);
  const selectedHasActionRow = entries.some(
    (entry) => entry.type === "group" && entry.group.group_id === S.actionTimelineSelectedGroupId,
  );
  if (
    S.actionTimelineSelectedBranchId !== branchScope ||
    !groups.some((group: Group) => group.group_id === S.actionTimelineSelectedGroupId) ||
    !selectedHasActionRow
  ) {
    S.actionTimelineSelectedGroupId = null;
    S.actionTimelineSelectedBranchId = null;
  }
  const previousVisibleIds = new Set(
    previousVisibleGroups.map((group: Group) => group.group_id),
  );
  const tailAdded =
    !options.filterChanged && groups.some((group: Group) => !previousVisibleIds.has(group.group_id));
  view.groups = groups;
  view.entries = entries;
  syncActionTimelineOverviewDecorations(view);
  syncActionTimelineSearchToolbar(
    view,
    allGroups.length,
    groups.length,
    searchGroups.length,
    force,
  );
  view.search.shell.dataset.visibleCount = String(groups.length);
  view.table.setAttribute("aria-rowcount", String(entries.length + 1));
  view.table.setAttribute("aria-label", t("timeline.title"));
  view.scroll.setAttribute("aria-label", t("timeline.title"));
  view.tbody.style.height = entries.length * ACTION_TIMELINE_ROW_HEIGHT + "px";
  const filterEmpty = (view.overview.selection || view.searchNeedle) && !groups.length;
  view.filterEmpty.classList.toggle("hidden", !filterEmpty);
  if (filterEmpty)
    view.filterEmpty.textContent = t(
      view.searchNeedle
        ? view.overview.selection && searchGroups.length
          ? "timeline.search.emptySelection"
          : "timeline.search.empty"
        : "timeline.overview.emptySelection",
      searchGroups.length,
    );
  view.overview.selectionStatus.dataset.matchCount = String(groups.length);
  if (force) {
    view.thead.querySelectorAll("th[data-i18n-key]").forEach((th: HTMLElement) => {
      th.textContent = t(th.dataset.i18nKey || "");
    });
    view.ledgerHelp.textContent = t("timeline.ledger.keyboard");
    if (!filterEmpty) view.filterEmpty.textContent = t("timeline.overview.emptySelection");
  }
  syncActionTimelineInspector(view, force);
  const snapshot = options.prependSnapshot,
    pendingPrependRestore = view.pendingPrependRestore;
  view.pendingPrependRestore = null;
  if (snapshot && snapshot.node === view.scroll) {
    const delta = view.scroll.scrollHeight - snapshot.scrollHeight;
    view.scroll.scrollTop = snapshot.scrollTop + delta;
    view.followTail =
      !!snapshot.followTail &&
      actionTimelineBottomDistance(view) <= ACTION_TIMELINE_BOTTOM_THRESHOLD;
  } else if (options.filterChanged || pendingPrependRestore) {
    const restore = options.filterRestore || pendingPrependRestore;
    if (restore && restore.followTail)
      view.scroll.scrollTop = Math.max(0, view.scroll.scrollHeight - view.scroll.clientHeight);
    else if (restore && (restore.entryKey || restore.groupId || restore.turnId)) {
      let index = entries.findIndex((entry) => actionTimelineEntryKey(entry) === restore.entryKey);
      if (index < 0 && restore.groupId)
        index = actionTimelineEntryIndexForGroup(view, restore.groupId);
      if (index < 0 && restore.turnId)
        index = entries.findIndex((entry) => (entry as any).turnId === restore.turnId);
      const headerHeight = actionTimelineHeaderHeight(view);
      view.scroll.scrollTop =
        index >= 0
          ? Math.max(0, headerHeight + index * ACTION_TIMELINE_ROW_HEIGHT + restore.offset)
          : 0;
    } else view.scroll.scrollTop = 0;
    view.followTail = !!(restore && restore.followTail);
    view.initialized = true;
  } else if (!view.initialized && entries.length && view.scroll.clientHeight > 0) {
    view.scroll.scrollTop = Math.max(0, view.scroll.scrollHeight - view.scroll.clientHeight);
    view.initialized = true;
    view.followTail = true;
  } else if (view.initialized && view.followTail && tailAdded) {
    view.scroll.scrollTop = Math.max(0, view.scroll.scrollHeight - view.scroll.clientHeight);
  } else if (view.initialized) {
    view.scroll.scrollTop = view.scrollTop;
  }
  view.scroll.scrollLeft = view.scrollLeft;
  if (view.scroll.clientHeight > 0) {
    view.scrollTop = view.scroll.scrollTop;
    view.scrollLeft = view.scroll.scrollLeft;
  }
  reconcileActionTimelineWindow(view, force);
  syncActionTimelineHistoryState();
  if (!view.initialized && entries.length) scheduleActionTimelineWindow(view);
}

function recoveryIsCurrentBranch(actions: any): boolean {
  if (!actions || !S.currentId) return false;
  const projectedBranch = publicText(S.branchState && S.branchState.branch_id, 96) || S.currentId;
  return actions.root_frame_id === S.currentId && actions.branch_id === projectedBranch;
}

async function executeRecoveryAction(actionId: string): Promise<void> {
  const projection = S.recoveryActions;
  const action = projection && (projection.actions || []).find((item: any) => item.id === actionId);
  if (
    !(RECOVERY_ACTION_IDS as readonly string[]).includes(actionId) ||
    !action ||
    !action.enabled ||
    !recoveryIsCurrentBranch(projection) ||
    S._recoveryActionLoading
  )
    return;
  const frameId = S.currentId;
  if (actionId === "restart_fresh") {
    if (!(await askConfirm(t("recovery.freshConfirm"), { danger: true }))) return;
    if (S.currentId !== frameId || S._recoveryActionLoading) return;
  }
  S._recoveryActionLoading = actionId;
  delete S.workbenchErrors.recoveryAction;
  dropHint("recovery");
  renderActionTimeline();
  try {
    await api(`/frames/${frameId}/recovery/actions/${actionId}`, {
      method: "POST",
      body: JSON.stringify({
        branch_id: projection.branch_id,
        confirm: actionId === "restart_fresh",
      }),
    });
    await Promise.all([
      loadWorkbenchState(frameId, true),
      Promise.resolve(laneCall("loadExecutionLog", frameId)),
    ]);
    if (S.currentId === frameId) hint(t("recovery.action.done"));
  } catch (error) {
    if (S.currentId === frameId) {
      S.workbenchErrors.recoveryAction = () => actionErrorText(error);
      hintRefusal(() => t("recovery.action.failed", actionErrorText(error)), "recovery");
    }
  } finally {
    if (S.currentId === frameId && S._recoveryActionLoading === actionId) {
      S._recoveryActionLoading = null;
      renderActionTimeline();
    }
  }
}

function recoveryTimelineCard(state: any, actionsState: any): HTMLElement {
  const hasActionsProjection = !!actionsState;
  state = state || {};
  actionsState = actionsState || sanitizeRecoveryActions({});
  const status = publicText(state.status || actionsState.state || "none", 32);
  const statusClass = String(status).toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
  const card = el("article", "timeline-card kind-recovery status-" + statusClass);
  card.setAttribute("data-action-kind", "recovery");
  const head = el("div", "timeline-card-head"),
    kind = el("span", "timeline-kind");
  kind.appendChild(iconEl("refresh", 14));
  kind.appendChild(el("span", null, t("recovery.title")));
  head.appendChild(kind);
  head.appendChild(el("span", "timeline-status", workbenchWord("wb.recovery.", status)));
  card.appendChild(head);
  if (state.message) card.appendChild(el("div", "timeline-card-title", state.message));
  // M-64: the checkpoint's internal id is a tooltip, not a line of the card.
  if (actionsState.checkpoint_id)
    card.title = t("recovery.checkpoint", shortRuntime(actionsState.checkpoint_id));
  if (state.progress != null) {
    const track = el("div", "recovery-progress");
    const bar = el("span");
    bar.style.width = Math.round(state.progress * 100) + "%";
    track.appendChild(bar);
    card.appendChild(track);
  }
  const currentBranch = recoveryIsCurrentBranch(actionsState),
    list = el("div", "recovery-action-list");
  (actionsState.actions || []).forEach((action: any) => {
    const row = el("div", "recovery-action-row");
    const loading = S._recoveryActionLoading === action.id;
    const reason = !hasActionsProjection
      ? t("recovery.action.unavailable")
      : !currentBranch
        ? t("recovery.action.currentOnly")
        : recoveryActionWords(action);
    row.appendChild(
      disabledWorkbenchButton(
        loading ? t("recovery.action.loading") : t("recovery.action." + action.id),
        !!(currentBranch && action.enabled && !S._recoveryActionLoading),
        () => executeRecoveryAction(action.id),
        reason,
        "recovery:" + action.id,
      ),
    );
    row.appendChild(el("span", "recovery-action-reason", reason));
    list.appendChild(row);
  });
  card.appendChild(list);
  const failed = errorWords("recoveryAction");
  if (failed) card.appendChild(silentNote("timeline-error", t("recovery.action.failed", failed)));
  (state.log || []).slice(-12).forEach((entry: any) => {
    const row = el("div", "recovery-log-row");
    row.appendChild(el("span", "timeline-pill", entry.status || "event"));
    row.appendChild(el("span", "recovery-log-message", entry.message || ""));
    card.appendChild(row);
  });
  return card;
}

function panelShell(title: string, className: string): HTMLElement {
  const panel = el("section", "workbench-panel " + className);
  panel.appendChild(el("div", "workbench-panel-title", title));
  return panel;
}

function branchCapability(name: string): boolean {
  return !!(S.branchState && S.branchState.capabilities && S.branchState.capabilities[name]);
}

function branchCapabilityReason(name: string): string {
  return publicText(
    S.branchState && S.branchState.capability_reasons && S.branchState.capability_reasons[name],
    200,
  );
}

/** Names a control so focus can follow it into a rebuilt panel. */
function focusKey<T extends HTMLElement>(node: T, key: string): T {
  node.dataset.focusKey = key;
  return node;
}

/** Names a <details> (and its summary) so a rebuilt panel can reopen it. */
function detailsKey(details: HTMLElement, key: string): void {
  details.dataset.detailsKey = key;
  const summary = details.querySelector("summary");
  if (summary) focusKey(summary as HTMLElement, "summary:" + key);
}

function disabledWorkbenchButton(
  label: string,
  enabled: boolean,
  action: () => void,
  disabledReason?: string,
  key?: string,
): HTMLButtonElement {
  const button = el("button", "outline-btn small", label) as HTMLButtonElement;
  if (key) focusKey(button, key);
  button.disabled = !enabled;
  button.title = enabled ? label : disabledReason || t("nb.action.unavailable");
  if (enabled) button.onclick = action;
  return button;
}

/**
 * Why a branch action failed: in the panel, and on the status line. The action
 * may come from the sidebar with another tab in front, and when another
 * window's switch refused it, the re-read that follows empties the panel's.
 * `tell`: whoever started the action says it, as part of more.
 */
function branchActionFailed(error: unknown, tell?: (why: () => string) => void): void {
  const why = () => actionErrorText(error);
  S.workbenchErrors.branchAction = why;
  if (tell) tell(why);
  else hintRefusal(() => t("branch.actionFailed", why()), "branch");
}

/** Such an error is kept as a way to say it, so that the words follow the language; "" for none. */
function errorWords(name: "branchAction" | "recoveryAction"): string {
  const error = S.workbenchErrors[name];
  return typeof error === "function" ? error() : error || "";
}

/** What the panel says and the status line as well: the line is read out, so this is not. */
function silentNote(className: string, text: string): HTMLElement {
  const note = el("div", className, text);
  note.setAttribute("aria-live", "off");
  return note;
}

/** A branch action starts: the panel shows it at work, and what the last one said goes, also from the line. */
function startBranchAction(action: string): void {
  S._branchActionLoading = action;
  delete S.workbenchErrors.branchAction;
  toldMoves.clear();
  dropHint("branch");
  renderActionTimeline();
}

async function createSessionCheckpoint(): Promise<void> {
  if (!S.currentId || !branchCapability("checkpoint") || S._branchActionLoading) return;
  const frameId = S.currentId;
  startBranchAction("checkpoint");
  try {
    await api(`/frames/${frameId}/branches/checkpoints`, {
      method: "POST",
      body: JSON.stringify({ branch_id: (S.branchState || {}).branch_id }),
    });
    await loadWorkbenchState(frameId, true);
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
    }
  }
}

async function forkSessionCheckpoint(checkpointId: string): Promise<void> {
  if (!S.currentId || !branchCapability("fork") || !checkpointId || S._branchActionLoading) return;
  checkpointId = publicText(checkpointId, 96);
  const frameId = S.currentId;
  const requestedName = await askText(t("branch.forkName"), t("branch.forkDefault", shortRuntime(checkpointId)));
  if (requestedName === null || S.currentId !== frameId || S._branchActionLoading) return;
  const name = publicText(String(requestedName).trim(), 120);
  startBranchAction("fork:" + checkpointId);
  try {
    const body: Record<string, string> = { from_checkpoint_id: checkpointId };
    if (name) body.name = name;
    await api(`/frames/${frameId}/branches/fork`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    await loadWorkbenchState(frameId, true);
    if (S.currentId === frameId) hintThroughReread(() => t("branch.forked", shortRuntime(checkpointId)), "branch");
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
    }
  }
}

/**
 * M-73: what the last activation left this session's kernel with. The branch
 * panel shows it beside "Restart kernel and restore" until the kernel is
 * restored, the branch changes, or the session does.
 */
let branchKernel: {
  frameId: string;
  branchId: string;
  outcome: KernelOutcome;
  restoring: boolean;
} | null = null;

/**
 * Where the branch of the open session was put last, by a switch or a revert in
 * this window or another one: the branch and its checkpoint, which the server's
 * event and its answer both name.
 */
let branchAt = "";
/** Those that the events have told of since this window's last request: they may be ahead of its answer. */
const toldMoves = new Set<string>();

/** The answer of this window's last switch, revert or undo. `filesBack`: no file that it names is gone now. */
let branchAnswer: { branchId: string; at: string; since: number; result: unknown; filesBack: boolean } | null = null;

/** What is said of the open branch may have changed: on the status line, and in the panel. */
function sayBranchAgain(): void {
  keepLastingHint();
  scheduleActionTimelineRender();
}
[artifacts, artifactsFrameGeneration].forEach((list) =>
  (list as { subscribe(changed: () => void): unknown }).subscribe(() => {
    if (!branchAnswer || branchAnswer.filesBack) return;
    // Once all are back the sentence is over: who deletes one of them again knows that.
    if (!branchDeletedText(1)) branchAnswer.filesBack = true;
    sayBranchAgain();
  }),
);
// It goes with the session, like the line: what is done to the branch meanwhile is not told here.
currentId.subscribe(() => {
  branchAnswer = null;
});

/** The server says that the branch was switched or reverted, here or in another window. */
export function noteBranchMove(branchId: string, checkpointId: string): void {
  branchAt = branchId + "/" + checkpointId;
  toldMoves.add(branchAt);
  // For good: a branch that nobody changed has the same checkpoint when it is opened again.
  if (branchAnswer?.at !== branchAt) branchAnswer = null;
  sayBranchAgain();
}

/** The same from the answer to this window's request, unless another window's was told of since. */
function ownBranchMove(branchId: string, checkpointId: string, result: unknown): string {
  const at = branchId + "/" + checkpointId;
  if (!toldMoves.has(at)) branchAt = at;
  branchAnswer = { branchId, at, since: _openGen.value, result, filesBack: !deletedFilesText(result, 1) };
  return at;
}

/** How many deleted files the status line names, which is one line, and the panel. */
const HINT_DELETED_FILES = 3;
const PANEL_DELETED_FILES = 8;

/**
 * The sentence about them, on the line and in the panel: without a file that
 * the session has again (only a list that was read since tells), and nothing
 * once the branch was put elsewhere.
 */
function branchDeletedText(most: number): string {
  const gone = branchAnswer;
  if (!gone || gone.filesBack || gone.at !== branchAt) return "";
  const read = artifactsFrameId.value === S.currentId && artifactsFrameGeneration.value > gone.since;
  const listed = read ? (artifacts.value as any[]) : [];
  return deletedFilesText(gone.result, most, listed.map((row) => row && row.filename));
}

/** The same about what the checkpoint has no copy of. */
function branchStateText(): string {
  return branchAnswer?.at === branchAt ? stateGapText(branchAnswer.result) : "";
}

function sentences(...parts: string[]): string {
  return parts.filter(Boolean).join(LANG === "zh" ? "" : " ");
}

/** What the status line says of both. */
function branchGapsText(): string {
  return sentences(branchStateText(), branchDeletedText(HINT_DELETED_FILES));
}

/**
 * Say something about the branch as this window's own request left it. It stays
 * through the re-read that the request itself brings on, until the branch is
 * put elsewhere, which may have happened already.
 */
function sayOfBranch(at: string, say: () => string): void {
  const now = () => (branchAt === at ? say() : "");
  if (now()) hintThroughReread(now, "branch");
}

async function restoreActivatedBranch(): Promise<void> {
  const pending = branchKernel;
  if (!pending || pending.restoring || pending.frameId !== S.currentId) return;
  pending.restoring = true;
  dropHint("branch");
  const at = branchAt;
  renderActionTimeline();
  const outcome = await restoreBranchKernel(pending.frameId, pending.branchId);
  if (branchKernel !== pending) return;
  pending.restoring = false;
  pending.outcome = outcome;
  if (S.currentId === pending.frameId) {
    invalidateKernelCache();
    await Promise.all([
      loadWorkbenchState(pending.frameId, true),
      Promise.resolve(laneCall("loadExecutionLog", pending.frameId)),
    ]);
    if (S.currentId !== pending.frameId) return;
    if (outcome.status === "failed" && outcome.message) hintRefusal(() => kernelGapText(outcome), "branch");
    else sayOfBranch(at, () => kernelGapText(outcome));
  }
  renderActionTimeline();
}

/**
 * Switch the open session to one of its branches. True once the switch
 * happened. `confirmed`: the caller already asked this confirm (VIEW-2: a
 * fork from a question asks before the branch exists), and `name` is the
 * branch's name when the branch list does not have it yet. `refused` is given
 * the reason when it did not happen, to say it instead of this function.
 */
export async function activateSessionBranch(
  branchId: string,
  options: { confirmed?: boolean; name?: string; refused?: (why: () => string) => void } = {},
): Promise<boolean> {
  branchId = publicText(branchId, 96);
  if (!S.currentId || !branchId || !branchCapability("activate") || S._branchActionLoading) return false;
  const target = ((S.branchState && S.branchState.branches) || []).find(
    (branch: any) => branch && branch.branch_id === branchId,
  );
  // M-73: the kernel stopped and its variables were gone without a word.
  const frameId = S.currentId;
  const name = () =>
    publicText(options && options.name, 120) || branchDisplayName(target || { branch_id: branchId }, frameId);
  if (!(options && options.confirmed === true) && !(await askConfirm(branchT("branch.activateConfirm", name()))))
    return false;
  if (S.currentId !== frameId || S._branchActionLoading) return false;
  startBranchAction("activate:" + branchId);
  let switched = false;
  try {
    const result = (await api(
      `/frames/${encodeURIComponent(frameId)}/branches/${encodeURIComponent(branchId)}/activate`,
      { method: "POST", body: "{}" },
    )) as { checkpoint_id?: unknown } | null;
    if (S.currentId !== frameId) return false;
    switched = true;
    const at = ownBranchMove(branchId, publicText(result && result.checkpoint_id, 96), result);
    invalidateKernelCache();
    S.cells = [];
    S.liveCells = [];
    S._liveCell = null;
    pendingReplIdentity.value = null;
    const outcome = kernelOutcome(result);
    branchKernel = outcome.status === "active" ? null : { frameId, branchId, outcome, restoring: false };
    await Promise.resolve(laneCall("openConversation", frameId, S.project, { resetHistory: true }));
    // The switch happened: not an error, and no "inspect Recovery" errand.
    if (S.currentId === frameId)
      sayOfBranch(at, () => sentences(switchedText(name(), outcome), branchGapsText()));
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error, switched ? undefined : options && options.refused);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
      laneCall("renderNotebook");
    }
  }
  return switched;
}

async function previewSessionRevert(checkpointId: string): Promise<void> {
  if (!S.currentId || !branchCapability("revert_preview") || S._branchActionLoading) return;
  const frameId = S.currentId;
  startBranchAction("preview:" + checkpointId);
  try {
    const preview = (await api(`/frames/${frameId}/branches/revert-preview`, {
      method: "POST",
      body: JSON.stringify({
        branch_id: (S.branchState || {}).branch_id,
        target_checkpoint_id: checkpointId,
      }),
    })) as { preview?: unknown };
    if (S.currentId === frameId && S.branchState)
      S.branchState = {
        ...S.branchState,
        revert_preview: sanitizeRevertPreview(preview.preview || preview),
      };
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
    }
  }
}

async function applySessionRevert(): Promise<void> {
  const preview = S.branchState && S.branchState.revert_preview;
  if (!preview || !preview.can_apply || !branchCapability("revert") || S._branchActionLoading)
    return;
  const frameId = S.currentId;
  startBranchAction("revert");
  try {
    const response = await api(`/frames/${frameId}/branches/revert`, {
      method: "POST",
      body: JSON.stringify({
        branch_id: preview.branch_id,
        target_checkpoint_id: preview.target_checkpoint_id,
      }),
    });
    const safe = sanitizeRevertMutationResult(response);
    const undo =
      safe.ok && safe.revert_checkpoint_id
        ? {
            branch_id: safe.branch_id || preview.branch_id,
            revert_checkpoint_id: safe.revert_checkpoint_id,
          }
        : null;
    if (S.currentId !== frameId) return;
    const at = ownBranchMove(safe.branch_id || preview.branch_id, safe.revert_checkpoint_id, response);
    await Promise.resolve(laneCall("openConversation", frameId, S.project, { resetHistory: true }));
    if (
      S.currentId === frameId &&
      undo &&
      undo.branch_id === (S.branchState || {}).branch_id
    ) {
      S.branchUndo = undo;
      renderActionTimeline();
    }
    if (S.currentId === frameId) sayOfBranch(at, branchGapsText);
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
    }
  }
}

async function undoSessionRevert(): Promise<void> {
  const undo = S.branchUndo;
  if (
    !S.currentId ||
    !undo ||
    undo.branch_id !== (S.branchState || {}).branch_id ||
    !undo.revert_checkpoint_id ||
    S._branchActionLoading
  )
    return;
  const frameId = S.currentId;
  startBranchAction("undo");
  try {
    const response = await api(`/frames/${frameId}/revert/undo`, {
      method: "POST",
      body: JSON.stringify({
        branch_id: undo.branch_id,
        revert_checkpoint_id: undo.revert_checkpoint_id,
      }),
    });
    if (S.currentId !== frameId) return;
    S.branchUndo = null;
    const safe = sanitizeRevertMutationResult(response),
      at = ownBranchMove(safe.branch_id || undo.branch_id, safe.revert_checkpoint_id, response);
    await Promise.resolve(laneCall("openConversation", frameId, S.project, { resetHistory: true }));
    if (S.currentId === frameId)
      sayOfBranch(at, () => {
        const undone = t("branch.undone"),
          gaps = branchGapsText();
        return gaps ? sentences(undone + (LANG === "zh" ? "。" : "."), gaps) : undone;
      });
  } catch (error) {
    if (S.currentId === frameId) branchActionFailed(error);
  } finally {
    if (S.currentId === frameId) {
      S._branchActionLoading = null;
      renderActionTimeline();
    }
  }
}

/** M-73: what the activation did not bring back, with the one action that can. */
function branchKernelNotice(pending: NonNullable<typeof branchKernel>): HTMLElement {
  const box = el("div", "branch-kernel-gap");
  const gap = el("span", null, kernelGapText(pending.outcome));
  gap.setAttribute("aria-live", "off"); // read out by the status line
  box.appendChild(gap);
  // Otherwise "Restart kernel and restore" is tried again and again.
  const changed = changedFilesText(pending.outcome);
  if (changed) box.appendChild(el("span", null, changed));
  if (pending.outcome.status !== "active") {
    const button = disabledWorkbenchButton(
      pending.restoring ? branchT("branch.restoring") : branchT("branch.restoreKernel"),
      !pending.restoring && !S._branchActionLoading && !S._recoveryActionLoading,
      () => {
        void restoreActivatedBranch();
      },
      undefined,
      "branch-restore-kernel",
    );
    button.title = branchT("branch.restoreKernelTitle");
    box.appendChild(button);
  }
  return box;
}

function currentBranchName(state: any): string {
  const current = ((state && state.branches) || []).find(
    (branch: any) => branch && branch.branch_id === state.branch_id,
  );
  return branchDisplayName(current || { branch_id: state.branch_id }, S.currentId);
}

export function renderBranchPanel(): HTMLElement {
  if (onChildFrame()) {
    // R1-UIA-22: one line instead of controls that can only be refused.
    const note = panelShell(t("timeline.panel.branches"), "branch-panel");
    note.appendChild(el("div", "workbench-empty timeline-child-note", t("timeline.childFrame")));
    return note;
  }
  const panel = panelShell(t("timeline.panel.branches"), "branch-panel"),
    state = S.branchState;
  const busy = !!S._branchActionLoading,
    controls = el("div", "workbench-controls");
  controls.appendChild(
    disabledWorkbenchButton(
      S._branchActionLoading === "checkpoint" ? t("common.loading") : t("branch.checkpoint"),
      !!(branchCapability("checkpoint") && !busy),
      () => {
        void createSessionCheckpoint();
      },
      branchCapabilityReason("checkpoint"),
      "branch-checkpoint",
    ),
  );
  if (S.branchUndo && S.branchUndo.branch_id === (state || {}).branch_id)
    controls.appendChild(
      disabledWorkbenchButton(
        S._branchActionLoading === "undo" ? t("common.loading") : t("branch.undo"),
        !busy,
        () => {
          void undoSessionRevert();
        },
        undefined,
        "branch-undo",
      ),
    );
  panel.appendChild(controls);
  if (state && state.branch_id)
    panel.appendChild(
      el("div", "branch-current-summary", t("branch.currentSummary", currentBranchName(state))),
    );
  // R1-UIA-12: a fork refused for want of a cursor checkpoint (409 by design)
  // says why, not "failed: <the server's English>".
  const failed = errorWords("branchAction");
  if (failed)
    panel.appendChild(
      silentNote(
        "timeline-error",
        isNoCheckpointText(failed) ? branchT("branch.noCheckpoint") : t("branch.actionFailed", failed),
      ),
    );
  if (!state || !(state.branches || []).length) {
    panel.appendChild(el("div", "workbench-empty", t("timeline.noBranch")));
    return panel;
  }
  (state.branches || []).forEach((branch: any) => {
    const row = el("div", "branch-row" + (branch.branch_id === state.branch_id ? " current" : ""));
    const head = el("div", "branch-head");
    head.appendChild(el("span", "branch-name", branchDisplayName(branch, S.currentId)));
    if (branch.branch_id === state.branch_id)
      head.appendChild(el("span", "timeline-pill", t("branch.current")));
    else {
      head.appendChild(el("span", "timeline-pill", t("branch.viewOnly")));
      head.appendChild(
        disabledWorkbenchButton(
          S._branchActionLoading === "activate:" + branch.branch_id
            ? t("branch.activating")
            : t("branch.activate"),
          !!(branch.activatable && branchCapability("activate") && !busy),
          () => activateSessionBranch(branch.branch_id),
          branchCapabilityReason("activate"),
          "branch-activate:" + branch.branch_id,
        ),
      );
    }
    if (branch.head_checkpoint_id) {
      // M-64: the head as "when a question was asked · 10:32:05", not "cp-967e8…".
      const headCheckpoint = (branch.checkpoints || []).find(
        (cp: any) => cp && cp.checkpoint_id === branch.head_checkpoint_id,
      );
      const headId = el(
        "span",
        "branch-head-id",
        t("branch.head", headCheckpoint ? checkpointLabel(headCheckpoint) : shortRuntime(branch.head_checkpoint_id)),
      );
      headId.title = shortRuntime(branch.head_checkpoint_id);
      head.appendChild(headId);
    }
    row.appendChild(head);
    if (
      branchKernel &&
      branch.branch_id === state.branch_id &&
      branchKernel.frameId === S.currentId &&
      branchKernel.branchId === branch.branch_id
    )
      row.appendChild(branchKernelNotice(branchKernel));
    if (branch.branch_id === state.branch_id && branchAnswer?.branchId === state.branch_id) {
      const gap = branchStateText(),
        deleted = branchDeletedText(PANEL_DELETED_FILES);
      if (gap) row.appendChild(silentNote("branch-state-gap", gap));
      if (deleted) row.appendChild(silentNote("branch-files-gone", deleted));
    }
    const cps = el("div", "checkpoint-list"),
      allCheckpoints = branch.checkpoints || [];
    const checkpointRow = (cp: any) => {
      const cpRow = el("div", "checkpoint-row");
      // M-64: when and why, not "cp-33f1… cursor_cell"; the id stays in the tooltip.
      cpRow.title = shortRuntime(cp.checkpoint_id);
      cpRow.appendChild(el("span", "checkpoint-reason", checkpointLabel(cp)));
      const actions = el("span", "checkpoint-actions");
      actions.appendChild(
        disabledWorkbenchButton(
          S._branchActionLoading === "fork:" + cp.checkpoint_id
            ? t("common.loading")
            : t("branch.fork"),
          !!(branchCapability("fork") && !busy),
          () => forkSessionCheckpoint(cp.checkpoint_id),
          branchCapabilityReason("fork"),
          "branch-fork:" + cp.checkpoint_id,
        ),
      );
      actions.appendChild(
        disabledWorkbenchButton(
          S._branchActionLoading === "preview:" + cp.checkpoint_id
            ? t("common.loading")
            : t("branch.preview"),
          !!(branchCapability("revert_preview") && !busy),
          () => previewSessionRevert(cp.checkpoint_id),
          branchCapabilityReason("revert_preview"),
          "branch-preview:" + cp.checkpoint_id,
        ),
      );
      cpRow.appendChild(actions);
      return cpRow;
    };
    allCheckpoints
      .filter((cp: any) => !cp.internal)
      .slice(0, 8)
      .forEach((cp: any) => cps.appendChild(checkpointRow(cp)));
    const internalCheckpoints = allCheckpoints.filter((cp: any) => cp.internal);
    if (internalCheckpoints.length) {
      const collapsed = el("details", "internal-checkpoints");
      collapsed.appendChild(
        el("summary", null, t("branch.internalCheckpoints", internalCheckpoints.length)),
      );
      const internalList = el("div", "checkpoint-list");
      internalCheckpoints
        .slice(0, 20)
        .forEach((cp: any) => internalList.appendChild(checkpointRow(cp)));
      collapsed.appendChild(internalList);
      detailsKey(collapsed, "branch-internal:" + branch.branch_id);
      cps.appendChild(collapsed);
    }
    row.appendChild(cps);
    panel.appendChild(row);
  });
  const preview = state.revert_preview;
  if (preview) {
    const box = el("div", "revert-preview");
    box.appendChild(
      el(
        "div",
        "revert-preview-title",
        t("branch.previewTitle") + " · " + shortRuntime(preview.target_checkpoint_id),
      ),
    );
    const arts = preview.artifacts || {},
      ws = preview.workspace || {};
    box.appendChild(
      el(
        "div",
        "revert-diff",
        t(
          "branch.diff",
          (preview.messages || {}).delta || 0,
          (preview.notebook || {}).delta || 0,
          ws.writes_count || 0,
          ws.deletes_count || 0,
          arts.added_count || 0,
          arts.removed_count || 0,
        ),
      ),
    );
    if (ws.conflicts_count) box.appendChild(el("div", "timeline-error", t("branch.conflict")));
    box.appendChild(
      disabledWorkbenchButton(
        S._branchActionLoading === "revert" ? t("common.loading") : t("branch.revert"),
        !!(preview.can_apply && branchCapability("revert") && !busy),
        () => {
          void applySessionRevert();
        },
        branchCapabilityReason("revert"),
        "branch-revert",
      ),
    );
    panel.appendChild(box);
  }
  return panel;
}

export function renderContextPanel(): HTMLElement {
  // Diagnostics, closed by default: the token layers ("Syst… 10592 tokens")
  // were on view next to the timeline as if a scientist needed them.
  const shell = el("section", "workbench-panel context-panel");
  const panel = el("details", "workbench-diagnostics");
  panel.appendChild(el("summary", "workbench-panel-title", workbenchT("wb.diagnostics")));
  panel.appendChild(el("div", "workbench-diagnostics-hint", workbenchT("wb.diagnosticsHint")));
  detailsKey(panel, "context-diagnostics");
  shell.appendChild(panel);
  const state = S.contextState;
  if (!state || !(state.layers || []).length) {
    panel.appendChild(el("div", "workbench-empty", t("timeline.noContext")));
    return shell;
  }
  const summary = el("div", "context-summary");
  if (state.token_count != null)
    summary.appendChild(
      el(
        "span",
        "timeline-pill",
        t("context.tokens", state.token_count) +
          (state.token_limit ? " / " + state.token_limit : ""),
      ),
    );
  if (state.output_reserve)
    summary.appendChild(
      el("span", "timeline-pill", t("context.outputReserve", state.output_reserve)),
    );
  if (state.message_count != null)
    summary.appendChild(el("span", "timeline-pill", t("context.messages", state.message_count)));
  if (state.compressed) summary.appendChild(el("span", "timeline-pill", t("context.compressed")));
  if (state.handoff) summary.appendChild(el("span", "timeline-pill", t("context.handoff")));
  panel.appendChild(summary);
  state.layers.forEach((layer: any) => {
    const row = el("div", "context-layer");
    const layerName = layer.kind ? workbenchWord("wb.layer.", String(layer.kind)) : "";
    row.appendChild(
      el("span", "context-layer-name", layerName && layerName !== layer.kind ? layerName : layer.name || layer.kind || "context"),
    );
    if (layer.token_count != null)
      row.appendChild(el("span", "context-layer-tokens", t("context.tokens", layer.token_count)));
    if (layer.status) row.appendChild(el("span", "timeline-pill", workbenchWord("wb.status.", String(layer.status))));
    panel.appendChild(row);
  });
  (state.omitted || []).forEach((item: any) => {
    const row = el("div", "context-layer context-omitted");
    row.appendChild(
      el("span", "context-layer-name", tOptional("context.omitted." + item.kind) || item.kind),
    );
    row.appendChild(el("span", "context-layer-tokens", t("context.omittedCount", item.count)));
    (item.reasons || []).forEach((r: any) =>
      row.appendChild(
        el(
          "span",
          "timeline-pill",
          (tOptional("context.reason." + r.reason) || r.reason) + " ×" + r.count,
        ),
      ),
    );
    panel.appendChild(row);
  });
  if ((state.compaction_history || []).length) {
    const history = el("details", "context-history");
    history.appendChild(
      el(
        "summary",
        null,
        t("context.history", state.compaction_count || state.compaction_history.length),
      ),
    );
    state.compaction_history.forEach((item: any) => {
      const row = el("div", "context-history-row");
      row.appendChild(
        el("span", "context-history-id", shortRuntime(item.archive_id) || t("context.compaction")),
      );
      row.appendChild(
        el(
          "span",
          "context-layer-tokens",
          t("context.savings", item.tokens_before, item.tokens_after),
        ),
      );
      if (item.message_count)
        row.appendChild(el("span", "timeline-pill", t("context.messages", item.message_count)));
      if (item.artifact_count)
        row.appendChild(el("span", "timeline-pill", t("context.artifacts", item.artifact_count)));
      history.appendChild(row);
    });
    detailsKey(history, "context-history");
    panel.appendChild(history);
  }
  return shell;
}

export function renderSecurityPanel(): HTMLElement {
  const panel = panelShell(workbenchT("wb.security.title"), "security-panel"),
    state = S.securityState;
  if (!state) {
    panel.appendChild(el("div", "workbench-empty", t("timeline.noSecurity")));
    return panel;
  }
  const sandbox = state.sandbox || {},
    permission = state.permission || {};
  const row = (label: string, values: unknown[], stateClass?: string) => {
    const line = el("div", "security-row " + (stateClass || ""));
    line.appendChild(el("span", "security-label", label));
    values
      .filter(Boolean)
      .forEach((value) => line.appendChild(el("span", "timeline-pill", String(value))));
    panel.appendChild(line);
  };
  // Plain status rows; the raw state, mode, backend and self-test detail
  // (which was a JSON dump) go under "Technical details".
  const notStarted = String(sandbox.state || "") === "not_started";
  row(
    workbenchT("wb.security.sandbox"),
    notStarted
      ? [workbenchT("wb.security.notStarted")]
      : sandbox.enforced
        ? [workbenchT("wb.security.on"), sandboxBackendName(sandbox.backend)]
        : [workbenchT("wb.security.off")],
    notStarted ? "" : sandbox.enforced ? "ok" : "warn",
  );
  if (!notStarted)
    row(
      workbenchT("wb.security.selfTest"),
      [sandbox.self_test_passed ? workbenchT("wb.security.passed") : workbenchT("wb.security.notPassed")],
      sandbox.self_test_passed ? "ok" : "warn",
    );
  row(workbenchT("wb.security.network"), [
    kernelNetworkText(sandbox.network_policy, notStarted, sandbox.egress_proxy),
  ]);
  (sandbox.runtimes || [])
    .filter((runtime: any) => runtime.generation_ended)
    .forEach((runtime: any) => {
      row(workbenchT("wb.security.kernel"), [
        workbenchT(
          "wb.security.kernelEnded",
          runtime.language === "r" ? "R" : "Python",
          runtime.generation_ended_reason || runtime.generation_state || "ended",
        ),
      ]);
    });
  row(workbenchT("wb.security.approvals"), [
    permission.pending_count
      ? workbenchT("wb.security.pending", permission.pending_count)
      : workbenchT("wb.security.none"),
  ]);
  const raw = [
    sandbox.mode ? "mode=" + sandbox.mode : "",
    sandbox.state ? "state=" + sandbox.state : "",
    sandbox.backend ? "backend=" + sandbox.backend : "",
    sandbox.network_policy ? "network_policy=" + sandbox.network_policy : "",
    sandbox.egress_proxy ? "egress_proxy=" + sandbox.egress_proxy : "",
    permission.mode ? "permission=" + permission.mode : "",
  ].filter(Boolean);
  if (sandbox.detail || raw.length) {
    const details = el("details", "security-raw");
    details.appendChild(el("summary", null, workbenchT("wb.details")));
    if (raw.length) details.appendChild(el("div", "security-detail", raw.join(" · ")));
    if (sandbox.detail) details.appendChild(el("div", "security-detail", sandbox.detail));
    detailsKey(details, "security-raw");
    panel.appendChild(details);
  }
  return panel;
}

/** The OS sandbox by the name people know it under; the raw value otherwise. */
function sandboxBackendName(backend: unknown): string {
  const value = String(backend || "");
  if (/seatbelt|sandbox-exec/i.test(value)) return "macOS sandbox-exec";
  if (/bwrap|bubblewrap/i.test(value)) return "Linux bubblewrap";
  return value;
}

/** What code in cells can do on the network, from the kernel's measured policy. */
function kernelNetworkText(policy: unknown, notStarted: boolean, egressProxy?: unknown): string {
  const value = String(policy || "");
  // G-76: raw network is still blocked; allowlisted HTTP(S) goes through the proxy.
  if (value === "blocked" && String(egressProxy || "") === "on") return workbenchT("wb.security.net.proxy");
  if (value === "blocked") return workbenchT("wb.security.net.blocked");
  if (value === "raw_allowed") return workbenchT("wb.security.net.allowed");
  if (notStarted) return workbenchT("wb.security.net.unknown");
  if (value === "unproven" || value === "not_enforced") return workbenchT("wb.security.net.unproven");
  return workbenchT("wb.security.net.unknown");
}

/** Put an answered job into the list on screen, on whichever page its row is. */
function applyComputeTask(task: ComputeTask, overlapped: boolean): void {
  noteComputeTaskEnds([task]);
  const view = computeTasksForCurrent();
  const held = view && heldComputeTasks(view.fid, view.state);
  if (!view || !held) return;
  const data = updateComputeTask(held.data, task, overlapped);
  if (data === held.data) return;
  computeTasksWrites += 1;
  S.computeTasks =
    view.status === "ok" ? { ...view, data } : { ...view, stale: { ...held, data } };
  scheduleComputeTasksRender();
}

/**
 * Whether every job that the service counts as in flight is listed and this one
 * is not, or `undefined` when the list on screen cannot tell. Even then the job
 * need not have ended: no list says whose jobs it has, and the branch may have
 * been changed in another window.
 */
function computeTaskUnlisted(jobId: string): boolean | undefined {
  const view = computeTasksForCurrent();
  if (view?.status !== "ok") return undefined;
  if (view.data.tasks.some((row) => row.job_id === jobId)) return false;
  const { has_more, live_count, total_live_count } = view.data;
  return view.state === "live" ? !has_more && live_count === total_live_count : undefined;
}

/** Whether the status line still says what this panel last put there; `hint` puts "Error" before a warning. */
function computeTaskWordStands(): boolean {
  const shown = document.getElementById("composer-hint")?.textContent || "";
  return !!computeTaskSaid && shown.endsWith(computeTaskSaid.text);
}

/**
 * A list was read: put right what was said about a job before it, such as a
 * warning that a job may still be running once the list shows how it ended.
 */
function reviseComputeTaskWord(): void {
  const now = computeTaskSaid?.again();
  if (!computeTaskSaid || !now?.text || now.text === computeTaskSaid.text) return;
  if (computeTaskWordStands()) hint(now.text, now.warning);
  Object.assign(computeTaskSaid, now);
}

/** Where a refresh or cancel is sent from, and what had been written and said by then. */
const computeTaskOrigin = (id: string) => ({
  id,
  scope: computeTasksScope,
  writes: computeTasksWrites,
  said: computeTaskSaid,
});

/**
 * Finish one refresh or cancel. The row takes the answer at once, on whichever
 * page it is, and then the list is read again for the session's total. The
 * action itself is never repeated.
 *
 * `task` is the job as answered, or `null` when the answer proves nothing
 * about it. `say` gets the end state that is known, or "", and returns what to
 * tell the user, or ""; `news` is false for an end that was known before and
 * that this answer does not name. What a list has shown about the job goes
 * before the answer. Once the user has left the list the request was sent
 * from, the answer changes no row and claims no result, but a request that was
 * refused, lost or not confirmed is reported all the same. So is one that leaves
 * a `looseEnd` behind although the job has ended.
 */
async function settleComputeTask(
  jobId: string,
  from: ReturnType<typeof computeTaskOrigin>,
  task: ComputeTask | null,
  error: unknown,
  say: (ended: string, news: boolean) => string,
  looseEnd = false,
): Promise<void> {
  const answered = task && computeTaskEnded(task) ? task.status : "";
  // A job that the service has no record of is on no list, whatever became of it.
  const recorded = !(error instanceof ApiError && error.status === 404);
  let unlisted = false;
  const word = (news: boolean): ComputeWord => {
    const here = from.id === S.currentId;
    const job = shortRuntime(jobId);
    const told = (text: string, warning: boolean): ComputeWord => ({
      text: here ? text : computeRecordsT("compute.otherSession", text),
      warning,
    });
    const ended = computeTasksEnds.get(jobId) || "";
    const text = say(ended || answered, news);
    if (!text) return { text, warning: false };
    if (looseEnd) return told(text, true);
    if (ended) return told(text, false);
    if (answered) return { text: computeRecordsT("compute.viewChanged", job), warning: false };
    if (here && recorded) unlisted = computeTaskUnlisted(jobId) ?? unlisted;
    return told(unlisted ? computeRecordsT("compute.unlisted", job) : text, true);
  };
  const here = from.id === S.currentId;
  const news = !!answered || !computeTasksEnds.has(jobId);
  if (task && here && from.scope && from.scope === computeTasksScope)
    applyComputeTask(task, from.writes !== computeTasksWrites);
  const now = word(news);
  if (now.text) {
    hint(now.text, now.warning);
    computeTaskSaid = here ? { ...now, jobId, again: () => word(true) } : null;
  } else if (computeTaskSaid?.warning && computeTaskSaid.jobId === jobId && computeTaskSaid === from.said) {
    // The row says it all: a "not confirmed" from before this request would
    // read as if this one had failed too. One said since is not its to take back.
    if (computeTaskWordStands()) hint("");
    computeTaskSaid = null;
  }
  // A session that was left is read when it is opened again. Without a usable
  // answer only the list is read, on its own: a workbench read of one part
  // would discard a full one that is still running.
  if (here) await (task ? loadWorkbenchState(from.id, true) : loadComputeTasks(from.id));
}

/** Why there is no usable answer; `unconfirmed` names the sentence for every other reason. */
function computeFailureText(error: unknown, jobId: string, unconfirmed: string): string {
  const job = shortRuntime(jobId);
  // Nothing came back at all: the browser's own words for that help nobody.
  if (!(error instanceof ApiError)) return computeRecordsT(unconfirmed, job);
  if (error.status === 404) return computeRecordsT("compute.noRecord", job);
  if (error.status === 503) return computeRecordsT("compute.notChecked", job);
  return computeRecordsT(unconfirmed, job) + " — " + publicText(apiErrorText(error), 240);
}

async function refreshComputeTask(jobId: string, button: HTMLButtonElement): Promise<void> {
  const id = S.currentId;
  if (!id || !jobId) return;
  const from = computeTaskOrigin(id);
  computeRefreshInFlight.add(jobId);
  button.disabled = true;
  scheduleComputeTasksRender();
  try {
    let task: ComputeTask | null = null;
    let error: unknown = null;
    // Without an answer from the job's host, the service sends the record as it was.
    let polled = true;
    try {
      const answer = (await api(`/frames/${id}/compute/tasks/${encodeURIComponent(jobId)}/refresh`, {
        method: "POST",
        body: "{}",
      })) as { polled?: unknown } | null;
      task = computeTaskAnswer(answer, jobId);
      polled = answer?.polled !== false;
    } catch (caught) {
      error = caught;
    }
    await settleComputeTask(jobId, from, task, error, (ended, news) => {
      if (!ended && !task) return computeFailureText(error, jobId, "compute.refreshUnconfirmed");
      if (!ended) return polled ? "" : computeRecordsT("compute.notAsked", shortRuntime(jobId));
      // Under "In flight" the row goes, so say why.
      return news ? computeRecordsT("compute.ended", shortRuntime(jobId), computeStatusText(ended)) : "";
    });
  } finally {
    computeRefreshInFlight.delete(jobId);
    button.disabled = false;
    scheduleComputeTasksRender();
  }
}

type ComputeCancelAnswer = { outcome?: unknown; reason?: unknown; hint?: unknown; task?: unknown };

async function cancelComputeTask(asked: ComputeTask, button: HTMLButtonElement): Promise<void> {
  const id = S.currentId;
  const jobId = asked.job_id;
  if (!id || !jobId) return;
  // An open question counts too: a double click would ask twice, and each
  // "yes" would send a cancel of its own.
  if (computeCancelInFlight.has(jobId) || computeCancelAsking.has(jobId)) return;
  computeCancelAsking.add(jobId);
  let confirmed = false;
  try {
    confirmed = await askConfirm(computeCancelQuestion(asked.provider, asked.reason), { danger: true });
  } finally {
    computeCancelAsking.delete(jobId);
  }
  if (!confirmed) return;
  const from = computeTaskOrigin(id);
  computeCancelInFlight.add(jobId);
  button.disabled = true;
  scheduleComputeTasksRender();
  try {
    let answer: ComputeCancelAnswer | null = null;
    let error: unknown = null;
    try {
      answer = (await api(`/frames/${id}/compute/tasks/${encodeURIComponent(jobId)}/cancel`, {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      })) as ComputeCancelAnswer | null;
    } catch (caught) {
      // "Already ended" is a 409, which `api()` throws with the job in its body.
      const body = caught instanceof ApiError ? (caught.body as ComputeCancelAnswer | null) : null;
      if (body && body.outcome === "already_terminal") answer = body;
      else error = caught;
    }
    const { outcome, reason, hint, task } = answer || {};
    const told = computeTaskAnswer(task, jobId);
    await settleComputeTask(
      jobId,
      from,
      told,
      error,
      (ended) =>
        error && !ended
          ? computeFailureText(error, jobId, "compute.cancelUnconfirmed")
          : computeCancelText(shortRuntime(jobId), ended, outcome, reason, told?.reason, hint),
      sandboxMayBill(outcome, reason),
    );
  } finally {
    computeCancelInFlight.delete(jobId);
    button.disabled = false;
    scheduleComputeTasksRender();
  }
}

function computeTaskRow(task: ComputeTask): HTMLElement {
  const row = el("div", "compute-task status-" + String(task.status).toLowerCase());
  const head = el("div", "compute-task-head");
  head.appendChild(el("span", "compute-task-id", shortRuntime(task.job_id) || task.job_id));
  head.appendChild(
    el(
      "span",
      "timeline-status " + String(task.status).toLowerCase(),
      computeStatusText(task.status),
    ),
  );
  if (task.provider) head.appendChild(el("span", "timeline-pill", task.provider));
  row.appendChild(head);
  // The record's own update time, relative to now; never "just checked".
  if (task.updated_at) {
    row.appendChild(
      el(
        "div",
        "compute-task-updated",
        computeRecordsT("compute.recordsUpdated", ago(new Date(task.updated_at).toISOString())),
      ),
    );
  }
  if (task.outputs.file_count)
    row.appendChild(
      el(
        "div",
        "compute-task-outputs",
        t("compute.outputs", task.outputs.file_count, bytes(task.outputs.total_bytes)),
      ),
    );
  // A remote that could not be reached does not mean that the job stopped.
  if (computeMayStillRun(task.status, task.reason))
    row.appendChild(el("div", "compute-task-message", computeRecordsT("compute.mayStillBill")));
  if (task.reason)
    row.appendChild(el("div", "compute-task-message", computeReasonText(task.reason)));
  if (task.live) {
    const refresh = focusKey(
      ghostIconBtn("refresh", t("compute.refresh")),
      "compute-refresh:" + task.job_id,
    );
    refresh.disabled = computeRefreshInFlight.has(task.job_id);
    refresh.onclick = () => refreshComputeTask(task.job_id, refresh);
    row.appendChild(refresh);
    const cancel = focusKey(
      ghostIconBtn("stop", computeRecordsT("compute.cancel")),
      "compute-cancel:" + task.job_id,
    );
    cancel.className += " compute-task-cancel";
    cancel.disabled = computeCancelInFlight.has(task.job_id);
    cancel.onclick = () => cancelComputeTask(task, cancel);
    row.appendChild(cancel);
  }
  return row;
}

/**
 * Render one successful page (or the stale snapshot of a failed reread):
 * summary counts, rows, and "load more" while the server says there is a next
 * page. `allowMore` is false for a stale snapshot: appending onto a failed
 * view would replace it with the second page.
 */
function appendComputeTaskPage(
  panel: HTMLElement,
  data: ComputeTasks,
  state: ComputeTaskFilter,
  allowMore: boolean,
): void {
  const legacyPage = data.total_live_count === undefined;
  // "In flight" leaves out what has ended. A job that ended after its page was
  // read stays in `data`, so that a slower answer cannot bring it back; and an
  // old service ignores `state=live` and sends ended rows. Counts stay
  // explicitly page-scoped below.
  const visible =
    state === "live" ? data.tasks.filter((task) => !computeTaskEnded(task)) : data.tasks;
  const summary = el("div", "compute-summary");
  summary.appendChild(
    el(
      "span",
      "timeline-pill",
      legacyPage
        ? computeRecordsT("compute.recordsPageLive", data.live_count)
        : computeRecordsT("compute.recordsTotalLive", data.total_live_count),
    ),
  );
  panel.appendChild(summary);
  if (!visible.length && !data.total_live_count && !(data.has_more && data.next_cursor)) {
    // Only a successful read may claim there is no remote task, never beside
    // a total that says otherwise, and under "In flight" the session may well
    // have some that ended.
    panel.appendChild(
      el(
        "div",
        "workbench-empty",
        computeRecordsT(state === "live" ? "compute.recordsNoneLive" : "compute.recordsNone"),
      ),
    );
  }
  visible.forEach((task) => panel.appendChild(computeTaskRow(task)));
  if (allowMore && data.has_more && data.next_cursor) {
    if (computeTasksMoreError) {
      // The button below is the retry: the shown rows stay a successful read.
      const failed = el(
        "div",
        "compute-task-message",
        computeRecordsT("compute.recordsLoadMoreFailed") + ": " + computeTasksMoreError,
      );
      failed.title = computeTasksMoreError;
      panel.appendChild(failed);
    }
    const more = el(
      "button",
      "outline-btn small",
      computeTasksLoadingMore
        ? computeRecordsT("compute.recordsLoadingMore")
        : computeRecordsT("compute.recordsLoadMore"),
    ) as HTMLButtonElement;
    more.type = "button";
    more.disabled = computeTasksLoadingMore;
    more.dataset.action = "compute-load-more";
    focusKey(more, "compute-load-more");
    more.onclick = () => {
      const id = S.currentId;
      if (id) void readComputeTasks(id, state, data.next_cursor);
    };
    panel.appendChild(more);
  }
}

export function renderComputeTasksPanel(): HTMLElement {
  const panel = panelShell(t("timeline.panel.compute"), "compute-panel");
  const view = computeTasksForCurrent();
  const filter = computeTasksFilterFor(S.currentId);

  // The filter is always offered: after a failed read the user still needs it,
  // and it is also how they learn which view they are looking at.
  const controls = el("div", "workbench-controls compute-records-controls");
  const filterButton = (value: ComputeTaskFilter, label: string): HTMLButtonElement => {
    const button = el("button", "outline-btn small", label) as HTMLButtonElement;
    button.type = "button";
    button.dataset.action = "compute-filter-" + value;
    button.setAttribute("aria-pressed", filter === value ? "true" : "false");
    if (filter === value) button.classList.add("active");
    focusKey(button, "compute-filter:" + value);
    button.onclick = () => {
      const id = S.currentId;
      if (!id || filter === value) return;
      // Switching the filter starts from unknown and reads the first page.
      S.computeTasks = null;
      void readComputeTasks(id, value);
    };
    return button;
  };
  controls.appendChild(filterButton("all", computeRecordsT("compute.recordsFilterAll")));
  controls.appendChild(filterButton("live", computeRecordsT("compute.recordsFilterLive")));
  panel.appendChild(controls);

  const errorDetail = (message: string): HTMLElement => {
    const node = el("div", "compute-task-message", message);
    node.title = message;
    return node;
  };
  const retryButton = (state: ComputeTaskFilter): HTMLButtonElement => {
    const button = el(
      "button",
      "outline-btn small",
      computeRecordsT("compute.recordsRetry"),
    ) as HTMLButtonElement;
    button.type = "button";
    button.dataset.action = "compute-retry";
    focusKey(button, "compute-retry");
    button.onclick = () => {
      const id = S.currentId;
      if (id) void readComputeTasks(id, state);
    };
    return button;
  };

  if (!view) {
    // Loading (a first-page read is in flight for this session) vs unknown
    // (nothing was read yet / the session changed and has no answer).
    panel.appendChild(
      el(
        "div",
        "workbench-empty",
        computeTasksLoading && S.currentId
          ? computeRecordsT("compute.recordsLoading")
          : computeRecordsT("compute.recordsUnknown"),
      ),
    );
    return panel;
  }
  if (view.status === "error") {
    panel.appendChild(
      el("div", "timeline-error", computeRecordsT("compute.recordsUnavailable")),
    );
    if (view.error) panel.appendChild(errorDetail(view.error));
    panel.appendChild(retryButton(view.state));
    if (view.stale) {
      panel.appendChild(
        el(
          "div",
          "compute-task-message",
          computeRecordsT("compute.recordsStale", localDateTime(view.stale.at) || "—"),
        ),
      );
      appendComputeTaskPage(panel, view.stale.data, view.state, false);
    }
    return panel;
  }
  appendComputeTaskPage(panel, view.data, view.state, true);
  return panel;
}

async function stopDelegationChild(childId: string, button: HTMLButtonElement): Promise<void> {
  const id = S.currentId;
  if (!id || !childId) return;
  button.disabled = true;
  try {
    await api(`/frames/${id}/delegations/${encodeURIComponent(childId)}/stop`, {
      method: "POST",
      body: "{}",
    });
    await loadWorkbenchState(id, true);
  } catch (e) {
    hint(t("delegation.stopFailed") + " — " + apiErrorText(e), true);
    await loadWorkbenchState(id, true);
  } finally {
    button.disabled = false;
  }
}

export async function steerDelegationChild(
  childId: string,
  button: HTMLButtonElement,
): Promise<void> {
  const id = S.currentId;
  if (!id || !childId) return;
  const message = await askText(t("delegation.steerPrompt"));
  if (!message || !message.trim()) return;
  button.disabled = true;
  try {
    await api(`/frames/${id}/delegations/${encodeURIComponent(childId)}/steer`, {
      method: "POST",
      body: JSON.stringify({ message }),
    });
    hint(t("delegation.steerQueued"));
    await loadWorkbenchState(id, true);
  } catch (e) {
    hint(t("delegation.steerFailed") + " — " + apiErrorText(e), true);
    await loadWorkbenchState(id, true);
  } finally {
    button.disabled = false;
  }
}

function evidenceReason(code: string): string | null {
  switch (code) {
    case "other_frame":
      return provenanceT("evidenceReasonOtherFrame");
    case "no_checksum":
      return provenanceT("evidenceReasonNoChecksum");
    case "no_snapshot":
      return provenanceT("evidenceReasonNoSnapshot");
    case "snapshot_missing":
      return provenanceT("evidenceReasonSnapshotMissing");
    case "size_mismatch":
      return provenanceT("evidenceReasonSizeMismatch");
    case "cell_not_recorded":
      return provenanceT("evidenceReasonCellNotRecorded");
    case "cell_failed":
      return provenanceT("evidenceReasonCellFailed");
    case "cell_other_frame":
      return provenanceT("evidenceReasonCellOtherFrame");
    case "no_cell_receipt":
      return provenanceT("evidenceReasonNoCellReceipt");
    default:
      return null;
  }
}

function evidenceCellLabel(status: string): string {
  if (status === "ok") return provenanceT("evidenceCellOk");
  if (status === "error") return provenanceT("evidenceCellError");
  if (status === "interrupted") return provenanceT("evidenceCellInterrupted");
  return provenanceT("evidenceCell", status);
}

function evidenceCaptureLabel(kind: string): string | null {
  if (kind === "version_created") return provenanceT("evidenceCaptureVersionCreated");
  if (kind === "same_cell_merge") return provenanceT("evidenceCaptureSameCell");
  if (kind === "head_checksum_reused") return provenanceT("evidenceCaptureReused");
  return null;
}

function evidenceRow(item: any): HTMLElement {
  const row = el("div", "delegation-evidence-row");
  const verified = item && item.verdict === "verified_version_and_producer";
  const checksum = item && typeof item.checksum === "string" ? item.checksum.slice(0, 12) : "";
  row.appendChild(el("span", "delegation-evidence-name", (item && item.filename) || ""));
  row.appendChild(el("span", "timeline-pill", (item && item.version_id) || ""));
  row.appendChild(
    el("span", "timeline-pill", checksum ? "sha256 " + checksum : provenanceT("evidenceNoChecksum")),
  );
  row.appendChild(
    el(
      "span",
      "timeline-pill",
      item && item.cell_status
        ? evidenceCellLabel(String(item.cell_status))
        : provenanceT("evidenceNoCell"),
    ),
  );
  if (item && item.capture_kind) {
    const capture = evidenceCaptureLabel(String(item.capture_kind));
    if (capture) row.appendChild(el("span", "timeline-pill", capture));
  }
  row.appendChild(
    el(
      "span",
      "dlg-chip " + (verified ? "completed" : "warning"),
      verified ? provenanceT("evidenceVerified") : provenanceT("evidenceInsufficient"),
    ),
  );
  const reasons = item && Array.isArray(item.reasons) ? item.reasons : [];
  reasons.forEach((code: string) => {
    const text = evidenceReason(String(code));
    if (text) row.appendChild(el("span", "delegation-evidence-reasons", text));
  });
  return row;
}

function appendChildEvidence(row: HTMLElement, child: any): void {
  const evidence = child && child.artifact_evidence;
  if (!evidence || evidence.scope !== "version_and_producer") return;
  const block = el("div", "delegation-evidence");
  const summary = el("div", "delegation-evidence-summary");
  if (evidence.unavailable === true) {
    summary.appendChild(el("span", "timeline-pill", provenanceT("evidenceUnavailable")));
    block.appendChild(summary);
    row.appendChild(block);
    return;
  }
  const items = Array.isArray(evidence.items) ? evidence.items : [];
  const verified = items.filter(
    (item: any) => item && item.verdict === "verified_version_and_producer",
  ).length;
  const insufficient = items.filter(
    (item: any) => item && item.verdict === "insufficient_evidence",
  ).length;
  summary.appendChild(
    el("span", "timeline-pill", provenanceT("evidenceSummary", verified, insufficient)),
  );
  if (evidence.truncated === true) {
    summary.appendChild(
      el(
        "span",
        "timeline-pill",
        provenanceT(
          "evidenceTruncated",
          items.length,
          evidence.total == null ? items.length : evidence.total,
        ),
      ),
    );
  }
  block.appendChild(summary);
  if (items.length) {
    const details = el("details", "delegation-evidence-list");
    details.appendChild(el("summary", "", provenanceT("evidenceDetails")));
    // After the summary exists, so it gets a focus key and a rebuilt panel
    // can give keyboard focus back to it.
    detailsKey(details, "delegation-evidence:" + String((child && child.child_id) || ""));
    items.forEach((item: any) => details.appendChild(evidenceRow(item)));
    block.appendChild(details);
  }
  row.appendChild(block);
}

function delegateTaskChip(view: any): HTMLElement {
  const ts = view && view.task_status;
  let cls = "neutral",
    key: string | null = null;
  if (ts === "completed") {
    cls = "completed";
    key = "step.delegate.status.completed";
  } else if (ts === "partial") {
    cls = "warning";
    key = "step.delegate.status.partial";
  } else if (ts === "blocked") {
    cls = "warning";
    key = "step.delegate.status.blocked";
  } else if (ts === "failed") {
    cls = "failed";
    key = "step.delegate.status.failed";
  } else if (view && ["stopped", "cancelled"].includes(view.stop_reason)) {
    cls = "warning";
    key = "step.delegate.status.stopped";
  } else if (view && ["pending", "running"].includes(view.status)) {
    key = "step.delegate.status.pending";
  }
  return el(
    "span",
    "dlg-chip " + cls,
    key ? t(key) : publicText(ts || (view && view.status) || "?", 32),
  );
}

export function renderDelegationPanel(): HTMLElement {
  const panel = panelShell(t("timeline.panel.delegation"), "delegation-panel"),
    state = S.delegationState;
  if (!state || !(state.children || []).length) {
    panel.appendChild(el("div", "workbench-empty", t("timeline.noDelegation")));
    return panel;
  }
  const summary = el("div", "delegation-summary"),
    budget = state.budget || {};
  if (state.budget)
    summary.appendChild(
      el("span", "timeline-pill", t("delegation.budget", budget.spawned || 0, budget.limit || 0)),
    );
  summary.appendChild(
    el(
      "span",
      "timeline-pill",
      t("delegation.active", budget.active || (state.stats || {}).running || 0),
    ),
  );
  panel.appendChild(summary);
  if ((state.children || []).some((child: any) => child && child.artifact_evidence)) {
    panel.appendChild(el("p", "delegation-evidence-scope", provenanceT("evidenceScope")));
  }
  (state.children || []).forEach((child: any) => {
    const row = el("div", "delegation-child status-" + String(child.status || "unknown").toLowerCase());
    row.style.setProperty("--delegation-indent", Math.min(child.depth || 0, 4) * 10 + "px");
    const head = el("div", "delegation-child-head");
    head.appendChild(
      // G-68: a live child event carries its title; the role is not a name.
      el("span", "delegation-child-name", child.title || child.name || shortRuntime(child.child_id)),
    );
    if (child.task_status) head.appendChild(delegateTaskChip(child));
    head.appendChild(
      el(
        "span",
        "timeline-status " + String(child.status || "unknown").toLowerCase(),
        child.status || "unknown",
      ),
    );
    row.appendChild(head);
    const details = el("div", "delegation-child-details");
    if (child.progress && child.progress.max_turns)
      details.appendChild(
        el(
          "span",
          "timeline-pill",
          t("delegation.turns", child.progress.turn_boundary || 0, child.progress.max_turns),
        ),
      );
    if (child.overrides && child.overrides.model)
      details.appendChild(el("span", "timeline-pill", child.overrides.model));
    if (child.overrides && child.overrides.steps)
      details.appendChild(el("span", "timeline-pill", "steps " + child.overrides.steps));
    if (child.steering && (child.steering.queued || child.steering.delivered))
      details.appendChild(
        el(
          "span",
          "timeline-pill",
          t("delegation.steering", child.steering.queued || 0, child.steering.delivered || 0),
        ),
      );
    if (child.frame_id) {
      const ref = el(
        "span",
        "timeline-pill dlg-frame-ref",
        t("delegation.childFrame", shortRuntime(child.frame_id)),
      );
      ref.title = child.frame_id;
      details.appendChild(ref);
    }
    row.appendChild(details);
    appendChildEvidence(row, child);
    if (child.error || child.stop_reason)
      row.appendChild(el("div", "delegation-child-message", child.error || child.stop_reason));
    if (["running", "pending"].includes(String(child.status || "").toLowerCase())) {
      const controls = el("div", "delegation-child-controls");
      const stop = focusKey(
        ghostIconBtn("stop", t("delegation.stop")),
        "delegation-stop:" + child.child_id,
      );
      stop.onclick = () => stopDelegationChild(child.child_id, stop);
      controls.appendChild(stop);
      const steer = focusKey(
        ghostIconBtn("message-square", t("delegation.steer")),
        "delegation-steer:" + child.child_id,
      );
      steer.onclick = () => steerDelegationChild(child.child_id, steer);
      controls.appendChild(steer);
      row.appendChild(controls);
    }
    panel.appendChild(row);
  });
  return panel;
}

/**
 * Language hook epoch: the dictionaries landing after first paint, or a
 * language switch. Section keys carry it, so cached panels repaint in the
 * new words; the ledger re-translates on its own language check.
 */
let timelineI18nEpoch = 0;

export function relabelActionTimeline(): void {
  timelineI18nEpoch += 1;
  const view = S._timelineView;
  if (view) view.language = "";
  if (S.activeTab === "timeline") scheduleActionTimelineRender();
}

/** A stable per-object id, so a section key can say "the same state object". */
const timelineObjectIds = new WeakMap<object, number>();
let nextTimelineObjectId = 1;
function identityKey(value: unknown): string {
  if (!value || typeof value !== "object") return String(value);
  let id = timelineObjectIds.get(value as object);
  if (!id) {
    id = nextTimelineObjectId++;
    timelineObjectIds.set(value as object, id);
  }
  return "#" + id;
}

type TimelineSection = { key: string; node: HTMLElement };

/**
 * The Timeline's persistent frame inside #dock-timeline. A repaint used to
 * replaceChildren() the whole root on every relevant socket event, so a click
 * landed on a button that had just been detached, open <details> collapsed,
 * the search box lost focus (and any IME composition) and the dock scrolled
 * back up. Now a section is rebuilt only when what it shows changed, the
 * ledger region stays attached while its view lives, and a rebuilt section
 * inherits the open <details> and focused control of the one it replaces.
 */
type TimelineShell = {
  root: HTMLElement;
  /** The action ledger: first in the panel, and all a viewer sees by default. */
  actions: HTMLElement;
  /** One disclosure for the runtime, recovery, branch, sub-agent, remote
   *  compute, diagnostics and sandbox panels. */
  technical: HTMLDetailsElement;
  technicalLabel: HTMLElement;
  technicalHint: HTMLElement;
  technicalBody: HTMLElement;
  side: HTMLElement;
  historyState: HTMLElement;
  sections: Map<string, TimelineSection>;
};

let timelineShell: TimelineShell | null = null;

const TECHNICAL_PANELS_KEY = "os-timeline-technical";

/** Whether this viewer left the technical panels open. Closed until they say otherwise. */
function technicalPanelsOpen(): boolean {
  try {
    return localStorage.getItem(TECHNICAL_PANELS_KEY) === "open";
  } catch {
    return false;
  }
}

function rememberTechnicalPanels(open: boolean): void {
  try {
    localStorage.setItem(TECHNICAL_PANELS_KEY, open ? "open" : "closed");
  } catch {
    /* storage unavailable (private window): the choice lasts for this page */
  }
}

function ensureTimelineShell(root: HTMLElement): TimelineShell {
  const current = timelineShell;
  if (current && current.root === root && current.actions.parentNode === root) return current;
  const side = el("div", "workbench-side"),
    actions = el("section", "timeline-actions"),
    historyState = el("div", "timeline-history-state hidden"),
    technical = el("details", "timeline-technical") as HTMLDetailsElement,
    summary = el("summary", "timeline-technical-summary"),
    technicalLabel = el("span", "timeline-technical-label"),
    technicalHint = el("span", "timeline-technical-hint"),
    technicalBody = el("div", "timeline-technical-body");
  actions.appendChild(historyState);
  summary.appendChild(technicalLabel);
  summary.appendChild(technicalHint);
  technical.appendChild(summary);
  technical.appendChild(technicalBody);
  technical.open = technicalPanelsOpen();
  // Remember only what the viewer did: a recovery that needs attention opens
  // the disclosure for that render without changing the stored choice.
  let byViewer = false;
  summary.addEventListener("click", () => {
    byViewer = true;
  });
  technical.addEventListener("toggle", () => {
    if (byViewer) rememberTechnicalPanels(technical.open);
    byViewer = false;
  });
  root.replaceChildren();
  timelineShell = {
    root,
    actions,
    technical,
    technicalLabel,
    technicalHint,
    technicalBody,
    side,
    historyState,
    sections: new Map(),
  };
  return timelineShell;
}

function carryOpenDetails(from: HTMLElement, to: HTMLElement): void {
  const open = new Set<string>();
  from.querySelectorAll("details[data-details-key]").forEach((node) => {
    const details = node as HTMLDetailsElement;
    if (details.open) open.add(details.dataset.detailsKey || "");
  });
  if (!open.size) return;
  to.querySelectorAll("details[data-details-key]").forEach((node) => {
    const details = node as HTMLDetailsElement;
    if (open.has(details.dataset.detailsKey || "")) details.open = true;
  });
}

function timelineSection(
  shell: TimelineShell,
  name: string,
  key: string,
  build: () => HTMLElement,
): HTMLElement {
  const current = shell.sections.get(name);
  if (current && current.key === key) return current.node;
  const node = build();
  if (current) carryOpenDetails(current.node, node);
  shell.sections.set(name, { key, node });
  return node;
}

/** Make `parent`'s children exactly `desired`, moving nothing that is already in place. */
function syncTimelineChildren(parent: HTMLElement, desired: HTMLElement[]): void {
  Array.from(parent.children).forEach((child) => {
    if (!desired.includes(child as HTMLElement)) child.remove();
  });
  desired.forEach((node, index) => {
    const at = parent.children[index] || null;
    if (at !== node) parent.insertBefore(node, at);
  });
}

function timelineFocusKey(root: HTMLElement): string | null {
  const active = document.activeElement as HTMLElement | null;
  if (!active || !root.contains(active) || !active.closest) return null;
  const keyed = active.closest("[data-focus-key]") as HTMLElement | null;
  return keyed && root.contains(keyed) ? keyed.dataset.focusKey || null : null;
}

function restoreTimelineFocus(root: HTMLElement, key: string | null): void {
  if (!key || root.contains(document.activeElement)) return;
  const target = (Array.from(root.querySelectorAll("[data-focus-key]")) as HTMLElement[]).find(
    (node) => node.dataset.focusKey === key,
  );
  if (!target) return;
  try {
    target.focus({ preventScroll: true });
  } catch {
    target.focus();
  }
}

function timelineTop(): HTMLElement {
  const top = el("div", "timeline-top");
  const heading = el("div");
  heading.appendChild(el("div", "timeline-title", t("timeline.title")));
  heading.appendChild(el("div", "timeline-subtitle", t("timeline.subtitle")));
  top.appendChild(heading);
  const refresh = focusKey(ghostIconBtn("refresh", t("timeline.refresh")), "timeline-refresh");
  refresh.onclick = () => {
    void loadWorkbenchState(S.currentId, true);
  };
  top.appendChild(refresh);
  return top;
}

/**
 * Socket-driven repaints wait for the pointer and for IME composition: a
 * press is a mousedown/mouseup pair that must land on the same button, and a
 * composition is interrupted by any change to the field. A hold that never
 * ends (a lost pointerup) stops counting after this long.
 */
const TIMELINE_INTERACTION_HOLD_MS = 4000;
let timelinePressAt = 0;
let timelineComposeAt = 0;
let timelineRenderQueued = false;
let timelineRenderDeferred = false;
let timelineInteractionDoc: Document | null = null;

function timelineInteracting(): boolean {
  const now = Date.now();
  return (
    (!!timelinePressAt && now - timelinePressAt < TIMELINE_INTERACTION_HOLD_MS) ||
    (!!timelineComposeAt && now - timelineComposeAt < TIMELINE_INTERACTION_HOLD_MS)
  );
}

function nextTimelineFrame(callback: () => void): void {
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(callback);
  else setTimeout(callback, 16);
}

function resumeDeferredTimelineRender(): void {
  if (!timelineRenderDeferred || timelineInteracting()) return;
  timelineRenderDeferred = false;
  // Next frame, not now: the click that ends this press is dispatched first.
  scheduleActionTimelineRender();
}

function bindTimelineInteraction(): void {
  if (typeof document === "undefined" || typeof document.addEventListener !== "function") return;
  if (timelineInteractionDoc === document) return;
  timelineInteractionDoc = document;
  const inTimeline = (event: Event) => {
    const root = $("#dock-timeline");
    return !!root && root.contains(event.target as Node);
  };
  const released = () => {
    if (!timelinePressAt) return;
    timelinePressAt = 0;
    resumeDeferredTimelineRender();
  };
  document.addEventListener(
    "pointerdown",
    (event) => {
      if (inTimeline(event)) timelinePressAt = Date.now();
    },
    true,
  );
  document.addEventListener("pointerup", released, true);
  document.addEventListener("pointercancel", released, true);
  document.addEventListener(
    "compositionstart",
    (event) => {
      if (inTimeline(event)) timelineComposeAt = Date.now();
    },
    true,
  );
  document.addEventListener(
    "compositionend",
    () => {
      if (!timelineComposeAt) return;
      timelineComposeAt = 0;
      resumeDeferredTimelineRender();
    },
    true,
  );
}

/**
 * Coalesce socket-driven repaints into one per frame, held while the user is
 * pressing or composing inside the Timeline. Direct calls to
 * renderActionTimeline() (a user's own action) still paint at once.
 */
export function scheduleActionTimelineRender(): void {
  bindTimelineInteraction();
  if (timelineRenderQueued) return;
  timelineRenderQueued = true;
  nextTimelineFrame(() => {
    timelineRenderQueued = false;
    if (S.activeTab !== "timeline") return;
    if (timelineInteracting()) {
      timelineRenderDeferred = true;
      setTimeout(resumeDeferredTimelineRender, TIMELINE_INTERACTION_HOLD_MS);
      return;
    }
    renderActionTimeline();
  });
}

export function syncActionTimelineHistoryState(host: HTMLElement | null = null): void {
  if (S._timelineView) syncActionTimelineOverviewControls(S._timelineView);
  const root = $("#dock-timeline");
  const target = host || (root && root.querySelector(".timeline-history-state"));
  if (!target) return;
  const timeline = S.actionTimeline || {};
  // Rebuild only when what it says changed: its button is pressed while the
  // ledger keeps updating, and a replaced button swallows that click.
  const key = [
    timeline.has_more_before ? 1 : 0,
    actionTimelineHistoryIsLoading(timeline) ? 1 : 0,
    S.workbenchErrors.timelineHistory || "",
    S._timelineView ? 1 : 0,
    LANG + ":" + timelineI18nEpoch,
  ].join("|");
  if ((target as any)._timelineHistoryKey === key) return;
  (target as any)._timelineHistoryKey = key;
  const previousHeight = (target as HTMLElement).getBoundingClientRect().height;
  (target as HTMLElement).replaceChildren();
  (target as HTMLElement).style.minHeight = "";
  if (timeline.has_more_before) {
    const controls = el("div", "workbench-controls timeline-history-controls");
    const loading = actionTimelineHistoryIsLoading(timeline);
    const earlier = el(
      "button",
      "outline-btn small",
      t(loading ? "timeline.loadingEarlier" : "timeline.loadEarlier"),
    ) as HTMLButtonElement;
    earlier.disabled = loading;
    earlier.setAttribute("data-action", "load-earlier-timeline");
    earlier.setAttribute("aria-busy", loading ? "true" : "false");
    earlier.onclick = () => {
      void loadEarlierActionTimeline();
    };
    controls.appendChild(earlier);
    target.appendChild(controls);
  }
  if (S.workbenchErrors.timelineHistory)
    target.appendChild(
      el(
        "div",
        "timeline-error",
        t("timeline.loadEarlierFailed", S.workbenchErrors.timelineHistory),
      ),
    );
  const preserveEmptyHeight = !target.children.length && previousHeight > 0 && !!S._timelineView;
  if (preserveEmptyHeight) (target as HTMLElement).style.minHeight = previousHeight + "px";
  target.classList.toggle("hidden", !target.children.length && !preserveEmptyHeight);
}

export function renderActionTimeline(): void {
  const root = $("#dock-timeline");
  if (!root) return;
  bindTimelineInteraction();
  const timeline = S.actionTimeline || {};
  const groups = sortedActionTimelineGroups(timeline);
  const rootFrameScope = actionTimelineRootScope(timeline),
    branchScope = actionTimelineBranchScope(timeline, groups);
  const previousView = S._timelineView;
  const activeEl = document.activeElement as HTMLElement | null;
  const activeRow =
    activeEl && activeEl.closest ? activeEl.closest(".timeline-ledger-row") : null;
  const restoreInspectorFocus = !!(
    previousView && previousView.inspectorHost.contains(document.activeElement)
  );
  const restoreSearchFocus = !!(
    previousView &&
    previousView.search &&
    previousView.search.shell.contains(document.activeElement)
  );
  const searchSelection = restoreSearchFocus
    ? [previousView.search.input.selectionStart, previousView.search.input.selectionEnd]
    : null;
  const focusedControl = timelineFocusKey(root);
  if (activeRow && actionTimelineViewMatches(previousView, rootFrameScope, branchScope)) {
    if ((activeRow as HTMLElement).dataset.groupId)
      S._timelineRestoreFocusGroupId = (activeRow as HTMLElement).dataset.groupId;
    else previousView.restoreFocusTurnId = (activeRow as HTMLElement).dataset.turnId || null;
  }
  if (actionTimelineViewMatches(previousView, rootFrameScope, branchScope)) {
    if (previousView.scroll.clientHeight > 0) {
      previousView.scrollTop = previousView.scroll.scrollTop;
      previousView.scrollLeft = previousView.scroll.scrollLeft;
    }
  } else {
    destroyActionTimelineView(previousView);
    S._timelineRestoreFocusGroupId = null;
  }
  if (
    S.actionTimelineSelectedBranchId !== branchScope ||
    !groups.some((group) => group.group_id === S.actionTimelineSelectedGroupId)
  ) {
    S.actionTimelineSelectedGroupId = null;
    S.actionTimelineSelectedBranchId = null;
  }
  const shell = ensureTimelineShell(root);
  root.dataset.timelineBranch = branchScope;
  const lang = LANG + ":" + timelineI18nEpoch;
  const runtime = runtimeSummary();
  // The timeline first; everything else under one "Technical details"
  // disclosure. Six panels of runtime, recovery, branch, sub-agent, remote
  // compute, diagnostics and sandbox state used to sit above the ledger.
  syncTimelineChildren(root, [
    timelineSection(shell, "top", lang, timelineTop),
    shell.actions,
    shell.technical,
  ]);
  shell.technicalLabel.textContent = workbenchT("wb.details");
  shell.technicalHint.textContent = workbenchT("wb.technical.hint");
  const undo = S.branchUndo;
  syncTimelineChildren(shell.side, [
    timelineSection(
      shell,
      "branch",
      [
        lang,
        identityKey(S.branchState),
        undo ? undo.branch_id + "/" + undo.revert_checkpoint_id : "",
        S._branchActionLoading || "",
        S._recoveryActionLoading || "",
        errorWords("branchAction"),
        branchStateText(),
        branchDeletedText(PANEL_DELETED_FILES),
        branchKernel ? identityKey(branchKernel.outcome) + branchKernel.restoring : "",
        onChildFrame() ? "child" : "",
      ].join("|"),
      renderBranchPanel,
    ),
    timelineSection(
      shell,
      "delegation",
      lang + "|" + identityKey(S.delegationState),
      renderDelegationPanel,
    ),
    timelineSection(shell, "compute", lang + "|" + computeTasksSectionKey(), renderComputeTasksPanel),
    timelineSection(shell, "context", lang + "|" + identityKey(S.contextState), renderContextPanel),
    timelineSection(
      shell,
      "security",
      lang + "|" + identityKey(S.securityState),
      renderSecurityPanel,
    ),
  ]);
  syncActionTimelineHistoryState(shell.historyState);
  // R1-UIA-22: a sub-agent's page has no recovery actions of its own; the
  // branch panel's note says where they are.
  const hasRecovery =
    !onChildFrame() &&
    !!(
      S.recoveryActions ||
      (S.recoveryState && (S.recoveryState.status || (S.recoveryState.log || []).length))
    );
  const actionNodes = [shell.historyState];
  const technicalNodes = [
    // The status words also depend on the kernel's own state (not started vs
    // exited), which `runtime` does not carry: key on what is shown.
    timelineSection(
      shell,
      "runtime",
      lang + "|" + JSON.stringify(runtime) + "|" + runtimeStatusText(runtime.status),
      () => runtimeSummaryNode(false, runtime),
    ),
  ];
  if (hasRecovery)
    technicalNodes.push(
      timelineSection(
        shell,
        "recovery",
        [
          lang,
          identityKey(S.recoveryState),
          identityKey(S.recoveryActions),
          S._recoveryActionLoading || "",
          errorWords("recoveryAction"),
          S.currentId || "",
          (S.branchState && S.branchState.branch_id) || "",
        ].join("|"),
        () => recoveryTimelineCard(S.recoveryState, S.recoveryActions),
      ),
    );
  technicalNodes.push(shell.side);
  syncTimelineChildren(shell.technicalBody, technicalNodes);
  // A recovery that stopped part-way or failed has actions the viewer needs:
  // show them, whatever was remembered (the stored choice is left alone).
  const recoveryStatus = String((S.recoveryState && S.recoveryState.status) || "").toLowerCase();
  if (recoveryStatus === "partial" || recoveryStatus === "failed") shell.technical.open = true;
  if (groups.length) actionNodes.push(actionTimelineLedger(groups, branchScope, rootFrameScope));
  else {
    destroyActionTimelineView();
    // The recovery card no longer shares this column, so it does not stand in
    // for the empty message.
    if (!timeline.has_more_before && !S.workbenchErrors.timelineHistory) {
      const loading = !!S._workbenchLoading;
      actionNodes.push(
        timelineSection(shell, "empty", lang + "|" + loading, () =>
          el(
            "div",
            "workbench-empty timeline-empty",
            loading ? t("timeline.loading") : t("timeline.empty"),
          ),
        ),
      );
    }
  }
  syncTimelineChildren(shell.actions, actionNodes);
  if (groups.length) updateActionTimelineLedger({ direction: "render" });
  else S._timelineRestoreFocusGroupId = null;
  // Only put focus back if this render lost it: refocusing a field that kept
  // it (or resetting its caret) would break an IME composition in progress.
  if (restoreInspectorFocus && S._timelineView) {
    const close = S._timelineView.inspectorHost.querySelector("button");
    if (close && !S._timelineView.inspectorHost.contains(document.activeElement)) {
      try {
        close.focus({ preventScroll: true });
      } catch {
        close.focus();
      }
    }
  } else if (restoreSearchFocus && S._timelineView) {
    const input = S._timelineView.search.input;
    if (document.activeElement !== input) {
      try {
        input.focus({ preventScroll: true });
      } catch {
        input.focus();
      }
      if (searchSelection && searchSelection[0] != null)
        try {
          input.setSelectionRange(searchSelection[0], searchSelection[1]);
        } catch {
          /* ignore */
        }
    }
  }
  restoreTimelineFocus(root, focusedControl);
}
