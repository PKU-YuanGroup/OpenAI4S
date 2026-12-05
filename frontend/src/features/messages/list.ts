/**
 * Stored-message rendering, time-order insert, and framed initial paint.
 *
 * Port of app.js `renderStored` (7234-7260), `insertMessageByTime` (7263-7274),
 * `renderEmptySession` (7226-7232), `addMsgActions` (7809-7830), the message
 * @-ref chips (7766-7787), and the openConversation 300-item sync loop
 * (7177-7181) rewritten as 40 items per rAF + one fragment insert.
 *
 * The only implementation of a stored row: `sessions/transcript.ts`
 * ("load earlier") re-exports these, and the live turn calls
 * `addMsgActions` here too.
 */

import { effect } from "@preact/signals";
import { t } from "../../i18n/runtime";
import { currentId, feedback as feedbackSignal, project as currentProject } from "../../stores/session";
import { permCards, running, stepEls, stream as liveStream } from "../../stores/stream";
import { branchState } from "../../stores/timeline";
import { filesT } from "../artifacts/copy";
import { applyArtifactDeepLink, dockOpen } from "../artifacts/ui";
import { stripRefVersions } from "../autocomplete/mentions";
import { copyFailedText, copyText } from "../chrome/clipboard";
import {
  forkFromMessage,
  messageForkPending,
  setMessageForkRefresh,
  type ForkResult,
} from "../execution/branch";
import { branchT } from "../execution/copy";
import { scheduleWorkbenchRefresh } from "../notebook/kernel";
import { paintIcon } from "../icons/paths";
import { renderMd } from "../md/render";
import { publicText } from "../scrub/scrub";
import { api } from "../sessions/api";
import { hint, reportFailure } from "../sessions/chrome";
import { grow } from "../sessions/dom";
import { iconEl } from "../sessions/icon";
import { teamT } from "../chrome/team-copy";
import { teamUser } from "../chrome/team-identity";
import { historyT } from "./copy";
import { renderSentAttachments } from "./attachments";
import { renderMemoriesMark } from "./memories";
import { noteStoredMemoryStep, placeMemoryNoteLast, stepMemoryChange } from "./memoryNote";
import { followupView, reviewFollowupMarker } from "./reviewFollowup";
import { skillSuggestionChip } from "./skillSuggestion";
import { el, messagesHost } from "./dom";
import { continueMarker, failureMeta, isContinuePrompt } from "./failure";
import { EXAMPLE_PROJECT, mountExampleCard } from "./example";
import { rankByProfile, researchProfile, type Ranked } from "../onboarding/profile";
import { fieldStarters } from "../examples/copy";
import { mountDisciplineCard } from "../examples/disciplines";
import { embedArtifactFigures } from "./figures";
import { rememberCandidateIdentity, setMessageReviewBadge } from "./identity";
import { cancelFrame, scheduleFrame } from "./raf";
import { isPlanModeRequest, planModeRequestText, planSeed, planSeedMarker } from "./planPrompt";
import { isProgressLine, resayProgress } from "./progress";
import { cancelledIdentity, stoppedMarker } from "./stopped";
import { backgroundExecRecord, backgroundNoteRow } from "./backgroundNote";
import { continuationNoteRow, continuationRecord } from "./continuationNote";
import { cellCardOnScreen, chatCells, renderStoredCell, type StoredCell } from "./cellCard";
import { foldCellNote } from "./cellNote";
import { noteProse } from "./stepGroup";
import { dropEmptyProse, openTurnGroup, placeCardInTurn, turnTextKey, type TurnGroup } from "./turnGroup";
import { finishTurnProcess } from "./turnProcess";

export const INITIAL_RENDER_BATCH = 40;

export type HistoryItem = {
  t: number;
  seq: number;
  kind: "msg" | "step" | "perm" | "cell";
  v: unknown;
};

export type StoredMessage = {
  role?: string;
  content?: unknown;
  created_at?: unknown;
  message_id?: string;
  fork_checkpoint_id?: string | null;
  artifact_refs?: unknown;
  /** The pins the message was sent with (SYNC-5). */
  annotations?: unknown;
  /** The uploads the message was sent with (M-10): `{artifact_id, name}` each. */
  attachments?: unknown;
  /** The saved memories that turn's prompt carried (M-81). */
  memories?: unknown;
  /** G-103: this turn handed review findings back to the agent. */
  review_followup?: unknown;
  /** G-107: this answer's work looks reusable; offer "Save as a skill". */
  skill_suggestion?: unknown;
  failure?: { request_id?: unknown; code?: unknown; output_committed?: unknown } | null;
  cancelled?: { request_id?: unknown; execution_id?: unknown; reason?: unknown } | null;
  /** H-86: this row records a background job's end (`backgroundNote.ts`). */
  background_exec?: unknown;
  /** H-79: this session continues another (`continuationNote.ts`). */
  continuation?: unknown;
  review_status?: unknown;
  metadata?: { review_status?: unknown };
  [key: string]: unknown;
};

/** Exact cursor plus a message id. Capability is a separate, later signal. */
export function canForkFromMessage(m: {
  message_id?: unknown;
  fork_checkpoint_id?: unknown;
}): boolean {
  return (
    typeof m.message_id === "string" &&
    typeof m.fork_checkpoint_id === "string" &&
    m.fork_checkpoint_id !== ""
  );
}

/** `branchState.capabilities.fork_from_message` after sanitize. Strict true. */
export function forkFromMessageCapability(): boolean {
  const state = branchState.value as {
    capabilities?: { fork_from_message?: unknown };
  } | null;
  return !!state && !!state.capabilities && state.capabilities.fork_from_message === true;
}

type StepRenderer = (step: unknown, target?: ParentNode | null) => Node | null | void;

let renderStoredStepImpl: StepRenderer | null = null;
let renderStoredPermissionImpl: StepRenderer | null = null;
let framedRaf = 0;
let framedOnCancel: (() => void) | null = null;

/** F-11 assigns `renderStoredStep`. Until then steps in the interleaved list are skipped. */
export function setRenderStoredStepImpl(fn: StepRenderer | null): void {
  renderStoredStepImpl = fn;
}

/** F-11 assigns the approval-card renderer for stored decisions. */
export function setRenderStoredPermissionImpl(fn: StepRenderer | null): void {
  renderStoredPermissionImpl = fn;
}

export function nextBatchEnd(
  start: number,
  total: number,
  batch = INITIAL_RENDER_BATCH,
): number {
  return Math.min(start + batch, total);
}

