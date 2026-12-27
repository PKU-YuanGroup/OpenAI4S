/**
 * Kernel cache, chips-side fetch, stop/start/restart, env switch, REPL execute.
 *
 * `_kc` lives in the F-05 notebook store. Invalidate timings (verbatim):
 * kernel_status, turnDone, nbSwitchEnv (app.js:5352, 5854, 10060).
 */

import { computed } from "@preact/signals";
import { isReady } from "../../compat/stub";
import {
  _kc,
  _replDrafts,
  _replLanguage,
  artifactWorkbench,
  pendingReplIdentity,
  variableInspector,
  type KernelCache,
} from "../../stores/notebook";
import { currentId } from "../../stores/session";
import { field } from "../../stores/signal-field";
import { running } from "../../stores/stream";
import {
  actionTimeline,
  branchState,
  executionQueue,
  recoveryActions,
  recoveryState,
  securityState,
} from "../../stores/timeline";
import { activeTab, dock } from "../../stores/ui";
import { t } from "../../i18n/runtime";
import { copyFailedText, copyText } from "../chrome/clipboard";
import { askConfirm } from "../chrome/dialog";
import { queueRefusalText, saysCancelled } from "../chrome/queue-refusal";
import { sessionBusyText } from "../chrome/session-busy";
import {
  askToStop,
  noteStart,
  noteStopped,
  recentStopLine,
  rememberStopLine,
  stopSessionKernels,
  stoppingSessions,
} from "../compute/monitor";
import { forkFromCell } from "../execution/branch";
import { mintClientRequestId } from "../receipts/receipts";
import { publicText } from "../scrub/scrub";
import { hintMeanwhile } from "../sessions/chrome";
import { dropHint, hintRefusal, hintThroughReread } from "../timeline/api";
import { sanitizeSecurity } from "../timeline/sanitize";
import type { SecurityState } from "../timeline/types";
import type { WsMessage } from "../ws/types";
import {
  loadExecutionLog,
  nbCellKey,
  notebookDisplayEntries,
  notebookFetch,
  notifyLoadArtifacts,
} from "./cells";
import { nbLabelT, nbT } from "./copy";
import {
  REPL_RECEIPT_RETRIES,
  REPL_RECEIPT_RETRY_MS,
  forgetReplReceipt,
  outstandingReplReceipts,
  queryReplReceipt,
  rememberReplReceipt,
  replReceiptGraceLeft,
  replReceiptWithinGrace,
  replRefusalText,
  type ReplReceiptOutcome,
  type ReplReceiptRecord,
} from "./receipt";
import { nbRender } from "./scroll";
import type { KernelEnvRow, KernelStatus, NotebookCell } from "./types";

export { kernelIdFromEnv, kernelLabel } from "./labels";

/**
 * The kernel facts last read for a session, one immutable value the dock
 * renders from. It replaces paintKernel()'s writes into element refs and the
 * kernelEpoch counter that told Preact about in-place `_kc` edits.
 * Invalidation clears the `_kc` read cache, not this: what was last read
 * stays on screen until the next read replaces it, so the status line does
 * not flash "…" and the REPL panel does not unmount after every turn.
 */
export type KernelView = {
  sid: string;
  st: KernelStatus | null;
  envs: KernelEnvRow[] | null;
  cur: string | null;
};

export const kernelView = field<KernelView | null>(() => null);

/** The environment picked in the select, shown until a read for that session answers. */
export const envChoice = field<{ sid: string; name: string; posting: boolean } | null>(() => null);

function viewFor(sid: string | null | undefined): KernelView | null {
  const view = kernelView.value;
  return view && sid && view.sid === sid ? view : null;
}

/** The open session's last-read kernel status, or null before its first read. */
export function currentKernelStatus(): KernelStatus | null {
  const view = viewFor(currentId.value);
  return view ? view.st : null;
}

/** The open session's last-read environments. */
export function currentKernelEnvs(): { envs: KernelEnvRow[] | null; cur: string | null } {
  const view = viewFor(currentId.value);
  return { envs: view ? view.envs : null, cur: view ? view.cur : null };
}

/** `_kc` is replaced, never edited in place, so a reader of the signal hears about it. */
function writeKc(patch: Partial<KernelCache>): void {
  _kc.value = { ..._kc.value, ...patch };
}

function dockIsNotebook(): boolean {
  const d = dock.value as { open?: boolean } | null;
  return !!(d && d.open && activeTab.value === "notebook");
}

function hint(msg: string, err?: boolean): void {
  const fn = (globalThis as unknown as { hint?: unknown }).hint;
  if (isReady(fn)) (fn as (m: string, e?: boolean) => void)(msg, err);
}

function apiErrorText(e: unknown): string {
  const refused = queueRefusalText(e);
  if (refused) return refused;
  const err = e as { message?: string; requestId?: string } | null;
  const msg = err && err.message ? String(err.message) : String(e);
  return err && err.requestId ? `${msg} [${err.requestId}]` : msg;
}

/**
 * The kernel reads in flight, one per session. The `_kc` busy flags these
 * replace were single flags that neither a session switch nor an invalidation reset:
 * B's read was skipped while A's was still out, A's answer was then dropped
 * as another session's, and B's status line stayed at "…".
 */
let statusRead: { sid: string } | null = null;
let envRead: { sid: string } | null = null;
/** Bumped by every invalidation; an answer from before one is shown but read again. */
let invalidations = 0;

/** app.js:9955. */
export function invalidateKernelCache(): void {
  writeKc({ id: null, st: null, stAt: 0, envs: null, cur: null, envAt: 0 });
  invalidations += 1;
}

/**
 * Notebook slice of turnDone (app.js:5854). F-11 must call this from turnDone;
 * this lane must not register a second `frame_update` handler.
 */
export function notebookOnTurnDone(): void {
  invalidateKernelCache();
  if (dockIsNotebook()) nbRender();
}

export function kernelStatusOf(value: unknown): KernelStatus {
  return value && typeof value === "object" ? (value as KernelStatus) : {};
}

export function replEnabledNow(): boolean {
  const st = kernelStatusOf(currentKernelStatus());
  return !!(st.repl_enabled && !(st.view_only && st.trust_state === "quarantined"));
}

/**
 * The REPL-or-status-strip choice, for the dock. A computed boolean only
 * notifies when it flips; reading the view directly re-rendered the whole
 * dock after every kernel read.
 */
export const replEnabled = computed(replEnabledNow);

/**
 * The dock's kernel reads, run after a dock render: only while the Notebook
 * is on screen, and each read still skips while fresh. They ran from layout
 * effects after every render of the status strip or REPL panel, shown or
 * not, so a Notebook opened once kept reading /kernel and /environments from
 * behind the Files tab.
 */
