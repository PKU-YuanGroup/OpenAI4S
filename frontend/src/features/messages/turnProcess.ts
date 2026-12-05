/**
 * G-54 (follow-up): a finished turn's process sits under one disclosure.
 *
 * The first version (`stepGroup.ts`) folds three or more ADJACENT cards. In a
 * real session the model writes a short sentence before nearly every card, so
 * cards were never adjacent and nothing folded: a finished 18-cell turn still
 * read as 59 alternating blocks of prose and cards. The unit is now the turn's
 * process: everything before its final answer -- the model's interim prose,
 * the server's progress lines, step and cell cards, approvals -- sits under
 * one row that says what happened ("Worked through 26 steps: ran 18 cells,
 * looked at 7 files · 1 failed · 13 min"). The final answer, its files and
 * figures, and what follows it (a review card, the action row) stay in view.
 *
 * The row is a real disclosure (a `<button>` with `aria-expanded` and
 * `aria-controls`). Nothing is moved: the row is the turn's first child and
 * the process members are hidden in place, so everything that finds a card in
 * its turn (a replay adopting it, a plan card repainted, a cell's note, VE's
 * adjacent-card groups) still finds it there. Where the browser supports
 * `hidden="until-found"`, a hidden member stays searchable: find-in-page opens
 * the process at the match.
 *
 * Open or closed: while the turn runs the process is open (the live tail, the
 * running card and its output are the turn's news); a running card, an open
 * approval and an open question are never hidden. When the turn ends with a
 * final answer it closes, unless the reader opened or closed it themselves or
 * had scrolled up while it ran. A turn that ends without one -- stopped,
 * failed, a plan waiting for review -- stays open. A reopened session, a
 * branch switch and a language repaint draw a finished turn closed.
 */

import "./turnProcess.css";
import { planPending, planReady, planStatus } from "../../stores/stream";
import { _messagesFollow } from "../../stores/ui";
import { paintIcon } from "../icons/paths";
import { historyT } from "./copy";
import { isSaid, pairNarration } from "./narration";
import { groupSummary, regroupTurn, stepKind, type CardStatus } from "./stepGroup";

const HEAD = "turn-process-head";
const HIDDEN = "tp-hidden";
const FINDABLE = "tp-findable";
const MEMBER = "tp-member";

/** What the process needs to know about one child of a turn. */
export type ProcessItem =
  | {
      type: "card";
      kind: string;
      status: CardStatus;
      /** Counted in the row's summary (a plan, a review, a question or an approval is not a step of work). */
      counted: boolean;
      /** May follow the final answer (the Reviewer runs after it). */
      trail: boolean;
      /** Never hidden: running, or waiting for the user. */
      keep: boolean;
    }
  /** A prose block of the model's own words (or the completion). */
  | { type: "prose" }
  /** A prose block of the server's progress lines only. */
  | { type: "progress" }
  /** A prose block with nothing in it. */
  | { type: "empty" }
  /** An adjacent-card group's row (`stepGroup.ts`): it goes with its cards. */
  | { type: "head" }
  /** The action row, a failure line, the stopped marker, a chip, a badge: never part of the process. */
  | { type: "chrome" };

/** `answer`: the final answer's index, or null. `end`: the process is `items[0..end)`. */
export type ProcessSpan = { answer: number | null; end: number };

/**
 * Where the process ends. The final answer is the last block of the model's
 * own words, after every card but a trailing review; a turn that ended on a
 * card, a progress line or nothing at all has none, and its process runs to
 * its last card. What follows the last card (the live tail while it streams)
 * is never part of the process.
 */
export function processSpan(items: readonly ProcessItem[]): ProcessSpan {
  let answer: number | null = null;
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i] as ProcessItem;
    if (item.type === "chrome" || item.type === "empty" || (item.type === "card" && item.trail)) continue;
    if (item.type === "prose") answer = i;
    break;
  }
  if (answer != null) return { answer, end: answer };
  let end = 0;
  items.forEach((item, i) => {
    if (item.type === "card" || item.type === "head") end = i + 1;
  });
  return { answer: null, end };
}

/** "45 s", "13 min", "1 h 5 min", in the UI language. */
export function processDuration(ms: number): string {
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return historyT("turnProcess.seconds", seconds);
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return historyT("turnProcess.minutes", minutes);
  return historyT("turnProcess.hours", Math.floor(minutes / 60), minutes % 60);
}