function fbKey(text: string): string {
  let h = 0;
  const s = (text || "").slice(0, 400);
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return "m" + (h >>> 0).toString(36);
}

function feedbackBag(): Record<string, unknown> {
  const cur = feedbackSignal.value;
  if (cur && typeof cur === "object") return cur as Record<string, unknown>;
  const next = Object.create(null) as Record<string, unknown>;
  feedbackSignal.value = next;
  return next;
}

/**
 * Store a rating (and a 👎's optional reason) with the session. It is kept in
 * this daemon's database and nowhere else (M-72): the line says so instead of
 * a bare "Recorded".
 */
function sendFeedback(key: string, rating: string | null, reason?: string): void {
  if (!currentId.value) return;
  const bag = feedbackBag();
  if (rating) bag[key] = rating;
  else delete bag[key];
  api("/frames/" + currentId.value + "/feedback", {
    method: "POST",
    body: JSON.stringify(reason ? { key, rating, reason } : { key, rating }),
  }).catch(() => {});
  hint(
    historyT(
      reason
        ? "history.feedback.reasonSaved"
        : rating === "up"
          ? "history.feedback.up"
          : rating === "down"
            ? "history.feedback.down"
            : "history.feedback.cleared",
    ),
  );
}

/** After a 👎: what went wrong, if the user wants to say (M-72). */
function feedbackReasonBox(key: string, done: () => void): HTMLElement {
  const box = el("div", "msg-feedback");
  const label = el("label", "mf-label", historyT("history.feedback.reasonLabel"));
  const area = el("textarea", "mf-reason") as HTMLTextAreaElement;
  area.rows = 2;
  area.maxLength = 2000;
  area.placeholder = historyT("history.feedback.reasonPlaceholder");
  label.appendChild(area);
  box.appendChild(label);
  const save = el("button", "outline-btn", historyT("history.feedback.reasonSave")) as HTMLButtonElement;
  save.type = "button";
  save.onclick = () => {
    const reason = area.value.trim();
    if (reason) sendFeedback(key, "down", reason);
    done();
  };
  box.appendChild(save);
  box.appendChild(el("div", "mf-note", historyT("history.feedback.where")));
  return box;
}

/**
 * app.js:7809-7830. The one action row for a finished answer: the first
 * page, "load earlier" and the live turn all call this. The first page had
 * its own copy whose 👍/👎 had no handler and never showed a saved rating.
 */
export function addMsgActions(wrap: HTMLElement, text: string): void {
  if (!wrap || wrap.querySelector(".msg-actions")) return;
  const row = el("div", "msg-actions");
  const copy = el("button");
  (copy as HTMLButtonElement).type = "button";
  copy.title = t("msgAction.copy");
  paintIcon(copy, "copy");
  copy.onclick = async () => {
    // The check is shown only for a confirmed write: a try/catch cannot see
    // the async rejection, so a blocked or absent clipboard used to tick too.
    if (!(await copyText(text || ""))) {
      hint(copyFailedText(), true);
      return;
    }
    paintIcon(copy, "check");
    setTimeout(() => paintIcon(copy, "copy"), 1200);
  };
  // Keyed on the turn's words, not on how they were chunked: the live stream
  // and the stored rows of one turn must name the same rating. A rating saved
  // under the older raw-text key is still shown.
  const key = fbKey(turnTextKey(text));
  const cur = feedbackBag()[key] || feedbackBag()[fbKey(text)] || null;
  const tup = el("button", cur === "up" ? "on" : null);
  (tup as HTMLButtonElement).type = "button";
  tup.title = t("msgAction.thumbsUp");
  paintIcon(tup, "thumbs-up");
  const tdn = el("button", cur === "down" ? "on" : null);
  (tdn as HTMLButtonElement).type = "button";
  tdn.title = t("msgAction.thumbsDown");
  paintIcon(tdn, "thumbs-down");
  // SYNC-26: an icon button is named, and a rating says whether it is on.
  copy.setAttribute("aria-label", copy.title);
  tup.setAttribute("aria-label", tup.title);
  tdn.setAttribute("aria-label", tdn.title);
  const pressed = (): void => {
    tup.setAttribute("aria-pressed", String(tup.classList.contains("on")));
    tdn.setAttribute("aria-pressed", String(tdn.classList.contains("on")));
  };
  pressed();
  let reasonBox: HTMLElement | null = null;
  const closeReason = (): void => {
    reasonBox?.remove();
    reasonBox = null;
  };
  tup.onclick = () => {
    const on = !tup.classList.contains("on");
    tup.classList.toggle("on", on);
    tdn.classList.remove("on");
    pressed();
    closeReason();
    sendFeedback(key, on ? "up" : null);
  };
  tdn.onclick = () => {
    const on = !tdn.classList.contains("on");
    tdn.classList.toggle("on", on);
    tup.classList.remove("on");
    pressed();
    closeReason();
    sendFeedback(key, on ? "down" : null);
    if (on) {
      reasonBox = feedbackReasonBox(key, closeReason);
      row.parentNode?.insertBefore(reasonBox, row.nextSibling ?? null);
    }
  };
  // M-71 / SYNC-26: no "Edit" on an answer. It poured the turn's raw Markdown
  // into the composer, overwriting the draft, with nothing to say why.
  row.appendChild(copy);
  row.appendChild(tup);
  row.appendChild(tdn);
  wrap.appendChild(row);
}

/**
 * End a turn (`turnGroup.ts`): drop the prose blocks nothing was written to
 * and give the turn its one action row, whose Copy and rating cover all of
 * the turn's prose. A turn that said nothing (only cards) gets no row: there
 * is nothing to copy, and every such turn would share one rating.
 */
export function finishTurnGroup(wrap: HTMLElement, text: string): void {
  dropEmptyProse(wrap);
  // H-51: the memory line follows the answer, whatever came after it.
  placeMemoryNoteLast(wrap);
  (wrap as HTMLElement & { _messageText?: string })._messageText = text;
  if (turnTextKey(text)) addMsgActions(wrap, text);
}

function messageText(m: StoredMessage): string {
  if (Array.isArray(m.content)) {
    return m.content
      .map((b) => {
        if (b && typeof b === "object" && "text" in b) {
          return String((b as { text?: unknown }).text || "");
        }
        return "";
      })
      .join("");
  }
  return String(m.content || "");
}

function reviewStatusOf(m: StoredMessage): unknown {
  const review = m.review_status || (m.metadata && m.metadata.review_status);
  if (review && typeof review === "object" && review !== null && "status" in review) {
    return (review as { status?: unknown }).status || review;
  }
  return review;
}