export function syncKernel(envs: boolean): void {
  if (!dockIsNotebook() || !currentId.value) return;
  void refreshKernelState();
  if (envs) void refreshKernelEnvs();
}

type Identity = { execution_id: string; owner: { kind: string; id: string } };

/** app.js:3006-3009, enough for REPL busy + owner chips. */
export function identityForOwner(queue: unknown, ownerKind: string | null): Identity | null {
  const safe = (queue && typeof queue === "object" ? queue : {}) as {
    owner?: { execution_id?: string; owner?: { kind?: string; id?: string } };
    queue?: Array<{ execution_id?: string; owner?: { kind?: string; id?: string } }>;
  };
  const candidates = [safe.owner].concat(safe.queue || []).filter(Boolean);
  const ticket = ownerKind
    ? candidates.find((item) => item && item.owner && item.owner.kind === ownerKind)
    : safe.owner;
  return ticket &&
    ticket.execution_id &&
    ticket.owner &&
    ticket.owner.kind &&
    ticket.owner.id
    ? {
        execution_id: ticket.execution_id,
        owner: { kind: ticket.owner.kind, id: ticket.owner.id },
      }
    : null;
}

function latestCellForLanguage(entries: NotebookCell[], language: string): NotebookCell | null {
  const list = entries.filter((cell) =>
    String(cell.language || cell.kernel_id || "python")
      .toLowerCase()
      .startsWith(language),
  );
  return list[list.length - 1] || null;
}

function shortRuntime(value: unknown): string {
  const text = publicText(value, 96);
  return text ? (text.length > 12 ? text.slice(0, 8) + "…" : text) : t("runtime.none");
}

/** One language slot, as the status line and badge describe it. */
export type ShownKernelSlot = {
  language: "python" | "r";
  state: string;
  alive: boolean;
  generation_id: string;
};

function slotStarted(state: unknown, generationId: unknown): boolean {
  return !!generationId || (!!state && state !== "none");
}

/**
 * SCI-35: the slot the status line and badge describe. A kernel read's own
 * fields are the Python slot's, so a session that only ever ran R cells read
 * as "not started" (or "ended") while its R kernel was live. Either slot
 * being live makes the session live; otherwise Python's state is described
 * once Python has started, and R's when only R ever has.
 */
export function shownKernelSlot(st: KernelStatus | null | undefined): ShownKernelSlot {
  const kernel = st || {};
  const r = kernel.r || {};
  const python: ShownKernelSlot = {
    language: "python",
    state: String(kernel.state || "none"),
    alive: !!kernel.alive,
    generation_id: String(kernel.generation_id || ""),
  };
  const rSlot: ShownKernelSlot = {
    language: "r",
    state: String(r.state || "none"),
    alive: !!r.alive,
    generation_id: String(r.generation_id || ""),
  };
  if (python.alive) return python;
  if (rSlot.alive) return rSlot;
  if (!slotStarted(kernel.state, kernel.generation_id) && slotStarted(r.state, r.generation_id)) return rSlot;
  return python;
}

/**
 * The runtime badge's words, one answer for the Notebook badge and the
 * Timeline's runtime strip. "Ended · view only" was shown for a kernel that
 * had never started, and the Timeline kept saying it after the Notebook
 * stopped; an "ended" mode is told apart by the kernel's own state: not
 * started, exited (crashed: a generation ran and its process is gone),
 * stopped, or ended. The dictionary's zh labels were English ("Busy", "Live").
 */
export function runtimeStatusText(
  mode: string,
  kernel: KernelStatus | null = currentKernelStatus(),
): string {
  if (mode === "ended" && kernel) {
    const slot = shownKernelSlot(kernel);
    const idle = !slot.alive && !kernel.turn_running;
    if (idle && slot.state === "none") {
      return slot.generation_id ? nbT("nb.kernel.stateExited") : nbT("nb.kernel.notStarted");
    }
    if (idle && slot.state === "stopped") return t("nb.kernel.stateStopped");
  }
  return nbT("nb.runtime." + mode);
}

/** The runtime badge's mode: runtimeSummary().status without the rest. */
export function runtimeStatus(): string {
  const queue = (executionQueue.value || {}) as { owner?: unknown };
  const recoveryStatus = String(
    ((recoveryState.value || {}) as Record<string, unknown>).status || "",
  ).toLowerCase();
  const kcSt = kernelStatusOf(currentKernelStatus());
  if (/fail|error/.test(recoveryStatus)) return "failed";
  if (/partial/.test(recoveryStatus)) return "partial";
  if (/restor|recover|bootstrap|validat/.test(recoveryStatus)) return "restoring";
  if (queue.owner || running.value || kcSt.turn_running) return "busy";
  // SCI-35: a live R kernel is a live session, Python's slot or not.
  if (shownKernelSlot(kcSt).alive) return "live";
  return "ended";
}

/** app.js:3398-3424. Compact port for the notebook badge. */
export function runtimeSummary(): {
  status: string;
  branch: string;
  python: string;
  r: string;
  viewOnly: boolean;
  trustState: string;
  revision: number | null;
  owner: string;
  ownerId: string;
  queue: number;
} {
  const queue = (executionQueue.value || {}) as {
    owner?: { owner?: { kind?: string; id?: string }; owner_kind?: string; owner_id?: string };
    queued_count?: number;
    queue?: unknown[];
  };
  const ownerTicket = queue.owner || null;
  const owner = (ownerTicket && ownerTicket.owner) || {};
  const recovery = (recoveryState.value || {}) as Record<string, unknown>;
  const actions = (recoveryActions.value || {}) as Record<string, unknown>;
  const kcSt = kernelStatusOf(currentKernelStatus());
  const trustState = publicText(
    recovery.trust_state || actions.trust_state || kcSt.trust_state,
    32,
  );
  const explicitRecoveryRequired =
    recovery.explicit_recovery_required === true ||
    actions.explicit_recovery_required === true ||
    kcSt.explicit_recovery_required === true;
  const viewOnly =
    explicitRecoveryRequired ||
    recovery.view_only === true ||
    actions.view_only === true ||
    kcSt.view_only === true;
  const status = runtimeStatus();
  // One projection for the whole summary; it used to be computed three times.
  const entries = notebookDisplayEntries();
  const pythonCell = latestCellForLanguage(entries, "python");
  const rCell = latestCellForLanguage(entries, "r");
  const branchObj = branchState.value as { branch_id?: string } | null;
  const timeline = actionTimeline.value as { branch_id?: string } | null;
  const branch =
    (branchObj && branchObj.branch_id) ||
    (timeline && timeline.branch_id) ||
    (recovery && recovery.branch_id) ||
    currentId.value;
  const stateRevision =
    recovery.state_revision != null
      ? Number(recovery.state_revision)
      : Math.max(0, ...entries.map((cell) => Number(cell.state_revision) || 0));
  const pyGeneration =
    recovery.python_generation_id ||
    kcSt.python_generation_id ||
    kcSt.generation_id ||
    (pythonCell && pythonCell.generation_id);
  const rGeneration =
    recovery.r_generation_id || (kcSt.r && kcSt.r.generation_id) || (rCell && rCell.generation_id);
  return {
    status,
    branch: publicText(branch, 96),
    python: publicText(pyGeneration, 96),
    r: publicText(rGeneration, 96),
    viewOnly: !!viewOnly,
    trustState,
    revision: stateRevision || null,
    owner: publicText(owner.kind || (ownerTicket && ownerTicket.owner_kind), 48),
    ownerId: publicText(owner.id || (ownerTicket && ownerTicket.owner_id), 96),
    queue: Number(queue.queued_count || (queue.queue || []).length || 0),
  };
}