/** The row's words: what the process did, what did not go through, and how long it took. */
export type ProcessSummary = { what: string; failed: string; declined: string; time: string };

export function processSummary(
  cards: ReadonlyArray<{ kind: string; status: CardStatus }>,
  opts: { done: boolean; ms?: number | null },
): ProcessSummary {
  const steps = cards.length === 1 ? historyT("turnProcess.steps.one") : historyT("turnProcess.steps.many", cards.length);
  const kinds = groupSummary(cards, false);
  const lead = historyT(opts.done ? "turnProcess.done" : "turnProcess.running", steps);
  const ms = opts.ms;
  return {
    what: kinds.what ? lead + historyT("turnProcess.colon") + kinds.what : lead,
    failed: kinds.failed,
    declined: kinds.declined,
    // Under a second is not worth saying.
    time: opts.done && typeof ms === "number" && Number.isFinite(ms) && ms >= 1000 ? processDuration(ms) : "",
  };
}

/** The whole row, as it reads. */
export function processSummaryText(summary: ProcessSummary): string {
  return [summary.what, summary.failed, summary.declined, summary.time].filter(Boolean).join(" · ");
}

// --------------------------------------------------------------------------
// The turn's DOM
// --------------------------------------------------------------------------

function has(node: Element, name: string): boolean {
  return !!node.classList && node.classList.contains(name);
}

/** Kinds that say what the turn is doing rather than a step of its work. */
const UNCOUNTED = new Set(["plan", "review", "question", "memory"]);

function stepStatus(node: Element): CardStatus {
  if (has(node, "running")) return "running";
  if (has(node, "declined")) return "declined";
  if (has(node, "err")) return "failed";
  return "done";
}

/** What one child of a turn is, for the process. */
export function processItem(node: HTMLElement): ProcessItem {
  if (has(node, "md")) {
    // H-31: a narration whose words are on the card after it is empty here.
    if (isSaid(node) || !(node.textContent || "").trim()) return { type: "empty" };
    return node.dataset && node.dataset.progress === "1" ? { type: "progress" } : { type: "prose" };
  }
  if (has(node, "step-group-head")) return { type: "head" };
  if (has(node, "activity")) {
    const state = String((node.dataset && node.dataset.state) || "");
    const status: CardStatus =
      state === "running" ? "running" : state === "failed" ? "failed" : state === "declined" ? "declined" : "done";
    const kind = has(node, "subagent") ? "subagent" : "cell";
    return { type: "card", kind, status, counted: true, trail: false, keep: status === "running" };
  }
  if (has(node, "step")) {
    const kind = stepKind(node);
    const status = stepStatus(node);
    return {
      type: "card",
      kind,
      status,
      counted: !UNCOUNTED.has(kind),
      trail: kind === "review",
      keep: status === "running",
    };
  }
  if (has(node, "perm-card")) {
    return { type: "card", kind: "approval", status: "done", counted: false, trail: false, keep: !has(node, "resolved") };
  }
  if (has(node, "q-wrap")) {
    return { type: "card", kind: "question", status: "done", counted: false, trail: false, keep: !has(node, "settled") };
  }
  return { type: "chrome" };
}

let idSeq = 0;

function memberId(node: HTMLElement): string {
  if (!node.id) {
    idSeq += 1;
    node.id = "tp-m-" + idSeq;
  }
  return node.id;
}

/** The turn's process row, if it has one. */
export function processHead(wrap: Element | null | undefined): HTMLElement | null {
  if (!wrap || !wrap.children) return null;
  return (Array.from(wrap.children).find((node) => has(node, HEAD)) as HTMLElement | undefined) || null;
}

function isOpen(head: HTMLElement): boolean {
  return head.getAttribute("aria-expanded") === "true";
}

/** Open the process because the reader asked to (their choice then stands). */
function openByReader(wrap: HTMLElement): void {
  const head = processHead(wrap);
  if (!head || isOpen(head)) return;
  head.dataset.user = "1";
  head.setAttribute("aria-expanded", "true");
  syncTurnProcess(wrap);
}

function buildHead(wrap: HTMLElement): HTMLElement {
  const head = document.createElement("button");
  head.className = HEAD;
  head.setAttribute("type", "button");
  head.setAttribute("aria-expanded", "true");
  const chev = document.createElement("span");
  chev.className = "tp-chev";
  paintIcon(chev, "chevron-down", 14);
  head.appendChild(chev);
  const label = document.createElement("span");
  label.className = "tp-lbl";
  head.appendChild(label);
  head.onclick = () => {
    head.dataset.user = "1";
    head.setAttribute("aria-expanded", isOpen(head) ? "false" : "true");
    syncTurnProcess(wrap);
  };
  return head;
}