/**
 * One subscription for every stored row, including rows still inside the
 * off-document fragment `loadHistory` paints before `replaceChildren`.
 * A per-node scan misses that fragment, so the flag lives on the document
 * element and the stylesheet shows `.msg-fork` only while it is `"on"`.
 */
function syncForkMessageVisibility(show: boolean): void {
  const doc = globalThis.document as { documentElement?: HTMLElement } | undefined;
  const root = doc && doc.documentElement;
  if (!root || !root.dataset) return;
  root.dataset.forkFromMessage = show ? "on" : "off";
}

let forkMessageVisibilityInstalled = false;

function installForkMessageVisibility(): void {
  if (forkMessageVisibilityInstalled) return;
  forkMessageVisibilityInstalled = true;
  effect(() => {
    syncForkMessageVisibility(forkFromMessageCapability());
  });
}

/**
 * Which fork owns the busy sentence in `#composer-hint`. Every session shows
 * the same sentence, so the text alone cannot tell a late settlement from
 * another session apart from this session's own pending fork.
 */
let busyHintOwner = "";

function clearBusyHint(owner: string, busy: string): void {
  if (busyHintOwner !== owner) return;
  busyHintOwner = "";
  const doc = globalThis.document as { getElementById?: (id: string) => HTMLElement | null } | undefined;
  if (!doc || typeof doc.getElementById !== "function") return;
  const host = doc.getElementById("composer-hint");
  if (host && (host.textContent || "").includes(busy)) hint();
}

function settleForkButton(
  button: HTMLButtonElement,
  frameId: string,
  owner: string,
  busy: string,
  label: string,
  result: ForkResult | null,
): void {
  if (currentId.value !== frameId) {
    clearBusyHint(owner, busy);
    return;
  }
  if (busyHintOwner === owner) busyHintOwner = "";
  if (result && result.ok === false && result.presentation.noCheckpoint) {
    // R1-UIA-12: said in the UI language; the server's English stays on the
    // Timeline's stored branch error, not on the button.
    button.textContent = branchT("branch.noCheckpointShort");
    button.title = branchT("branch.noCheckpoint");
    button.removeAttribute("aria-busy");
    return;
  }
  button.textContent = label;
  button.title = label;
  button.removeAttribute("aria-disabled");
  button.removeAttribute("aria-busy");
}

function forkMessageControl(messageId: string): HTMLElement {
  const row = el("div", "msg-fork");
  const button = el("button", "msg-fork-btn") as HTMLButtonElement;
  button.type = "button";
  const label = historyT("history.forkMessage.label");
  button.textContent = label;
  button.title = label;
  button.setAttribute("data-fork-message-id", messageId);
  button.dataset.forkMessageId = messageId;
  button.onclick = () => {
    if (button.getAttribute("aria-disabled") === "true") return;
    const frameId = currentId.value;
    if (typeof frameId !== "string" || !frameId) return;
    // A repaint while the POST is pending: the first button still owns it.
    if (messageForkPending(frameId, messageId)) return;
    const busy = historyT("history.forkMessage.busy");
    const owner = frameId + "\0" + messageId;
    // VIEW-2: the question as its bubble shows it names the branch and goes
    // back into the composer once the branch is open.
    const wrap = row.parentNode as HTMLElement | null;
    const shown = wrap && typeof wrap.querySelector === "function" ? wrap.querySelector(".bubble") : null;
    const question = String((shown && shown.textContent) || (wrap && wrap.dataset && wrap.dataset.sentText) || "");
    // Busy once the request really goes out: a switch asks its confirm first.
    const creating = () => {
      button.setAttribute("aria-disabled", "true");
      button.setAttribute("aria-busy", "true");
      button.textContent = busy;
      button.title = busy;
      hint(busy, false, true);
      busyHintOwner = owner;
    };
    return forkFromMessage(frameId, messageId, { question, onCreating: creating }).then(
      (result) => {
        settleForkButton(button, frameId, owner, busy, label, result);
        return result;
      },
      (error: unknown) => {
        settleForkButton(button, frameId, owner, busy, label, null);
        throw error;
      },
    );
  };
  row.appendChild(button);
  return row;
}

/** app.js:7234-7260. `target` is a fragment during framed paint. */
export function renderStored(
  m: StoredMessage,
  target?: ParentNode | null,
): HTMLElement | null {
  const text = messageText(m);
  if (!text.trim()) return null;
  const ended = m.role !== "user" ? backgroundExecRecord(m.background_exec) : null;
  if (ended) {
    const row = backgroundNoteRow(ended);
    row.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(row);
    return row;
  }
  const carried = m.role !== "user" ? continuationRecord(m.continuation) : null;
  if (carried) {
    const row = continuationNoteRow(carried);
    row.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(row);
    return row;
  }
  const stopped = m.role !== "user" ? cancelledIdentity(m.cancelled) : null;
  if (stopped) {
    // The stopped marker row renders as the marker the live stream showed.
    const marker = el("div", "msg assistant turn-stopped");
    marker.dataset.turnStatus = "cancelled";
    marker.appendChild(stoppedMarker(stopped));
    marker.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(marker);
    return marker;
  }
  const seed = m.role === "user" ? planSeed(text) : null;
  if (seed) {
    // A plan's execution seed is the server's instruction, not the user's message.
    const marker = el("div", "msg plan-seed");
    marker.appendChild(planSeedMarker(seed));
    marker.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(marker);
    return marker;
  }
  if (m.role === "user" && isContinuePrompt(text)) {
    // Continue's canned instruction is the platform's line, not the user's
    // words. Still a user row, so the live event finds and adopts it.
    const marker = el("div", "msg user continue-seed");
    rememberCandidateIdentity(marker, m);
    marker.appendChild(continueMarker());
    marker.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(marker);
    return marker;
  }
  const followup = m.role === "user" ? followupView(m.review_followup) : null;
  if (followup) {
    // G-103/H-10: the platform's hand-back of review findings, not the user's
    // words: the label and its findings, never the prompt. Still a user row,
    // so the live event finds and adopts it.
    const marker = el("div", "msg user review-followup");
    rememberCandidateIdentity(marker, m);
    marker.appendChild(reviewFollowupMarker(followup));
    marker.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
    (target || messagesHost())?.appendChild(marker);
    return marker;
  }
  const w = el("div", "msg " + (m.role === "user" ? "user" : "assistant"));
  rememberCandidateIdentity(w, m);
  (w as HTMLElement & { _messageText?: string })._messageText = text;
  if (m.role === "user") {
    const b = el("div", "bubble");
    // A text-form `@name#v-<id>` reads as `@name`; the chip below names the
    // version (ART-16). Rows stored before SYNC-5 also hide the product's
    // annotation instructions. The stored row is unchanged.
    b.textContent = stripProjectRefSyntax(stripRefVersions(userBubbleText(planModeRequestText(text))));
    w.appendChild(b);
    renderMessageRefChips(w, m.artifact_refs);
    renderProjectRefChips(w, text);
    renderSentAttachments(w, m.attachments);
    renderAnnotationChip(w, m.annotations);
    renderMemoriesMark(w, m.memories);
    if (canForkFromMessage(m) && typeof m.message_id === "string") {
      w.appendChild(forkMessageControl(m.message_id));
    }
  } else {
    const md = el("div", "md");
    // Decision 30: a server progress row in the UI language; the stored row
    // (`_messageText`, Copy) is unchanged.
    md.innerHTML = renderMd(resayProgress(text));
    embedArtifactFigures(md);
    w.appendChild(md);
    const suggestion = skillSuggestionChip(m.skill_suggestion);
    if (suggestion) w.appendChild(suggestion);
    if (m.failure && m.failure.request_id) w.appendChild(failureMeta(m.failure));
    const review = m.review_status || (m.metadata && m.metadata.review_status);
    const reviewStatus = reviewStatusOf(m);
    if (reviewStatus) {
      const truth =
        review && typeof review === "object" && review !== null && "user_truth" in review
          ? (review as { user_truth?: unknown }).user_truth
          : undefined;
      setMessageReviewBadge(w, String(reviewStatus), truth);
      if (String(reviewStatus) !== "candidate" && w.dataset) {
        w.dataset.candidateResolved = "true";
      }
    }
  }
  w.dataset.ts = String(new Date(String(m.created_at || "")).getTime() || 0);
  (target || messagesHost())?.appendChild(w);
  if (m.role !== "user") addMsgActions(w, text);
  return w;
}