export { shortRuntime };

export function branchCapability(name: string): boolean {
  const st = branchState.value as { capabilities?: Record<string, unknown> } | null;
  return !!(st && st.capabilities && st.capabilities[name]);
}

/*
 * What the chips and every cell's action row show, as computed values: each
 * notifies its readers only when it changes. The badge read runtimeSummary()
 * and each action row read branchState and the kernel view, so every
 * Timeline refresh (a new branchState object) and every kernel read
 * re-rendered the chips and the action row of every finished cell.
 */
export const runtimeBadge = computed(runtimeStatus);
export const canForkFromCell = computed(() => branchCapability("fork_from_cell"));
export const canPromote = computed(() => branchCapability("promote"));
export const canRerun = computed(() => !!kernelStatusOf(currentKernelStatus()).repl_enabled);

/**
 * A REPL execution for the open session is being submitted, queued or
 * running: the REPL runs one at a time. `pendingReplIdentity` is set before
 * the POST goes out, so a second click of Rerun or Run finds it. Rerun
 * ignored this and a double click ran the cell twice.
 */
export const replBusy = computed(() => {
  const pending = pendingReplIdentity.value as { frame_id?: string } | null;
  return !!(
    (pending && pending.frame_id === currentId.value) ||
    identityForOwner(executionQueue.value, "user_repl")
  );
});

/**
 * What the REPL holds about the manual Cell it is waiting for (P0-2).
 * `client_request_id` is the submission's receipt key. `execution_id` and
 * `owner` exist only once the server named them -- a 202, or an accepted
 * receipt -- and `confirmed` says so; `unconfirmed` marks a submission whose
 * answer was lost and whose receipt is being asked.
 */
export type PendingRepl = {
  frame_id: string;
  client_request_id?: string;
  execution_id?: string;
  owner?: { kind: string; id: string };
  accepted?: boolean;
  confirmed?: boolean;
  unconfirmed?: boolean;
};

function pendingRepl(): PendingRepl | null {
  const value = pendingReplIdentity.value as PendingRepl | null;
  return value && typeof value === "object" ? value : null;
}

/**
 * Whether a pending REPL identity names an exact execution to interrupt.
 * A receipted submission does only once the server confirmed its execution
 * id; until then it names nothing, and guessing -- the first cached
 * `user_repl` ticket -- could interrupt another tab's or another member's
 * Cell. An identity without a receipt key is the older shape and names its
 * own execution.
 */
export function confirmedReplTarget(pending: unknown): boolean {
  const p = pending && typeof pending === "object" ? (pending as PendingRepl) : null;
  return !!(
    p &&
    p.execution_id &&
    p.owner &&
    p.owner.kind &&
    p.owner.id &&
    (p.confirmed || !p.client_request_id)
  );
}

/** Interrupt is offered only for a confirmed target (hidden while a submission is unconfirmed). */
export const replInterruptible = computed(() => {
  const pending = pendingRepl();
  if (pending && pending.frame_id === currentId.value) return confirmedReplTarget(pending);
  return !!identityForOwner(executionQueue.value, "user_repl");
});

/** The session a fork from a cell is in flight for. */
export const forkPending = field<string | null>(() => null);
export const forkBusy = computed(() => !!forkPending.value && forkPending.value === currentId.value);

/**
 * A Stop/Start/Restart in flight for a session. The header showed the old
 * generation and "Busy" until the request returned, with nothing saying a
 * restart had been asked for -- and a restart waits its turn behind whatever
 * owns the kernel.
 */
export const kernelAction = field<{ sid: string; action: string } | null>(() => null);

/**
 * Ask before a Stop. While a stop of this session is already out -- the
 * Compute panel's too -- a click is told so and asks nothing.
 */
async function confirmStop(sid: string): Promise<boolean> {
  if (stoppingSessions.value.has(sid)) hint(nbT("nb.kernel.action.stop"));
  return askToStop(sid, () => askConfirm(nbLabelT("nb.kernel.stopConfirm"), { danger: true }));
}

/** Stop the kernel and say what the answer proves, unless another session was opened meanwhile. */
async function stopKernel(sid: string): Promise<void> {
  const outcome = await stopSessionKernels(sid, (id) => notebookFetch(`/frames/${id}/kernel/stop`, { method: "POST" }));
  if (currentId.value !== sid) return;
  if (outcome.kind === "refused") hint(t("nb.kernel.opFailed", outcome.error), true);
  else if (outcome.kind === "none") hint(nbT("nb.kernel.stopNone"));
  else if (outcome.kind !== "busy") {
    const unconfirmed = outcome.kind === "unconfirmed";
    const line = () =>
      unconfirmed
        ? nbT("nb.kernel.stopUnconfirmed")
        : outcome.kind === "stopped"
          ? nbT(outcome.cancelled === 1 ? "nb.kernel.stopped.one" : "nb.kernel.stopped", outcome.cancelled)
          : nbT("nb.kernel.stoppedUncounted");
    hint(line(), unconfirmed);
    rememberStopLine(sid, line, unconfirmed);
  }
}

/**
 * Say why a request about a session's kernel failed, unless another session was
 * opened meanwhile. When a switch of the branch refused it, this window is about
 * to read the session again, and the line has to outlast that.
 */
function kernelRequestFailed(sid: string, line: string, error: unknown): void {
  if (currentId.value === sid) hintRefusal(() => t(line, apiErrorText(error)), "kernel");
}

