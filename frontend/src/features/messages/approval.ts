/**
 * A turn waiting for the user's approval is its own state, not "running".
 *
 * While an approval card was open every surface still said "running": the
 * sidebar row, the tab title, the composer's status line. The card was often
 * below the fold with the "Latest" pill over it, and a reload opened the
 * session at its newest row with the card off screen. Here the open card of
 * the session on screen drives:
 *
 * - the composer status line ("waiting for your approval"),
 * - the tab title prefix,
 * - the session's sidebar row badge (other sessions' rows come from the
 *   server's `awaiting_approval`, `sessions/load.ts` `sessionRow`),
 * - the jump pill, which points at the card while it is out of view
 *   (`scroll.ts`, which registers its painter here when it binds),
 * - and bringing the card into view when it appears or a session opens on it.
 *
 * Deliberately a leaf: it imports nothing from `sessions/` or `scroll.ts`,
 * because `sessions/chrome` → `sessions/dom` → `scroll.ts` already imports it.
 */

import { signal } from "@preact/signals";
import { isReady } from "../../compat/stub";
import { LANG, t } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { permCards, running } from "../../stores/stream";
import { _messagesFollow } from "../../stores/ui";
import { $, messagesHost } from "./dom";
import { scheduleFrame } from "./raf";

const COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    waiting: "Waiting for your approval: choose Allow or Deny on the request in the conversation",
    pill: "Approval needed",
    pillTitle: "Go to the request waiting for your approval",
    title: "(Approval needed) ",
    badge: "Approval",
    badgeTip: "Waiting for your approval. Click to open",
    "question.waiting": "Waiting for your answer: choose an option on the question card in the conversation",
    "question.title": "(Answer needed) ",
    "question.badge": "Your answer",
    "question.badgeTip": "Waiting for your answer to the agent's question. Click to open",
    "question.placeholder": "Answer the question card above first. A message sent now waits until the turn ends",
    "question.reminder": "Still waiting for your answer: in about {0} min the agent decides by itself",
  },
  zh: {
    waiting: "等待你批准：请在对话中的请求卡片上选择「允许」或「拒绝」",
    pill: "待批准",
    pillTitle: "跳到等待你批准的请求",
    title: "（待批准）",
    badge: "待批准",
    badgeTip: "等待你批准，点击打开",
    "question.waiting": "等你回答：请在对话中的提问卡上选择一个选项",
    "question.title": "（待回答）",
    "question.badge": "待回答",
    "question.badgeTip": "智能体在等你回答它的问题，点击打开",
    "question.placeholder": "请先回答上面的提问卡。现在发送的消息会等到本回合结束",
    "question.reminder": "仍在等你回答：约 {0} 分钟后智能体会自己决定",
  },
};

/** H-80: what the open session is waiting on the person for. */
export type WaitKind = "approval" | "question";

export function approvalCopy(key: string, ...args: Array<string | number>): string {
  let text = (COPY[LANG === "zh" ? "zh" : "en"] || COPY.en)[key] || key;
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(String(value));
  });
  return text;
}

/** The session whose open approval card is on screen, or null. */
export const approvalPendingFor = signal<string | null>(null);

/**
 * H-80: the session whose open question card (`ask_user`) is on screen, or
 * null. The turn is blocked on the person exactly as for an approval, and
 * every surface below says so in the question's words.
 */
export const questionPendingFor = signal<string | null>(null);

/** The first open (unanswered) question card in the transcript, or null. */
export function pendingQuestionCard(): HTMLElement | null {
  const host = messagesHost();
  if (!host || typeof host.querySelectorAll !== "function") return null;
  const cards = Array.from(host.querySelectorAll(".q-wrap")) as HTMLElement[];
  return cards.find((card) => card.isConnected && !card.classList.contains("settled")) || null;
}

type Handle = { card?: HTMLElement; resolved?: boolean };

/** The first open (unanswered) approval card in the transcript, or null. */
export function pendingApprovalCard(): HTMLElement | null {
  const reg = (permCards.value || {}) as Record<string, Handle | undefined>;
  for (const id of Object.keys(reg)) {
    const handle = reg[id];
    if (handle && !handle.resolved && handle.card && handle.card.isConnected) return handle.card;
  }
  return null;
}

/** The band above the composer the jump pill floats in. */
const PILL_BAND = 64;

/** Whether the card's buttons (its bottom edge) are on screen. */
export function approvalCardInView(card: HTMLElement, host: HTMLElement): boolean {
  if (typeof card.getBoundingClientRect !== "function" || typeof host.getBoundingClientRect !== "function") {
    return true;
  }
  const r = card.getBoundingClientRect();
  const v = host.getBoundingClientRect();
  if (!v.height) return true;
  return r.bottom <= v.bottom + 1 && r.bottom >= v.top + 40;
}

/**
 * Scroll the open card's buttons on screen, above the pill band where the
 * transcript can scroll that far. A card taller than the view keeps its
 * buttons on screen rather than its top. True when one exists.
 */
export function revealPendingApproval(): boolean {
  const card = pendingApprovalCard() || pendingQuestionCard();
  const host = messagesHost();
  if (!card || !host) return false;
  if (!approvalCardInView(card, host) && typeof card.getBoundingClientRect === "function") {
    const r = card.getBoundingClientRect();
    const v = host.getBoundingClientRect();
    const move = r.bottom - (v.bottom - PILL_BAND);
    host.scrollTop += move;
    // Moved up to the card on purpose: newer rows must not pull the view back
    // under it. (scroll.ts counts only the reader's own input as a move up.)
    if (move < 0) _messagesFollow.value = false;
  }
  return true;
}