/**
 * `@project:<path>`: a file in the session's project folder, as the `@` menu
 * writes it (`autocomplete/composer.ts`; the server reads the same token,
 * `server/artifact_refs.py` `PROJECT_REF`). The prefix is reference syntax,
 * not the user's words.
 */
const PROJECT_REF = /(^|\s)@project:([^\s，。、；：！？（）【】「」]+)/g;
const PROJECT_REF_TRAILING = /[，。、；：！？,.;:!?)）\]】"']+$/;

/** The distinct project-folder paths a message names. */
export function projectRefs(text: string): string[] {
  const paths: string[] = [];
  for (const match of String(text || "").matchAll(PROJECT_REF)) {
    const path = (match[2] || "").replace(PROJECT_REF_TRAILING, "");
    if (path && !path.split("/").includes("..") && !paths.includes(path)) paths.push(path);
  }
  return paths;
}

/** A user bubble's text with `@project:<path>` read as `@<path>`. */
export function stripProjectRefSyntax(text: string): string {
  return String(text || "").replace(PROJECT_REF, "$1@$2");
}

/** The project-folder files a user message names, as chips under its bubble. */
export function renderProjectRefChips(host: HTMLElement, text: string): void {
  const paths = projectRefs(text);
  if (!paths.length) return;
  let row = host.querySelector(":scope > .msg-refs") as HTMLElement | null;
  if (!row) {
    row = el("div", "msg-refs");
    host.appendChild(row);
  }
  for (const path of paths.slice(0, 8)) {
    const chip = el("span", "msg-ref-chip project");
    chip.appendChild(iconEl("folder", 11));
    chip.appendChild(el("span", null, publicText(path.split("/").pop() || path, 60)));
    chip.title = historyT("history.projectRef", path);
    row.appendChild(chip);
  }
}

/**
 * app.js:7766-7787. The @-refs a user message pinned, as chips under its bubble.
 *
 * NV-02: a chip opens the version the message recorded, by its own
 * `artifact_id` + `version_id`. It used to look the file up in this session's
 * list and open that row, i.e. whatever the head was now, and a file from
 * another session was not in the list at all. The server decides what the
 * reader may see; `source_session` is provenance only (a copied-in file's
 * recorded ids are the local copy's). A ref with no recorded version says so
 * rather than opening the head.
 */
export function renderMessageRefChips(host: HTMLElement, refs: unknown): void {
  if (!Array.isArray(refs) || !refs.length) return;
  const row = el("div", "msg-refs");
  refs.slice(0, 8).forEach((raw) => {
    const r = raw as Record<string, unknown>;
    const name = String((r && r.display_name) || "");
    if (!name) return;
    const chip = el("span", "msg-ref-chip");
    chip.appendChild(iconEl("file-text", 11));
    chip.appendChild(el("span", null, publicText(name, 60)));
    const artifactId = typeof r.artifact_id === "string" ? r.artifact_id : "";
    const versionId = typeof r.version_id === "string" ? r.version_id : "";
    const parts = [versionId || filesT("files.version.unrecorded")];
    if (r.sha256) parts.push("sha256:" + String(r.sha256).slice(0, 12));
    if (r.materialized_target) parts.push("↗ " + String(r.source_session || "").slice(0, 12));
    chip.title = parts.filter(Boolean).join(" · ");
    if (artifactId) {
      chip.classList.add("clickable");
      chip.onclick = () => {
        if (!versionId) {
          hint(filesT("files.version.unrecorded"));
          return;
        }
        dockOpen();
        void applyArtifactDeepLink({ artifactId, versionId }).catch(reportFailure);
      };
    }
    row.appendChild(chip);
  });
  if (row.children.length) host.appendChild(row);
}

/** app.js:7263-7274. The earlier-control stays pinned to the top. */
export function insertMessageByTime(
  node: HTMLElement | null,
  host: ParentNode | null = messagesHost(),
): void {
  if (!host || !node) return;
  const ts = Number(node.dataset.ts || 0);
  const kids = (host as ParentNode & { children: HTMLCollection }).children;
  if (!kids) {
    host.appendChild(node);
    return;
  }
  for (let i = 0; i < kids.length; i++) {
    const kid = kids[i] as HTMLElement;
    if (kid.id === "msgs-earlier") continue;
    const kidTs = Number(kid.dataset && kid.dataset.ts);
    if (Number.isFinite(kidTs) && kidTs > ts) {
      host.insertBefore(node, kid);
      return;
    }
  }
  host.appendChild(node);
}