/** app.js:9911-9918 */
export async function kernelCtl(action: string): Promise<void> {
  const sid = currentId.value;
  if (!sid) return;
  if (action === "restart" && !(await askConfirm(t("nb.kernel.restartConfirm"), { danger: true }))) return;
  if (action === "stop" && !(await confirmStop(sid))) return;
  if (currentId.value !== sid) return;
  const ticket = { sid, action };
  kernelAction.value = ticket;
  dropHint("kernel");
  if (dockIsNotebook()) nbRender();
  let answered = (): void => undefined;
  try {
    if (action === "restart") {
      // A restart queues behind the execution that owns the kernel. The
      // user's own running cell is about to lose its namespace anyway, so
      // interrupt it rather than make the restart wait for it to finish; an
      // agent turn is not the restart button's to stop, so say it waits.
      if (identityForOwner(executionQueue.value, "user_repl")) await interruptRepl();
      else if (identityForOwner(executionQueue.value, "agent"))
        answered = hintMeanwhile(() => (currentId.value === sid && running.value ? nbT("nb.kernel.restartWaits") : ""));
    }
    if (action === "stop") await stopKernel(sid);
    else await notebookFetch(`/frames/${sid}/kernel/${action}`, { method: "POST" });
  } catch (e) {
    kernelRequestFailed(sid, "nb.kernel.opFailed", e);
  } finally {
    answered();
    if (kernelAction.value === ticket) kernelAction.value = null;
  }
  invalidateKernelCache();
  if (dockIsNotebook()) nbRender();
}

/**
 * SYNC-27: why the last manual run was refused, for the Notebook pane to show
 * beside the input. It used to go under the chat composer, away from the
 * Notebook the user was typing in. Per session; the next accepted run clears it.
 * `receipt` (P0-2) marks "Submission pending confirmation" for that receipt
 * key, shown with a "Check again" control.
 */
export const replNotice = field<{ sid: string; text: string; receipt?: string } | null>(() => null);

function languageLabel(language: unknown): string {
  return String(language || "").toLowerCase() === "r" ? "R" : "Python";
}

/**
 * app.js:9920-9947, with a submission receipt (P0-2). The REPL's controls
 * follow `pendingReplIdentity`, set here.
 *
 * The page mints the receipt key and stores it before the POST; the server
 * mints the execution id. A 202 adopts that id. A 4xx is a definite refusal:
 * nothing ran and the draft stays in the editor. No answer, or a 5xx, is not
 * a failure -- the server may have taken the Cell -- so the receipt is asked
 * and the REPL says "Submission pending confirmation". Nothing is ever sent
 * again on the page's own initiative. True only when the Cell was accepted.
 *
 * `onLateAccept` is for a caller that lets go of the code on true (the REPL
 * draft, the composer's block). When the answer was lost and the receipt is
 * asked, whichever ask first finds the Cell accepted -- the first read, a
 * re-ask, "Check again", a reopen of the session -- runs it, once, so code
 * that already ran is not left there to be run again. It is on the watch from
 * the start, since an ask can decide the receipt while the first read is still
 * out. The caller lets go only of text that is still exactly what ran, so its
 * own letting go on true finds nothing left to do. True comes only from the
 * first read that decided the receipt itself: one that answers after another
 * ask decided it resolves false, since that ask already let go, and the user
 * may by then be writing the next Cell where the code was.
 */
export async function executeNotebookCode(
  code: string,
  language: string,
  onLateAccept?: () => void,
): Promise<boolean> {
  code = String(code || "");
  language = String(language || "python").toLowerCase() === "r" ? "r" : "python";
  if (!code.trim() || !currentId.value || replBusy.value) return false;
  const frameId = currentId.value;
  let clientRequestId: string;
  try {
    // Before anything changes: minting refuses without a platform CSPRNG.
    clientRequestId = mintClientRequestId();
  } catch (error) {
    replNotice.value = { sid: frameId, text: t("nb.repl.execFailed", apiErrorText(error)) };
    if (dockIsNotebook()) nbRender();
    return false;
  }
  pendingReplIdentity.value = { frame_id: frameId, client_request_id: clientRequestId } satisfies PendingRepl;
  // Kept in memory too: the grace runs from it where storage refused the stamp.
  const minted = Date.now();
  rememberReplReceipt(frameId, clientRequestId);
  let settled: "accepted" | "refused" | "unconfirmed" = "refused";
  try {
    let response: Record<string, unknown> | null;
    try {
      response = await notebookFetch(`/frames/${frameId}/kernel/execute`, {
        method: "POST",
        body: JSON.stringify({ code, language, client_request_id: clientRequestId }),
      });
    } catch (error) {
      const status = (error as { status?: unknown } | null)?.status;
      if (typeof status === "number" && status >= 400 && status < 500) {
        // A definite refusal: nothing ran, so there is nothing to ask.
        forgetReplReceipt(frameId, clientRequestId);
        replNotice.value = { sid: frameId, text: t("nb.repl.execFailed", apiErrorText(error)) };
        // Refused because the switch went off in another window: the next read
        // brings the pane in line (the input goes; the status strip says why).
        invalidateKernelCache();
        return false;
      }
      // No answer, or a 5xx: the server may have taken it.
      settled = "unconfirmed";
      const first = await watchUnconfirmedRepl(frameId, clientRequestId, language, minted, onLateAccept);
      if (first && first.kind === "accepted") settled = "accepted";
      return settled === "accepted";
    }
    // Answered: there is nothing left to ask the receipt.
    forgetReplReceipt(frameId, clientRequestId);
    const state =
      response && response.admission_state != null
        ? response.admission_state
        : response && response.status === "accepted"
          ? "accepted"
          : undefined;
    if (state === "accepted") {
      settled = "accepted";
      adoptReplExecution(frameId, clientRequestId, (response || {}) as ReplReceiptRecord);
      hint(t("nb.action.queued", languageLabel(language)));
      if (replNotice.value && replNotice.value.sid === frameId) replNotice.value = null;
      return true;
    }
    if (state === "refused") {
      replNotice.value = {
        sid: frameId,
        text: nbT("nb.receipt.refused", replRefusalText((response || {}) as ReplReceiptRecord)),
      };
      invalidateKernelCache();
      return false;
    }
    // Anything else is not an answer this page can act on: ask the receipt.
    rememberReplReceipt(frameId, clientRequestId);
    settled = "unconfirmed";
    const first = await watchUnconfirmedRepl(frameId, clientRequestId, language, minted, onLateAccept);
    if (first && first.kind === "accepted") settled = "accepted";
    return settled === "accepted";
  } finally {
    const pending = pendingRepl();
    if (settled === "refused" && pending && pending.client_request_id === clientRequestId) {
      pendingReplIdentity.value = null;
    }
    if (currentId.value === frameId && dockIsNotebook()) nbRender();
  }
}