/** The copy key for `kind`: an approval's own key, or its `question.` twin. */
function waitKey(kind: WaitKind, key: string): string {
  return kind === "question" ? "question." + key : key;
}

function paintTitle(kind: WaitKind | null): void {
  if (typeof document === "undefined") return;
  let base = String(document.title || "");
  // Strip either language's prefix, so a language switch never stacks them.
  for (const prefix of [COPY.en.title, COPY.zh.title, COPY.en["question.title"], COPY.zh["question.title"]]) {
    if (prefix && base.startsWith(prefix)) base = base.slice(prefix.length);
  }
  document.title = kind ? approvalCopy(waitKey(kind, "title")) + base : base;
}

/** H-80: the composer says what the turn waits on while a question is open. */
function paintComposer(kind: WaitKind | null): void {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return;
  const box = document.querySelector("#composer") as HTMLTextAreaElement | null;
  if (!box) return;
  if (kind === "question") {
    box.placeholder = approvalCopy("question.placeholder");
    box.dataset.waitPlaceholder = "question";
  } else if (box.dataset.waitPlaceholder) {
    delete box.dataset.waitPlaceholder;
    box.placeholder = t(box.classList.contains("queueing") ? "composer.placeholderQueue" : "composer.placeholder");
  }
}

/** Badge the open session's sidebar row in place (a full repaint reads the signal). */
function paintSessionRow(fid: string | null, kind: WaitKind | null): void {
  if (typeof document === "undefined" || typeof document.querySelector !== "function" || !fid) return;
  const list = document.querySelector("#session-list");
  const rows = list ? (Array.from(list.querySelectorAll(".session")) as HTMLElement[]) : [];
  const row = rows.find((node) => node.dataset.frameId === fid);
  if (!row) return;
  row.classList.toggle("awaiting", !!kind);
  if (kind) row.classList.add("running");
  const badge = row.querySelector(".s-badge") as HTMLElement | null;
  if (kind) {
    const node = badge || document.createElement("span");
    node.className = "s-badge run approval" + (kind === "question" ? " question" : "");
    node.textContent = approvalCopy(waitKey(kind, "badge"));
    node.title = approvalCopy(waitKey(kind, "badgeTip"));
    if (!badge) row.insertBefore(node, row.querySelector(".s-menu"));
  } else if (badge && badge.classList.contains("approval")) {
    // Back to what the row said before: the turn is still running.
    badge.className = "s-badge run";
    badge.textContent = t("dash.badge.running");
    badge.title = t("session.badge.runningTip");
  }
}

/** What the status line says while the open session waits for the person, or "". */
export function waitingText(): string {
  if (approvalPendingFor.value) return approvalCopy(waitKey("approval", "waiting"));
  return questionPendingFor.value ? approvalCopy(waitKey("question", "waiting")) : "";
}

/** `sessions/chrome` `hint`, reached through its window name (see the header). */
function hint(text: string): void {
  const fn = (globalThis as { hint?: unknown }).hint;
  if (isReady(fn)) (fn as (m: string) => void)(text);
}

let wasPending: WaitKind | null = null;
let revealToken = 0;
let paintPill: () => void = () => {};

/** `scroll.ts` registers its pill painter when it binds to the transcript. */
export function setApprovalPillPainter(fn: () => void): void {
  paintPill = fn;
}

/**
 * Bring every surface in line with whether the open session has an open
 * approval card. `reveal` also scrolls the card into view, after the frame in
 * which a pending `down()` scrolls to the newest row.
 */
export function syncPendingApproval(opts: { reveal?: boolean } = {}): void {
  const fid = currentId.value || null;
  const waited = waitingText();
  // An approval wins when both are open: it blocks the turn first.
  const kind: WaitKind | null = !fid
    ? null
    : pendingApprovalCard()
      ? "approval"
      : pendingQuestionCard()
        ? "question"
        : null;
  const pending = !!kind;
  const before = approvalPendingFor.value || questionPendingFor.value;
  const beforeKind: WaitKind | null = approvalPendingFor.value ? "approval" : questionPendingFor.value ? "question" : null;
  approvalPendingFor.value = kind === "approval" ? fid : null;
  questionPendingFor.value = kind === "question" ? fid : null;
  paintTitle(kind);
  paintComposer(kind);
  if (before !== (pending ? fid : null) || beforeKind !== kind) {
    paintSessionRow(before, null);
    paintSessionRow(pending ? fid : null, kind);
  }
  if (kind !== wasPending) {
    wasPending = kind;
    if (kind) hint(waitingText());
    // A card may be settled only after its turn has ended: then only if the line still says so.
    else if (running.value || $("#composer-hint")?.textContent === waited) hint("");
  }
  if (pending && opts.reveal) {
    const token = ++revealToken;
    scheduleFrame(() => {
      if (token !== revealToken) return;
      // Following is left to the reader's own scrolling (scroll.ts): a card
      // already in view needs no scroll, and the stream keeps following.
      revealPendingApproval();
      paintPill();
    });
  } else paintPill();
}

/**
 * Open a session from somewhere else (the home page's "Approve") and bring
 * its open card into view once the transcript has painted it.
 */
export function revealApprovalWhenReady(fid: string, timeoutMs = 6000): void {
  const started = Date.now();
  const tick = (): void => {
    if (currentId.value !== fid) return;
    if (pendingApprovalCard() || pendingQuestionCard()) {
      syncPendingApproval({ reveal: true });
      return;
    }
    if (Date.now() - started < timeoutMs) setTimeout(tick, 150);
  };
  setTimeout(tick, 0);
}

/** Test seam. */
export function resetApprovalState(): void {
  wasPending = null;
  revealToken += 1;
  approvalPendingFor.value = null;
  questionPendingFor.value = null;
}