function appendBatch(host: ParentNode, nodes: Node[]): void {
  if (typeof document !== "undefined" && document.createDocumentFragment) {
    const frag = document.createDocumentFragment();
    for (const node of nodes) frag.appendChild(node);
    host.appendChild(frag);
    return;
  }
  for (const node of nodes) host.appendChild(node);
}

export type HistoryTurns = {
  /** Render one stored item; `target` receives the top-level nodes only. */
  add(item: HistoryItem, target: ParentNode): void;
  /** `open`: the last turn is still running, so it is left unfinished. */
  end(open?: boolean): void;
};

/**
 * Stored rows assembled into turns, the way the live stream shows them
 * (`turnGroup.ts`): a user row is its own node, and everything the assistant
 * did until the next one -- narration rows, steps, approvals -- is one
 * `.msg.assistant` with one action row. A reload used to render each stored
 * narration paragraph as a message with its own Copy and rating, the cards
 * as its siblings.
 */
export function historyTurns(): HistoryTurns {
  let group: TurnGroup | null = null;
  /** Narration rows since the last card: one prose block, as live shows them. */
  let run: string[] = [];
  let runRaw: string[] = [];
  let prose: string[] = [];
  let failure: StoredMessage["failure"] = null;
  let review: { status: string; truth: unknown } | null = null;
  /** G-107: the turn's answer looked reusable; the chip closes the turn. */
  let suggestion: unknown = null;
  /** G-54: when the turn's question was asked (0: on an earlier page) and its latest row. */
  let askedAt = 0;
  let lastAt = 0;
  /** G-54: a plan-mode question's turn ends on a plan to review; a stopped one is open too. */
  let planTurn = false;
  let stoppedTurn = false;

  const flush = (): void => {
    if (!group || !run.length) return;
    group.md.innerHTML = renderMd(run.join("\n\n"));
    embedArtifactFigures(group.md);
    // G-54: marked row by row, as stored (the shown words may differ from
    // the server's: 产物), as the live stream marks it chunk by chunk.
    const md = group.md;
    runRaw.forEach((row) => noteProse(md, row));
    run = [];
    runRaw = [];
  };
  /** The turn in progress, handed to `target` when its first card or prose arrives. */
  const turn = (target: ParentNode, ts: number): TurnGroup => {
    if (!group) {
      group = openTurnGroup();
      group.wrap.dataset.ts = String(ts || 0);
      target.appendChild(group.wrap);
    }
    return group;
  };
  const end = (open = false): void => {
    if (!group) return;
    flush();
    const wrap = group.wrap;
    if (failure && failure.request_id) wrap.appendChild(failureMeta(failure));
    if (review) {
      setMessageReviewBadge(wrap, review.status, review.truth);
      if (review.status !== "candidate") wrap.dataset.candidateResolved = "true";
    }
    const chip = open ? null : skillSuggestionChip(suggestion);
    if (chip) wrap.appendChild(chip);
    // A running turn's stored cards wait for its replay, which takes each one
    // into the live turn (`adoptIntoLiveStream`); it has no action row yet.
    if (open) dropEmptyProse(wrap);
    else {
      finishTurnGroup(wrap, prose.join("\n\n"));
      // G-54: a turn that ran to its answer is drawn with its process closed.
      finishTurnProcess(wrap, {
        closable: !(failure && failure.request_id) && !stoppedTurn && !planTurn,
        ms: askedAt > 0 && lastAt >= askedAt ? lastAt - askedAt : null,
      });
    }
    group = null;
    prose = [];
    failure = null;
    review = null;
    suggestion = null;
    stoppedTurn = false;
  };
  /** A card renderer appends to its target: here, at the turn's current position. */
  const cardSink = (target: ParentNode, ts: number): ParentNode =>
    ({
      // The turn a card would join: a plan update repaints that turn's plan
      // card instead of appending another (`send/step.ts`).
      turn: group ? group.wrap : null,
      // H-25: words written since the turn's last card, not painted yet: a
      // Saving step after them is not that card's Cell's (`send/step.ts`).
      proseAfter: run.length > 0,
      appendChild(node: Node): Node {
        const g = turn(target, ts);
        flush();
        placeCardInTurn(g, node as HTMLElement);
        return node;
      },
    }) as unknown as ParentNode;

  const add = (item: HistoryItem, target: ParentNode): void => {
    const latest = (): void => {
      if (group && Number.isFinite(item.t) && item.t > lastAt) lastAt = item.t;
    };
    if (item.kind === "cell") {
      renderStoredCell(item.v as StoredCell, cardSink(target, item.t));
      latest();
      return;
    }
    // H-51: a memory change is a line under the turn's answer, not a card.
    if (item.kind === "step" && stepMemoryChange(item.v)) {
      noteStoredMemoryStep(turn(target, item.t).wrap, item.v);
      return;
    }
    if (item.kind !== "msg") {
      const render = item.kind === "perm" ? renderStoredPermissionImpl : renderStoredStepImpl;
      const card = render ? render(item.v, cardSink(target, item.t)) : null;
      // A review follows the answer, minutes later when it is run on demand:
      // its time is not part of how long the turn's work took.
      if (!(item.kind === "step" && (item.v as { kind?: unknown } | null)?.kind === "review")) latest();
      // As live: a step after a Cell's card makes that card its quieter head
      // (`send/step.ts` `demoteToolCard`); a Saving step merged into the
      // Cell's own row does not (H-25).
      const merged = !!(card as Element | null)?.parentElement?.classList.contains("a-saved");
      if (item.kind === "step" && group && !merged) {
        const cells = group.wrap.querySelectorAll(":scope > .activity");
        cells[cells.length - 1]?.classList.add("has-steps");
      }
      return;
    }
    const m = item.v as StoredMessage;
    const text = messageText(m);
    if (!text.trim()) return;
    // H-86: a background job's end is a note where it happened, not prose of
    // the turn it lands in, and not part of how long that turn took.
    const ended = m.role !== "user" ? backgroundExecRecord(m.background_exec) : null;
    if (ended) {
      // R1-UIA-9: with a prose block of its own after it, as live places it,
      // so the words the model wrote after the job ended read below the note.
      if (group) {
        flush();
        placeCardInTurn(group, backgroundNoteRow(ended));
      } else target.appendChild(backgroundNoteRow(ended));
      return;
    }
    // H-79: a continued session's link back is a note, not an answer.
    const carried = m.role !== "user" ? continuationRecord(m.continuation) : null;
    if (carried) {
      flush();
      (group ? group.wrap : target).appendChild(continuationNoteRow(carried));
      return;
    }
    if (m.role === "user") {
      end();
      renderStored(m, target);
      askedAt = Number.isFinite(item.t) ? item.t : 0;
      lastAt = 0;
      planTurn = isPlanModeRequest(text);
      return;
    }
    const g = turn(target, item.t);
    latest();
    if (m.skill_suggestion) suggestion = m.skill_suggestion;
    const stopped = cancelledIdentity(m.cancelled);
    if (stopped) {
      // As the live stream ends a stopped turn: the marker closes its container.
      flush();
      g.wrap.classList.add("turn-stopped");
      g.wrap.dataset.turnStatus = "cancelled";
      g.wrap.appendChild(stoppedMarker(stopped));
      stoppedTurn = true;
      end();
      return;
    }
    const status = reviewStatusOf(m);
    // A reviewed answer is the row a later `candidate_resolved` names.
    if (status) delete g.wrap.dataset.messageId;
    rememberCandidateIdentity(g.wrap, m);
    if (status) {
      const raw = m.review_status || (m.metadata && m.metadata.review_status);
      const truth =
        raw && typeof raw === "object" && "user_truth" in raw
          ? (raw as { user_truth?: unknown }).user_truth
          : undefined;
      review = { status: String(status), truth };
    }
    if (m.failure && m.failure.request_id) failure = m.failure;
    // G-57: a finished cell's note right after its card goes on the card, as
    // the live stream folds it; Copy and the rating still read the row.
    if (!run.length && foldCellNote(g.wrap, text)) {
      prose.push(text);
      return;
    }
    // G-54: the model's words after rows of the server's progress lines start
    // a block of their own, as the live stream starts one.
    if (run.length && runRaw.every(isProgressLine) && !isProgressLine(text)) {
      flush();
      g.md = el("div", "md");
      g.wrap.appendChild(g.md);
    }
    // Decision 30: shown in the UI language; the rating key and Copy read the
    // stored row, so they do not change with the language.
    run.push(resayProgress(text));
    runRaw.push(text);
    prose.push(text);
  };
  return { add, end };
}