/**
 * Take the server's execution identity for a submission. Not adopted when
 * the REPL is already waiting for a different submission. A Cell that
 * finished before its id was known -- its terminal event arrived while the
 * page could not match it -- is settled at once.
 */
function adoptReplExecution(frameId: string, clientRequestId: string, record: ReplReceiptRecord): boolean {
  const current = pendingRepl();
  if (current && current.client_request_id !== clientRequestId) return false;
  const executionId = typeof record.execution_id === "string" ? record.execution_id : "";
  const given = record.owner;
  const owner =
    given && given.kind && given.id
      ? { kind: String(given.kind), id: String(given.id) }
      : executionId
        ? { kind: "user_repl", id: executionId }
        : undefined;
  pendingReplIdentity.value = {
    frame_id: frameId,
    client_request_id: clientRequestId,
    ...(executionId ? { execution_id: executionId } : {}),
    ...(owner ? { owner } : {}),
    accepted: true,
    confirmed: !!(executionId && owner),
  } satisfies PendingRepl;
  if (executionId && replTerminals.includes(executionId)) {
    pendingReplIdentity.value = null;
    settleReplHistory(frameId);
  }
  return true;
}

/** After a manual Cell ended: kernel facts, history and artifacts are read again. */
function settleReplHistory(frameId: string): void {
  invalidateKernelCache();
  if (currentId.value === frameId) {
    void loadExecutionLog(frameId).catch(() => {});
    notifyLoadArtifacts(frameId);
    scheduleWorkbenchRefresh();
    nbRender();
  }
}

/**
 * Terminal `user_repl` executions this page saw, newest last and bounded. A
 * Cell can finish before its 202 arrives, and before the 202 the page has no
 * execution id to match the terminal event against; adoption looks here.
 */
const replTerminals: string[] = [];

export function noteReplTerminal(executionId: unknown): void {
  if (typeof executionId !== "string" || !executionId || replTerminals.includes(executionId)) return;
  replTerminals.push(executionId);
  if (replTerminals.length > 64) replTerminals.shift();
}

/**
 * Settle a REPL execution whose terminal event this page never received.
 *
 * Only `execution_state` used to clear `pendingReplIdentity`. A socket the
 * server dropped (a flood of output overflowed its queue) loses that event,
 * and when the resubscribe declares a gap nothing replays it -- the input
 * stayed disabled until a reload. After a gap the server's queue is the
 * truth: an accepted execution it no longer lists has finished.
 */
export async function reconcilePendingRepl(frameId: string): Promise<void> {
  const before = pendingReplIdentity.value as { frame_id?: string; execution_id?: string; accepted?: boolean } | null;
  if (!before || before.frame_id !== frameId || !before.accepted || !before.execution_id) return;
  let snapshot: unknown;
  try {
    snapshot = await notebookFetch(`/frames/${frameId}/execution-queue`);
  } catch {
    return;
  }
  const now = pendingReplIdentity.value as { execution_id?: string } | null;
  if (!now || now.execution_id !== before.execution_id) return;
  const queue = (snapshot && typeof snapshot === "object" ? snapshot : {}) as {
    owner?: { execution_id?: string } | null;
    queue?: Array<{ execution_id?: string } | null>;
  };
  const listed = [queue.owner].concat(queue.queue || []).some((item) => !!item && item.execution_id === before.execution_id);
  if (listed) return;
  pendingReplIdentity.value = null;
  settleReplHistory(frameId);
}

// ---- P0-2: receipts of manual Cells whose answer was lost --------------------

type ReplWatch = {
  fid: string;
  id: string;
  attempts: number;
  /** Found in storage by a reopened page, not submitted by this one. */
  reopened: boolean;
  language: string;
  lastReason?: string;
  /**
   * When this page minted the key, for its own submission: the grace runs
   * from it where storage refused the stamp (a full quota, blocked site data).
   */
  minted?: number;
  /**
   * The submitting caller's `onLateAccept`, held from the moment the watch
   * exists: the first ask that finds the Cell accepted runs it, then drops it.
   */
  onAccepted?: () => void;
};

/** One watcher per receipt key, until it is decided either way. */
const replWatchers = new Map<string, ReplWatch>();
/** One pending re-ask sweep per session. */
const replRetries = new Map<string, ReturnType<typeof setTimeout>>();
/** When an unconfirmed submission stops holding the REPL busy, per key. */
const replReleases = new Map<string, ReturnType<typeof setTimeout>>();

/** Tests: forget every watcher, timer and remembered terminal. */
export function resetReplReceipts(): void {
  for (const timer of replRetries.values()) clearTimeout(timer);
  for (const timer of replReleases.values()) clearTimeout(timer);
  replRetries.clear();
  replReleases.clear();
  replWatchers.clear();
  replTerminals.length = 0;
}

export function watchingReplReceipt(id: string): boolean {
  return replWatchers.has(id);
}

function clearReceiptNotice(fid: string, id: string): void {
  const notice = replNotice.value;
  if (notice && notice.sid === fid && notice.receipt === id) replNotice.value = null;
}

/**
 * This page's own lost answer: the REPL stays busy (Run disabled, draft kept,
 * Interrupt hidden) while the receipt is asked a bounded number of times and
 * the key is inside its grace; then the input is released with the notice
 * and "Check again" still shown (decision D4). Resolves with the first
 * answer. `onAccepted` goes on the watch before the notice offers "Check
 * again", so an ask that decides the receipt while the first read is still
 * out lets go of the code too.
 */
async function watchUnconfirmedRepl(
  frameId: string,
  clientRequestId: string,
  language: string,
  minted: number,
  onAccepted: (() => void) | undefined,
): Promise<ReplReceiptOutcome | null> {
  replWatchers.set(clientRequestId, {
    fid: frameId,
    id: clientRequestId,
    attempts: 0,
    reopened: false,
    language,
    minted,
    onAccepted,
  });
  holdUnconfirmedRepl(frameId, clientRequestId);
  replNotice.value = { sid: frameId, text: nbT("nb.receipt.pending"), receipt: clientRequestId };
  return checkReplReceipt(clientRequestId);
}

/**
 * The REPL waits for this submission, whose execution nothing names yet:
 * Run disabled, Interrupt hidden. Not over a different one it already waits for.
 */
function holdUnconfirmedRepl(frameId: string, clientRequestId: string): void {
  const pending = pendingRepl();
  if (!pending || pending.client_request_id === clientRequestId) {
    pendingReplIdentity.value = {
      frame_id: frameId,
      client_request_id: clientRequestId,
      unconfirmed: true,
    } satisfies PendingRepl;
  }
}