function paintLabel(head: HTMLElement, summary: ProcessSummary): void {
  const label = Array.from(head.children).find((kid) => has(kid, "tp-lbl")) as HTMLElement | undefined;
  if (!label) return;
  label.textContent = "";
  const parts: Array<[string, string]> = [
    [summary.what, "tp-what"],
    [summary.failed, "tp-failed"],
    [summary.declined, "tp-declined"],
    [summary.time, "tp-time"],
  ];
  let first = true;
  for (const [text, cls] of parts) {
    if (!text) continue;
    if (!first) label.appendChild(document.createTextNode(" · "));
    const span = document.createElement("span");
    span.className = cls;
    span.textContent = text;
    label.appendChild(span);
    first = false;
  }
}

/**
 * Whether a hidden member can stay searchable (`hidden="until-found"`): only
 * where the browser fires `beforematch`, which is how a match opens the
 * process. Elsewhere the attribute would be plain `hidden`.
 */
function findableHiding(): boolean {
  const body = typeof document !== "undefined" ? (document.body as unknown as Record<string, unknown> | null) : null;
  return !!body && "onbeforematch" in body;
}

const listening = new WeakSet<HTMLElement>();

/**
 * H-31: a match inside a member an adjacent-card group also hides opens that
 * group too, so the narration now on a grouped card stays findable.
 */
function openGroupOf(wrap: HTMLElement, node: HTMLElement): void {
  if (!has(node, "sg-hidden") || !node.id) return;
  for (const kid of Array.from(wrap.children) as HTMLElement[]) {
    if (!has(kid, "step-group-head")) continue;
    if (!String(kid.getAttribute("aria-controls") || "").split(" ").includes(node.id)) continue;
    kid.setAttribute("aria-expanded", "true");
    regroupTurn(wrap);
    return;
  }
}

function hide(node: HTMLElement): void {
  node.classList.add(HIDDEN);
  if (!findableHiding()) {
    unfind(node);
    return;
  }
  node.classList.add(FINDABLE);
  node.setAttribute("hidden", "until-found");
  if (!listening.has(node)) {
    listening.add(node);
    node.addEventListener("beforematch", () => {
      const turn = node.parentElement as HTMLElement | null;
      if (!turn) return;
      openGroupOf(turn, node);
      openByReader(turn);
    });
  }
}

function unfind(node: HTMLElement): void {
  if (!has(node, FINDABLE)) return;
  node.classList.remove(FINDABLE);
  node.removeAttribute("hidden");
}

function release(node: HTMLElement): void {
  node.classList.remove(MEMBER);
  node.classList.remove(HIDDEN);
  unfind(node);
}

/**
 * Put the turn's process under its row, as the turn is now. Idempotent, and
 * safe to call at any time: when a card is placed, when a card's state
 * changes, when the turn ends.
 */
export function syncTurnProcess(wrap: HTMLElement | null | undefined): void {
  if (!wrap || !wrap.children || typeof wrap.insertBefore !== "function") return;
  const kids = Array.from(wrap.children) as HTMLElement[];
  let head = kids.find((node) => has(node, HEAD)) || null;
  const nodes = kids.filter((node) => !has(node, HEAD));
  const items = nodes.map(processItem);
  const span = processSpan(items);
  const members: number[] = [];
  for (let i = 0; i < span.end; i += 1) if ((items[i] as ProcessItem).type !== "chrome") members.push(i);
  const cards = members
    .map((i) => items[i] as ProcessItem)
    .filter((item): item is Extract<ProcessItem, { type: "card" }> => item.type === "card" && item.counted);
  if (!cards.length) {
    if (head) head.remove();
    nodes.forEach(release);
    return;
  }
  if (!head) head = buildHead(wrap);
  if (wrap.firstChild !== head) wrap.insertBefore(head, wrap.firstChild);
  const ended = wrap.dataset.turnEnd;
  // The reader's own choice stands; otherwise only a turn that finished with
  // an answer is closed.
  const open = head.dataset.user === "1" ? isOpen(head) : !(ended === "done" && span.answer != null);
  head.setAttribute("aria-expanded", open ? "true" : "false");
  const inside = new Set(members);
  nodes.forEach((node, i) => {
    if (!inside.has(i)) {
      if (has(node, MEMBER)) release(node);
      return;
    }
    node.classList.add(MEMBER);
    const item = items[i] as ProcessItem;
    if (open || (item.type === "card" && item.keep)) {
      node.classList.remove(HIDDEN);
      unfind(node);
    } else hide(node);
  });
  head.setAttribute("aria-controls", members.map((i) => memberId(nodes[i] as HTMLElement)).join(" "));
  head.classList.toggle("tp-has-failed", cards.some((card) => card.status === "failed"));
  const ms = Number(wrap.dataset.processMs);
  paintLabel(
    head,
    processSummary(cards, { done: !!ended, ms: wrap.dataset.processMs != null && Number.isFinite(ms) ? ms : null }),
  );
}