/**
 * The prose key a reload gives the newest turn of `rows` (oldest first), as
 * `historyTurns` assembles it: the assistant rows after the last user row, up
 * to a stopped marker that closes it. Null when the page does not reach that
 * turn's question (its start is on an earlier page).
 */
export function lastStoredTurnKey(rows: StoredMessage[]): string | null {
  const prose: string[] = [];
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    const m = rows[i] as StoredMessage;
    const text = messageText(m);
    if (!text.trim()) continue;
    if (m.role === "user") return turnTextKey(prose.join("\n\n"));
    if (backgroundExecRecord(m.background_exec)) continue;
    if (continuationRecord(m.continuation)) continue;
    // A stopped marker ends its turn: rows after it are a turn of their own.
    if (cancelledIdentity(m.cancelled)) {
      if (prose.length) return turnTextKey(prose.join("\n\n"));
      continue;
    }
    prose.unshift(text);
  }
  return null;
}

/**
 * A Notebook REPL cell's persisted step (`input.origin === "notebook"`). The
 * live chat never showed it -- a manual cell is not an agent turn -- so the
 * reopened transcript leaves it out too, rather than showing it alone above
 * the empty-session welcome.
 */
export function chatStep(row: Record<string, unknown>): boolean {
  const input = row.input;
  return !(input && typeof input === "object" && (input as { origin?: unknown }).origin === "notebook");
}

function historyNode(node: Element): boolean {
  return ["msg", "step", "perm-card"].some((name) => node.classList.contains(name));
}

/**
 * "Load earlier". Everything above the first user row on screen is the tail
 * of a turn whose beginning was not loaded, with every older step and
 * approval; the older page's rows belong among those, in time order. So that
 * region is rebuilt, as turns, from the rows it now has; nothing from the
 * first user row down is touched (the live turn, open cards, expanded steps).
 */
export function prependHistory(
  host: HTMLElement,
  older: StoredMessage[],
  held: {
    messages: StoredMessage[];
    steps: Array<Record<string, unknown>>;
    approvals?: Array<Record<string, unknown>>;
    cells?: StoredCell[];
  },
): void {
  const live = (liveStream.value as { wrap?: HTMLElement } | null)?.wrap || null;
  const kids = Array.from(host.children) as HTMLElement[];
  const userRow = (node: HTMLElement): boolean =>
    node.classList.contains("msg") && (node.classList.contains("user") || node.classList.contains("plan-seed"));
  const cut = kids.findIndex((node) => userRow(node) || node === live);
  const boundary = cut < 0 ? null : (kids[cut] as HTMLElement);
  const head = (cut < 0 ? kids : kids.slice(0, cut)).filter(historyNode);
  const lastHead = head[head.length - 1];
  const anchor = boundary || (lastHead ? lastHead.nextSibling : null);
  // The same rows, in the same order, the first page was painted from.
  const firstUser = held.messages.find((m) => m.role === "user" && messageText(m).trim());
  const inLive = (item: HistoryItem): boolean => {
    if (!live || item.kind === "msg") return false;
    if (item.kind === "cell") {
      const card = cellCardOnScreen((item.v as StoredCell).producing_cell_id);
      return !!card && live.contains(card);
    }
    const row = item.v as { step_id?: unknown; decision_id?: unknown };
    const registry = (item.kind === "perm" ? permCards.value : stepEls.value) as Record<string, { card?: Node } | undefined>;
    const card = registry[String(item.kind === "perm" ? row.decision_id : row.step_id)]?.card;
    return !!card && live.contains(card);
  };
  const items: HistoryItem[] = [];
  for (const item of interleaveHistory(
    [...older, ...held.messages],
    held.steps.filter(chatStep),
    held.approvals,
    held.cells,
  )) {
    if (firstUser && item.v === firstUser) break;
    if (!inLive(item)) items.push(item);
  }
  head.forEach((node) => node.remove());
  const stage = document.createDocumentFragment();
  const turns = historyTurns();
  items.forEach((item) => turns.add(item, stage));
  // With no user row below it, this region ends in the turn still running.
  turns.end(!!running.value && !(boundary && userRow(boundary)));
  host.insertBefore(stage, anchor);
}

/**
 * Paint `items` in rAF batches of 30-50 (40). Each batch is one fragment
 * insert so the 300-row openConversation loop no longer blocks a frame.
 */