/**
 * Ask now and act on the answer. Read-only: never a resend. Null when there
 * is nothing to act on: no watch for the key, or another ask decided the
 * receipt while this read was out and acted on its own answer then.
 */
export async function checkReplReceipt(id: string): Promise<ReplReceiptOutcome | null> {
  const watch = replWatchers.get(id);
  if (!watch) return null;
  const outcome = await queryReplReceipt(watch.fid, id);
  // Superseded while the read was out.
  if (replWatchers.get(id) !== watch) return null;
  applyReplReceipt(watch, outcome);
  return outcome;
}

/** "Check again": ask once more, with the automatic re-asks reset. */
export function recheckReplReceipt(fid: string, id: string): void {
  let watch = replWatchers.get(id);
  if (!watch) {
    watch = { fid, id, attempts: 0, reopened: true, language: "" };
    replWatchers.set(id, watch);
  }
  watch.attempts = 0;
  void checkReplReceipt(id).catch(() => {});
}

function applyReplReceipt(watch: ReplWatch, outcome: ReplReceiptOutcome): void {
  const { fid, id } = watch;
  const here = currentId.value === fid;
  // Indeterminate is final on the server: a previous daemon correlated the
  // Cell and stopped before recording whether it started, so asking again can
  // only say so again. Decided once it can be said here; off screen, the key
  // stays for the next open of the session to ask and say.
  const indeterminate = outcome.kind === "unconfirmed" && outcome.reason === "indeterminate" && here;
  if (outcome.kind !== "unconfirmed" || indeterminate) {
    replWatchers.delete(id);
    const release = replReleases.get(id);
    if (release) clearTimeout(release);
    replReleases.delete(id);
    forgetReplReceipt(fid, id);
    clearReceiptNotice(fid, id);
  }
  if (outcome.kind === "accepted") {
    const pending = pendingRepl();
    if (outcome.active) {
      // Restored by its exact id: busy, and an exact target to interrupt.
      if (adoptReplExecution(fid, id, outcome.record)) {
        if (here) hint(t("nb.action.queued", languageLabel(outcome.record.language || watch.language)));
        // The queue read behind "active" can predate this page's subscription,
        // and a Cell that ended between that read and the subscription told
        // nobody here. Asked again now; the subscription's replay_end asks too
        // (ws/handlers.ts), so one of the two comes after both.
        void reconcilePendingRepl(fid);
      }
    } else {
      // Already finished (or never produced a Cell): history has what ran.
      if (pending && pending.client_request_id === id) pendingReplIdentity.value = null;
      settleReplHistory(fid);
    }
    // It ran (or is running): the caller lets go of the code it was run from.
    const letGo = watch.onAccepted;
    watch.onAccepted = undefined;
    if (letGo) {
      try {
        letGo();
      } catch {
        /* the caller's own input; the REPL's state is already right */
      }
    }
    if (here && dockIsNotebook()) nbRender();
    return;
  }
  if (outcome.kind === "refused") {
    const pending = pendingRepl();
    if (pending && pending.client_request_id === id) pendingReplIdentity.value = null;
    if (here) {
      replNotice.value = {
        sid: fid,
        text: nbT(watch.reopened ? "nb.receipt.refusedEarlier" : "nb.receipt.refused", replRefusalText(outcome.record)),
      };
    }
    invalidateKernelCache();
    if (here && dockIsNotebook()) nbRender();
    return;
  }
  if (indeterminate) {
    // Said once, with no "Check again": neither resent nor taken as run, and
    // the draft is the user's (B2-7).
    const pending = pendingRepl();
    if (pending && pending.client_request_id === id) pendingReplIdentity.value = null;
    replNotice.value = { sid: fid, text: nbT("nb.receipt.indeterminate") };
    invalidateKernelCache();
    if (dockIsNotebook()) nbRender();
    return;
  }
  // Pending, indeterminate off screen, 404, 5xx or offline: say so, never resend.
  watch.lastReason = outcome.reason;
  if (watch.reopened && outcome.reason === "not_found" && replReceiptWithinGrace(fid, id)) {
    // Another tab's POST may still be on its way: re-ask quietly, bounded by
    // the grace rather than by the count. Only a 404 says that much.
    watch.attempts = 0;
  } else {
    // Claimed and not yet admitted (its POST waits behind a kernel Stop, say):
    // a reopened page waits for it as for its own submission (decision D4),
    // and lets go the same way once the re-asks and the grace are spent.
    if (watch.reopened && outcome.reason === "pending") holdUnconfirmedRepl(fid, id);
    if (here) replNotice.value = { sid: fid, text: nbT("nb.receipt.pending"), receipt: id };
  }
  if (watch.attempts < REPL_RECEIPT_RETRIES) scheduleReplRetry(fid);
  else scheduleReplRelease(watch);
  if (here && dockIsNotebook()) nbRender();
}

function scheduleReplRetry(fid: string): void {
  if (replRetries.has(fid)) return;
  replRetries.set(
    fid,
    setTimeout(() => {
      replRetries.delete(fid);
      // Only while the session is the one on screen; a reopen asks again.
      if (currentId.value !== fid) return;
      for (const watch of [...replWatchers.values()]) {
        if (watch.fid !== fid || watch.attempts >= REPL_RECEIPT_RETRIES) continue;
        watch.attempts += 1;
        void checkReplReceipt(watch.id).catch(() => {});
      }
    }, REPL_RECEIPT_RETRY_MS),
  );
}

/**
 * The automatic re-asks are spent. Once the key is also past its grace the
 * REPL is the user's again (the notice and "Check again" stay), and a key
 * the server says it never claimed is not asked about after a reload.
 */
function scheduleReplRelease(watch: ReplWatch): void {
  if (replReleases.has(watch.id)) return;
  replReleases.set(
    watch.id,
    setTimeout(() => {
      replReleases.delete(watch.id);
      const pending = pendingRepl();
      if (pending && pending.client_request_id === watch.id && pending.unconfirmed) {
        pendingReplIdentity.value = null;
      }
      if (watch.lastReason === "not_found" && !replReceiptWithinGrace(watch.fid, watch.id, watch.minted)) {
        forgetReplReceipt(watch.fid, watch.id);
      }
      if (currentId.value === watch.fid && dockIsNotebook()) nbRender();
    }, replReceiptGraceLeft(watch.fid, watch.id, watch.minted)),
  );
}