/**
 * A turn changed: its narrations onto their cards (`narration.ts`, H-31), its
 * adjacent-card groups (`stepGroup.ts`), then its process.
 */
export function refreshTurn(wrap: HTMLElement | null | undefined): void {
  pairNarration(wrap);
  regroupTurn(wrap);
  syncTurnProcess(wrap);
}

/** A card changed: refresh the turn it is a direct child of (a nested card has no turn of its own). */
export function refreshCardTurn(card: Element | null | undefined): void {
  const wrap = card ? (card.parentElement as HTMLElement | null) : null;
  if (wrap && has(wrap, "msg") && has(wrap, "assistant")) refreshTurn(wrap);
}

/**
 * The turn ended. `closable`: it ran to its end (not failed, not stopped, not
 * a plan waiting for review), so with a final answer its process closes.
 * `ms`: how long it took, when known. `live`: this tab watched it run, so a
 * reader who scrolled up while it ran (they were reading it) keeps it open.
 */
export function finishTurnProcess(
  wrap: HTMLElement | null | undefined,
  end: { closable: boolean; ms?: number | null; live?: boolean },
): void {
  if (!wrap || !wrap.dataset) return;
  wrap.dataset.turnEnd = end.closable ? "done" : "open";
  if (typeof end.ms === "number" && Number.isFinite(end.ms) && end.ms >= 0) wrap.dataset.processMs = String(Math.round(end.ms));
  const head = processHead(wrap);
  if (end.live && head && head.dataset.user !== "1" && _messagesFollow.value === false) head.dataset.user = "1";
  // H-31: the newest step a running turn kept in view folds with its group.
  regroupTurn(wrap);
  syncTurnProcess(wrap);
}

/** Statuses of a turn that ran to its end (`send/handlers.ts`, `send/send.ts`). */
const FINISHED = ["completed", "success", "done", "ready", "settled"];

/** When the question this turn answers was asked: its row's time, else when this tab saw the turn start. */
function turnStart(wrap: HTMLElement): number {
  const parent = wrap.parentElement;
  const rows = parent ? (Array.from(parent.children) as HTMLElement[]) : [];
  for (let i = rows.indexOf(wrap) - 1; i >= 0; i -= 1) {
    const row = rows[i] as HTMLElement;
    if (has(row, "msg") && has(row, "assistant")) break;
    if (has(row, "msg") && has(row, "user")) {
      const ts = Number(row.dataset && row.dataset.ts);
      if (ts > 0) return ts;
      break;
    }
  }
  return Number(wrap.dataset.startedAt) || 0;
}

/** The live turn ended with `status` (`send/turn.ts` `turnDone`). */
export function finishLiveTurnProcess(wrap: HTMLElement | null | undefined, status: string): void {
  if (!wrap || !wrap.dataset) return;
  const stopped = has(wrap, "turn-stopped") || !!wrap.querySelector(":scope > .msg-stopped");
  const failed = !!wrap.querySelector(":scope > .msg-failure-meta");
  // A plan-mode turn ends on a plan to review, not on an answer: the turn
  // asked in plan mode, or the one whose plan is the draft waiting now.
  const plan =
    !!planPending.value ||
    (!!planReady.value && planStatus.value === "draft" && !!wrap.querySelector(":scope > .step-plan"));
  const start = turnStart(wrap);
  finishTurnProcess(wrap, {
    closable: FINISHED.includes(status) && !stopped && !failed && !plan,
    ms: start > 0 ? Date.now() - start : null,
    live: true,
  });
}