export function scheduleFramedRender(
  items: HistoryItem[],
  opts: {
    host?: ParentNode | null;
    stillCurrent?: () => boolean;
    onDone?: () => void;
    onCancel?: () => void;
    onError?: (error: unknown) => void;
    batch?: number;
    onBatch?: () => void;
    /** Runs every paint step (a caller that swaps registries around it). */
    around?: (paint: () => void) => void;
    /** The session is running: its last turn is not finished by this paint. */
    openTail?: boolean;
  } = {},
): void {
  cancelFramedRender();
  framedOnCancel = opts.onCancel || null;
  const host = opts.host || messagesHost();
  if (!host) {
    framedOnCancel = null;
    if (opts.onDone) opts.onDone();
    return;
  }
  const batch = opts.batch ?? INITIAL_RENDER_BATCH;
  let i = 0;
  // One grouping for the whole paint: a turn spans batches.
  const turns = historyTurns();
  const paint = opts.around || ((step: () => void) => step());
  const tick = (): void => {
    framedRaf = 0;
    if (opts.stillCurrent && !opts.stillCurrent()) {
      const onCancel = framedOnCancel;
      framedOnCancel = null;
      if (onCancel) onCancel();
      return;
    }
    const nodes: Node[] = [];
    const end = nextBatchEnd(i, items.length, batch);
    const sink = {
      appendChild(node: Node): Node {
        nodes.push(node);
        return node;
      },
    } as unknown as ParentNode;
    try {
      for (; i < end; i++) {
        const item = items[i];
        if (!item) continue;
        paint(() => turns.add(item, sink));
      }
      if (i >= items.length) paint(() => turns.end(!!opts.openTail));
    } catch (error) {
      framedOnCancel = null;
      if (opts.onError) opts.onError(error);
      else throw error;
      return;
    }
    if (nodes.length) appendBatch(host, nodes);
    if (opts.onBatch) opts.onBatch();
    if (i < items.length) {
      framedRaf = scheduleFrame(tick);
    } else {
      framedOnCancel = null;
      if (opts.onDone) opts.onDone();
    }
  };
  framedRaf = scheduleFrame(tick);
}

export function cancelFramedRender(): void {
  cancelFrame(framedRaf);
  framedRaf = 0;
  const onCancel = framedOnCancel;
  framedOnCancel = null;
  if (onCancel) onCancel();
}

/**
 * The empty session's starter prompts, tagged with the fields and data they
 * suit (G-30) so `rankByProfile` can put the researcher's first.
 */
export function starterPrompts(): Array<{ title: string; prompt: string } & Ranked> {
  return [
    ...generalStarters(),
    // G-29: one per field, behind the general ones until a profile says otherwise.
    ...fieldStarters(),
  ];
}

/** How many starter chips the empty session shows. */
export const STARTERS_SHOWN = 6;

function generalStarters(): Array<{ title: string; prompt: string } & Ranked> {
  return [
    // SET-4: worded without the internal tool name (messages/copy.ts).
    { title: t("starter.litReview.title"), prompt: historyT("starter.litReview.prompt"), data: ["text"] },
    { title: t("starter.dataAnalysis.title"), prompt: t("starter.dataAnalysis.prompt"), data: ["tables", "survey", "time_series"] },
    { title: t("starter.proteinModel.title"), prompt: t("starter.proteinModel.prompt"), fields: ["biology"], data: ["structures", "sequences"] },
    { title: t("starter.phylo.title"), prompt: t("starter.phylo.prompt"), fields: ["biology"], data: ["sequences"] },
  ];
}

/** app.js:7226-7232. Starter chips use existing i18n keys (no new keys). */
export function renderEmptySession(host: ParentNode | null = messagesHost()): void {
  if (!host) return;
  // M-66: a read-only imported copy (its banner is up) is not a place to
  // "Start a new analysis": the starters filled a composer that cannot send.
  if (typeof document !== "undefined" && document.getElementById("imported-banner")) {
    const note = el("div", "empty-session readonly-copy");
    note.appendChild(el("div", "es-title", historyT("history.importedEmpty.title")));
    note.appendChild(el("div", "es-sub", historyT("history.importedEmpty.sub")));
    host.appendChild(note);
    return;
  }
  const wrap = el("div", "empty-session");
  wrap.appendChild(el("div", "es-title", t("empty.title")));
  wrap.appendChild(el("div", "es-sub", t("empty.sub")));
  // ONB-4: 示例项目's empty session offers the example until it has been run.
  if (currentProject.value === EXAMPLE_PROJECT) {
    const slot = el("div", "es-example-slot");
    wrap.appendChild(slot);
    mountExampleCard(slot);
    // G-29: the examples from other fields.
    const fields = el("div", "es-example-slot");
    wrap.appendChild(fields);
    mountDisciplineCard(fields);
  }
  const chips = el("div", "es-chips");
  // G-30: the ones for the researcher's field and data first; G-29: six of
  // the general and per-field starters.
  const starters = rankByProfile(starterPrompts(), researchProfile.value).slice(0, STARTERS_SHOWN);
  for (const s of starters) {
    const chip = el("button", "es-chip");
    (chip as HTMLButtonElement).type = "button";
    chip.appendChild(el("div", "es-chip-t", s.title));
    chip.appendChild(el("div", "es-chip-p", s.prompt));
    chip.onclick = () => {
      const c = document.getElementById("composer") as HTMLTextAreaElement | null;
      if (!c) return;
      c.value = s.prompt;
      // Imported: no lane assigns a window `grow`, so the filled composer
      // never grew to fit the starter prompt.
      grow();
      c.focus();
    };
    chips.appendChild(chip);
  }
  wrap.appendChild(chips);
  host.appendChild(wrap);
}

/**
 * A link to a session that does not exist (or that this login may not see).
 * The workbench used to open as if it did -- an empty transcript, a usable
 * composer, and "Invalid running state" in the history banner -- with no way
 * back but the browser's.
 */
export function renderMissingSession(
  host: ParentNode | null,
  back: { project?: (() => void) | null; home: () => void },
): void {
  if (!host) return;
  const wrap = el("div", "empty-session missing-session");
  wrap.setAttribute("role", "alert");
  wrap.appendChild(el("div", "es-title", historyT("history.missing.title")));
  // In team mode the usual reason is a session its owner keeps private, or a
  // project this login is not in: the API answers 404 either way (TEAM-26).
  wrap.appendChild(el("div", "es-sub", teamUser.value ? teamT("team.missing.sub") : historyT("history.missing.sub")));
  const actions = el("div", "missing-actions");
  const button = (label: string, onClick: () => void): void => {
    const b = el("button", "outline-btn", label) as HTMLButtonElement;
    b.type = "button";
    b.onclick = onClick;
    actions.appendChild(b);
  };
  if (back.project) button(historyT("history.missing.project"), back.project);
  button(historyT("history.missing.home"), back.home);
  wrap.appendChild(actions);
  host.appendChild(wrap);
}