/**
 * What a reopened page does with the keys it still holds for this session.
 * Accepted and still queued or running: the REPL follows that exact
 * execution again. Accepted and gone: history is read. Refused: said once.
 * Unconfirmed: inside the grace a 404 may be another tab's POST still on its
 * way, so it is re-asked quietly; any other answer, or a 404 past the grace,
 * puts the notice up with "Check again". The REPL is not held busy by a key
 * it did not submit, unless the receipt reads pending: the server has claimed
 * that Cell, and the REPL waits for it as for its own.
 */
export async function reconcileReplReceipts(fid: string): Promise<void> {
  const ids = outstandingReplReceipts(fid);
  // And the keys this page still watches for the session, which storage may
  // have refused to keep: their re-asks were dropped while the session was off
  // screen, and the answer to this one more ask schedules them again.
  for (const watch of replWatchers.values()) {
    if (watch.fid === fid && !ids.includes(watch.id)) ids.push(watch.id);
  }
  for (const id of ids) {
    if (!replWatchers.has(id)) replWatchers.set(id, { fid, id, attempts: 0, reopened: true, language: "" });
    await checkReplReceipt(id).catch(() => null);
    if (currentId.value !== fid) return;
  }
}

function runtimeKeyOf(st: KernelStatus | null): string {
  const r = (st && st.r) || {};
  return st
    ? [
        st.state,
        st.alive,
        st.turn_running,
        st.generation_id,
        st.generation,
        st.view_only,
        st.trust_state,
        r.state,
        r.alive,
        r.generation_id,
      ].join(":")
    : "";
}

/** app.js:9993-10018. Reads /kernel when the cache is stale; the dock renders `kernelView`. */
export async function refreshKernelState(): Promise<void> {
  const sid = currentId.value;
  if (!sid) return;
  const kc = _kc.value;
  if (kc.id === sid && kc.st && Date.now() - kc.stAt < 800) return;
  if (statusRead && statusRead.sid === sid) return;
  const read = (statusRead = { sid });
  const generation = invalidations;
  let st: Record<string, unknown> | null;
  try {
    st = await notebookFetch(`/frames/${sid}/kernel`);
  } catch {
    return;
  } finally {
    if (statusRead === read) statusRead = null;
  }
  if (sid !== currentId.value) return;
  const held = _kc.value;
  const shown = viewFor(sid);
  const previousRuntimeKey = runtimeKeyOf(shown ? shown.st : null);
  const status = kernelStatusOf(st);
  writeKc({
    id: sid,
    envs: held.id === sid ? held.envs : null,
    st,
    // An invalidation while this read was out: show it, but read again.
    stAt: generation === invalidations ? Date.now() : 0,
  });
  kernelView.value = { sid, st: status, envs: shown ? shown.envs : null, cur: shown ? shown.cur : null };
  artifactWorkbench.value = !!(st && st.artifact_workbench);
  if (runtimeKeyOf(status) !== previousRuntimeKey && dockIsNotebook()) {
    const raf =
      typeof requestAnimationFrame === "function"
        ? requestAnimationFrame
        : (cb: () => void) => setTimeout(cb, 0);
    raf(() => nbRender());
  }
}

/** app.js:10020-10047. Reads /environments when stale; the select renders `kernelView`. */
export async function refreshKernelEnvs(): Promise<void> {
  const sid = currentId.value;
  if (!sid) return;
  const kc = _kc.value;
  if (kc.id === sid && kc.envs && Date.now() - kc.envAt < 8000) return;
  if (envRead && envRead.sid === sid) return;
  const read = (envRead = { sid });
  const generation = invalidations;
  let data: Record<string, unknown> | null;
  try {
    data = await notebookFetch(`/frames/${sid}/environments`);
  } catch {
    return;
  } finally {
    if (envRead === read) envRead = null;
  }
  if (sid !== currentId.value) return;
  const held = _kc.value;
  const envs = ((data && data.environments) || []) as KernelEnvRow[];
  const cur = data ? data.current : null;
  writeKc({
    id: sid,
    st: held.id === sid ? held.st : null,
    envs,
    cur,
    envAt: generation === invalidations ? Date.now() : 0,
  });
  const shown = viewFor(sid);
  kernelView.value = { sid, st: shown ? shown.st : null, envs, cur: cur == null ? null : String(cur) };
  const choice = envChoice.value;
  if (choice && choice.sid === sid && !choice.posting) envChoice.value = null;
}

/** app.js:10049-10061 — third `_kc` invalidate site. */
export async function nbSwitchEnv(name: string): Promise<void> {
  const sid = currentId.value;
  if (!sid || !name) return;
  envChoice.value = { sid, name, posting: true };
  dropHint("kernel");
  try {
    const r = await notebookFetch(`/frames/${sid}/kernel/env`, {
      method: "POST",
      body: JSON.stringify({ env: name }),
    });
    if (r && r.error) hint(t("nb.kernel.envSwitchFailed", r.error), true);
    // Only a running Python kernel loses its variables; an R pick and a kernel
    // that never started lose nothing, and saying "variables cleared" there
    // was untrue.
    else if (r && r.language === "r") hint(nbT("nb.env.rSelected", name));
    else if (r && r.state !== "running") hint(nbT("nb.env.selectedIdle", name));
    else hint(t("nb.kernel.envSwitched", name));
  } catch (e) {
    kernelRequestFailed(sid, "nb.kernel.envSwitchFailed", e);
  }
  const choice = envChoice.value;
  if (choice && choice.sid === sid && choice.name === name) envChoice.value = { ...choice, posting: false };
  invalidateKernelCache();
  if (dockIsNotebook()) nbRender();
}

/** SCI-20: this session's R cells go back to the default R. */
export async function nbUseDefaultR(): Promise<void> {
  const sid = currentId.value;
  if (!sid) return;
  dropHint("kernel");
  try {
    const r = await notebookFetch(`/frames/${sid}/kernel/env`, {
      method: "POST",
      body: JSON.stringify({ env: "", language: "r" }),
    });
    if (r && r.error) hint(t("nb.kernel.envSwitchFailed", r.error), true);
    else hint(nbT("nb.env.rDefaultSelected"));
  } catch (e) {
    kernelRequestFailed(sid, "nb.kernel.envSwitchFailed", e);
  }
  invalidateKernelCache();
  if (dockIsNotebook()) nbRender();
}

/**
 * Forget the Variable Inspector's reads that describe a namespace that is
 * gone. It went on listing a restarted kernel's variables as if current.
 */
function dropInspectedNamespaces(languages: string[]): void {
  const state = variableInspector.value;
  if (!state || !state.results) return;
  const results = { ...state.results };
  let changed = false;
  for (const language of languages) {
    if (language in results) {
      delete results[language];
      changed = true;
    }
  }
  if (changed) variableInspector.value = { ...state, results };
}

/** kernel_status WS body. app.js:5347-5356 */
export function handleKernelStatus(m: WsMessage): void {
  // "active" is a kernel that a recovery started. A turn has already counted when its kernel starts.
  if (!running.value && ["started", "restarted", "active"].includes(String(m.status))) noteStart();
  if (m.status === "restarted") hint(t("kernel.restarted", m.generation || "?"));
  else if (m.status === "stopped") {
    // The answer to the stop says more than this event, unless it was lost. So does why it cancelled a request.
    const said = recentStopLine();
    const line = said.frameId === currentId.value && !said.error ? said.say : () => t("kernel.stopped");
    if (!saysCancelled()) hint(line());
    noteStopped(currentId.value || "", line);
  }
  else if (m.status === "started") hint(t("kernel.started"));
  else if (m.status === "env_changed") {
    const env = m.env as { name?: string } | undefined;
    hint(t("kernel.envChanged", (env && env.name) || t("kernel.envChanged.default")));
  }
  // A restart also drops the R kernel (the next R cell starts a fresh one).
  if (m.status === "restarted" || m.status === "stopped") dropInspectedNamespaces(["python", "r"]);
  else if (m.status === "env_changed") dropInspectedNamespaces([m.language === "r" ? "r" : "python"]);
  invalidateKernelCache();
  if (m.sandbox) {
    // Scrubbed like every other security write, and only the sandbox half:
    // the permission half the Timeline read from /security stays.
    const sandbox = sanitizeSecurity({ sandbox: m.sandbox }).sandbox;
    const current = securityState.value as SecurityState | null;
    securityState.value = current ? { ...current, sandbox } : sanitizeSecurity({ sandbox: m.sandbox });
  }
  scheduleWorkbenchRefresh();
  if (dockIsNotebook()) nbRender();
}

let scheduleWorkbenchRefreshFn: ((ms?: number) => void) | null = null;
export function setScheduleWorkbenchRefresh(fn: ((ms?: number) => void) | null): void {
  scheduleWorkbenchRefreshFn = fn;
}

export function scheduleWorkbenchRefresh(ms?: number): void {
  if (scheduleWorkbenchRefreshFn) scheduleWorkbenchRefreshFn(ms);
}

let scopedExecFn:
  | ((frameId: string, path: string, label: string, ownerKind?: string) => Promise<{ ok?: boolean } | null>)
  | null = null;

export function setScopedExecutionRequest(
  fn:
    | ((frameId: string, path: string, label: string, ownerKind?: string) => Promise<{ ok?: boolean } | null>)
    | null,
): void {
  scopedExecFn = fn;
}

export async function interruptRepl(): Promise<void> {
  if (!currentId.value) return;
  try {
    if (scopedExecFn) {
      const result = await scopedExecFn(currentId.value, "kernel/interrupt", "notebook interrupt", "user_repl");
      if (result && result.ok) hint(t("nb.repl.interruptSent"));
      return;
    }
    await notebookFetch(`/frames/${currentId.value}/kernel/interrupt`, { method: "POST" });
    hint(t("nb.repl.interruptSent"));
  } catch (error) {
    hint(t("nb.action.failed", apiErrorText(error)), true);
  }
}

/** Code an executed cell handed to the REPL input, applied once by the panel. */
export const replLoad = field<{ seq: number; code: string; language: "python" | "r" } | null>(() => null);
let replLoads = 0;

/**
 * "Edit as new cell": put an executed cell's code in the REPL input to change
 * and run as a new cell. Executed cells are immutable history; before this the
 * only way to change one line was copy, scroll down, paste, edit.
 */
export function editAsNewCell(cell: NotebookCell): void {
  const code = String(cell.source || "");
  if (!code.trim()) return;
  const language = /^r\b/i.test(String(cell.language || cell.kernel_id || "python")) ? "r" : "python";
  const drafts = _replDrafts.value || { python: "", r: "" };
  drafts[language] = code;
  _replLanguage.value = language;
  replLoads += 1;
  replLoad.value = { seq: replLoads, code, language };
  nbRender();
}

/** Earlier REPL submissions in this session, oldest first, for ↑/↓. */
export function replHistory(language: string): string[] {
  const entries: string[] = [];
  for (const cell of notebookDisplayEntries()) {
    if (cell.origin !== "user") continue;
    const slot = /^r\b/i.test(String(cell.language || cell.kernel_id || "python")) ? "r" : "python";
    const source = String(cell.source || "");
    if (slot !== language || !source.trim() || entries[entries.length - 1] === source) continue;
    entries.push(source);
  }
  return entries;
}

/**
 * Copy a cell's source, and say which way it went. Without a clipboard
 * (plain-http LAN deployments) or with the permission refused, this said
 * "Code copied" after putting the code in the REPL draft instead -- a draft
 * hidden unless the REPL is on, set by reassigning the same object, which no
 * reader hears about. The code is on screen to select when copying fails.
 */
export async function copyNotebookCell(source: string): Promise<void> {
  if (await copyText(String(source || ""))) hint(t("nb.action.copied"));
  else hint(copyFailedText(), true);
}

/**
 * Fork from a cell's checkpoint, once. Every click used to POST (each one a
 * new branch with its own copy of the workspace) and success said nothing.
 * `forkFromCell` sends one request and presents a refusal, the 409 for a
 * cell with no exact checkpoint included, with the server's own sentence.
 */
export async function forkNotebookCell(cell: NotebookCell): Promise<void> {
  const frameId = currentId.value;
  const checkpointId = publicText(cell && cell.fork_checkpoint_id, 96);
  if (!frameId || !branchCapability("fork_from_cell") || !checkpointId || forkBusy.value) return;
  forkPending.value = frameId;
  try {
    const refused = await forkFromCell(frameId, nbCellKey(cell));
    if (!refused && currentId.value === frameId) {
      hintThroughReread(() => t("branch.forked", shortRuntime(checkpointId)), "branch");
      scheduleWorkbenchRefresh();
    }
  } finally {
    if (forkPending.value === frameId) forkPending.value = null;
  }
}

export async function promoteNotebookCell(cell: NotebookCell): Promise<void> {
  if (!currentId.value || !branchCapability("promote")) return;
  try {
    const art = await notebookFetch(`/frames/${currentId.value}/artifacts/promote`, {
      method: "POST",
      body: JSON.stringify({ cell_id: nbCellKey(cell) }),
    });
    notifyLoadArtifacts(currentId.value);
    hint(nbLabelT("nb.action.promoted", (art && art.filename) || ""));
  } catch (error) {
    hint(t("nb.action.failed", sessionBusyText(error) ?? apiErrorText(error)), true);
  }
}