export function interleaveHistory(
  msgs: StoredMessage[],
  steps: Array<{ created_at?: number; seq?: number; [key: string]: unknown }>,
  approvals: Array<{ created_at?: unknown; [key: string]: unknown }> = [],
  cells: StoredCell[] = [],
): HistoryItem[] {
  const items: HistoryItem[] = [];
  // A Cell's card appears when it starts: before the steps it makes (a tie
  // with one of them goes to the Cell) and after the prose that announced it.
  for (const cell of chatCells(cells)) {
    items.push({ t: Number(cell.started_at), seq: -1, kind: "cell", v: cell });
  }
  for (const mm of msgs) {
    items.push({
      t: new Date(String(mm.created_at || "")).getTime() || 0,
      seq: 1e15,
      kind: "msg",
      v: mm,
    });
  }
  for (const s of steps) {
    items.push({
      t: Number(s.created_at || 0),
      seq: Number(s.seq || 0),
      kind: "step",
      v: s,
    });
  }
  // An approval is asked while the step that needs it is already on screen,
  // so on a millisecond tie it follows the step and precedes the prose.
  for (const a of approvals) {
    items.push({
      t: new Date(String(a.created_at || "")).getTime() || 0,
      seq: 5e14,
      kind: "perm",
      v: a,
    });
  }
  items.sort((a, b) => a.t - b.t || a.seq - b.seq);
  return items;
}

/**
 * A `user_message` event: the request a turn starts from, whichever tab sent
 * it. The sending tab adopts its own optimistic bubble (matched by the
 * `X-Request-Id` it sent, or the execution the 202 named); a transcript that
 * already shows the stored row (a reload's REST read, a replay) keeps it and
 * gets null back; any other tab shows the question it would otherwise never
 * have seen.
 */
export function showLiveUserMessage(
  m: Record<string, unknown>,
  host: ParentNode | null = messagesHost(),
): HTMLElement | null {
  if (!host) return null;
  const id = typeof m.message_id === "string" ? m.message_id : "";
  const requestId = typeof m.request_id === "string" ? m.request_id : "";
  const executionId = typeof m.execution_id === "string" ? m.execution_id : "";
  const rows = Array.from(
    (host as ParentNode & { querySelectorAll?: (s: string) => ArrayLike<Element> })
      .querySelectorAll?.(":scope > .msg.user") || [],
  ) as HTMLElement[];
  // Already on screen: nothing changes, and the caller is told so (null).
  if (id && rows.some((row) => row.dataset.messageId === id)) return null;
  const own = rows.find((row) =>
    !row.dataset.messageId &&
    ((requestId && row.dataset.requestId === requestId) ||
      (executionId && row.dataset.executionId === executionId)));
  const fork = typeof m.fork_checkpoint_id === "string" ? m.fork_checkpoint_id : null;
  if (own && own.dataset.queuePreview) {
    // Drawn from the queue's 160-character preview (timeline/queue.ts): its
    // turn started, so the whole message takes its place, as a reload shows it.
    const full = renderStored(
      {
        role: "user",
        content: m.content,
        created_at: m.created_at,
        message_id: id || undefined,
        fork_checkpoint_id: fork,
        artifact_refs: m.artifact_refs,
        annotations: m.annotations,
        review_followup: m.review_followup,
      },
      host,
    );
    if (full && own.parentNode) {
      // Still the bubble of that execution, for "now running your queued message".
      if (executionId) full.dataset.executionId = executionId;
      own.parentNode.insertBefore(full, own);
      own.remove();
    }
    return full;
  }
  if (own) {
    // Its turn started, so it was not dropped either (a late queue event can say so).
    own.classList.remove("cancelled");
    if (id) own.dataset.messageId = id;
    // Its turn is running now; it is no longer waiting in the queue.
    own.classList.remove("queued");
    // M-81: which saved memories this turn's prompt carried, as a reload shows.
    renderMemoriesMark(own, m.memories);
    // SYNC-5: the branch point a reload shows under the question, live too.
    if (canForkFromMessage({ message_id: id, fork_checkpoint_id: fork }) && !own.querySelector(".msg-fork")) {
      own.appendChild(forkMessageControl(id));
    }
    return own;
  }
  (host as ParentNode).querySelector?.(":scope > .empty-session")?.remove();
  return renderStored(
    {
      role: "user",
      content: m.content,
      created_at: m.created_at,
      message_id: id || undefined,
      fork_checkpoint_id: fork,
      artifact_refs: m.artifact_refs,
      annotations: m.annotations,
      attachments: m.attachments,
      memories: m.memories,
      review_followup: m.review_followup,
    },
    host,
  );
}

/**
 * Rows stored before SYNC-5 carry the product's annotation instructions after
 * the user's words ("【图像标注反馈】…"); the bubble shows only the user's part.
 */
const INJECTED_ANNOTATION_BLOCK = /(?:^|\n\n)【(?:图像|Workbench )标注反馈】[\s\S]*$/;

export function userBubbleText(text: string): string {
  const own = text.replace(INJECTED_ANNOTATION_BLOCK, "").trim();
  return own || (INJECTED_ANNOTATION_BLOCK.test(text) ? t("send.imageAnnotationFallback") : text);
}

/** The pins a stored user message was sent with: the chip the live bubble shows. */
function renderAnnotationChip(w: HTMLElement, raw: unknown): void {
  if (!Array.isArray(raw) || !raw.length) return;
  const box = el("div", "annot-attach");
  box.appendChild(iconEl("message-square", 13));
  box.appendChild(el("span", "annot-attach-t", t("annot.attachCount", raw.length)));
  const list = el("div", "annot-attach-list");
  for (const item of raw) {
    const an = (item || {}) as { number?: unknown; artifact_name?: unknown; body?: unknown };
    const row = el("div", "annot-attach-row");
    row.appendChild(el("span", "annot-attach-pin", an.number == null ? "" : String(an.number)));
    row.appendChild(el("span", "annot-attach-file", String(an.artifact_name || "artifact")));
    row.appendChild(el("span", "annot-attach-body", "· " + String(an.body || "")));
    list.appendChild(row);
  }
  box.appendChild(list);
  w.appendChild(box);
}

setMessageForkRefresh(() => {
  scheduleWorkbenchRefresh();
});

installForkMessageVisibility();
