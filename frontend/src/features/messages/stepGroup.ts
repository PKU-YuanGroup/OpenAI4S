/**
 * G-54: adjacent steps of a turn collapse into one group with a live summary.
 *
 * Every cell and every step was a card of its own, so a long turn was a
 * column of cards eleven thousand pixels high. Three or more cards in a row
 * (only empty prose blocks, or blocks of the server's own progress lines,
 * between them) now sit under one summary row -- "Ran 13 cells, searched 2
 * times · 15 steps · 1 failed" -- and are shown when it is opened. The row is
 * a real disclosure: a `<button>` with `aria-expanded` and `aria-controls`.
 *
 * The cards are not moved: the row is inserted before the run and the run's
 * members are hidden (`.sg-hidden`) while the group is closed, so every other
 * piece of the transcript that finds a card in its turn (a replay adopting a
 * card, a plan card repainted in place, a cell's note) still finds it there.
 * A running card, an open approval, the plan and review cards and the model's
 * own words are never hidden. `regroupTurn` is idempotent: it is called when a
 * card is placed and when a card's state changes, and keeps a group's row --
 * and whether the reader opened it -- for as long as the group exists.
 */

import { paintIcon } from "../icons/paths";
import { historyT } from "./copy";
import { isProgressLine } from "./progress";

/** Fewer cards in a row than this stay as they are. */
export const MIN_GROUP = 3;

export type CardStatus = "running" | "failed" | "declined" | "done";

/** What grouping needs to know about one child of a turn. */
export type TurnItem =
  | { type: "card"; kind: string; status: CardStatus }
  /** A prose block with nothing in it. */
  | { type: "empty" }
  /** A prose block of the server's progress lines only ("I have prepared a Python cell…"). */
  | { type: "progress" }
  /** Anything else: the model's words, an approval, the plan, a marker, the action row. */
  | { type: "other" };

/** `start`..`end` (inclusive) of the turn's items; `cards` are the cards among them. */
export type GroupSpan = { start: number; end: number; cards: number[] };

/**
 * The runs of at least `MIN_GROUP` cards in `items`. A run may have empty and
 * progress-only prose between its cards and takes the progress-only block
 * just before its first card (that card's own narration); it never takes what
 * comes after its last card, which the live turn may still be writing into.
 */
export function groupSpans(items: readonly TurnItem[], min = MIN_GROUP): GroupSpan[] {
  const spans: GroupSpan[] = [];
  let cards: number[] = [];
  const close = (): void => {
    if (cards.length >= min) {
      const first = cards[0] as number;
      let start = first;
      for (let j = first - 1; j >= 0; j -= 1) {
        const item = items[j] as TurnItem;
        if (item.type === "empty") continue;
        if (item.type === "progress") start = j;
        break;
      }
      spans.push({ start, end: cards[cards.length - 1] as number, cards });
    }
    cards = [];
  };
  items.forEach((item, i) => {
    if (item.type === "card") cards.push(i);
    else if (item.type === "other") close();
  });
  close();
  return spans;
}

/** The words a kind of step is counted under. */
const KIND_GROUP: Record<string, string> = {
  cell: "cell",
  subagent: "subagent",
  search: "search",
  fetch: "fetch",
  read: "read",
  files: "read",
  write: "write",
  edit: "write",
  artifact: "artifact",
  skill: "skill",
  env: "env",
  delegate: "delegate",
  bash: "command",
  code: "command",
  mcp: "tool",
};

/** The order kinds are named in, after the most frequent. */
const KIND_ORDER = ["cell", "command", "search", "fetch", "read", "write", "artifact", "skill", "env", "delegate", "subagent", "tool", "other"];

/** At most this many kinds are named; the rest are counted as other steps. */
const NAMED_KINDS = 3;

function count(key: string, n: number): string {
  return n === 1 ? historyT(`stepGroup.${key}.one`) : historyT(`stepGroup.${key}.many`, n);
}

/** The summary's parts: what was done, how many steps, and what did not go through. */
export type GroupSummary = { what: string; steps: string; failed: string; declined: string };

/**
 * The summary of a group's cards, in the UI language. `capitalize: false`
 * keeps the kinds lower case, for a sentence they continue (`turnProcess.ts`).
 */
export function groupSummary(
  cards: ReadonlyArray<{ kind: string; status: CardStatus }>,
  capitalize = true,
): GroupSummary {
  const tally = new Map<string, number>();
  for (const card of cards) {
    const key = KIND_GROUP[card.kind] || "other";
    tally.set(key, (tally.get(key) || 0) + 1);
  }
  const ordered = [...tally.entries()].sort(
    (a, b) => b[1] - a[1] || KIND_ORDER.indexOf(a[0]) - KIND_ORDER.indexOf(b[0]),
  );
  const named = ordered.filter(([key]) => key !== "other").slice(0, NAMED_KINDS);
  const rest = cards.length - named.reduce((sum, [, n]) => sum + n, 0);
  const parts = named.map(([key, n]) => count(key, n));
  if (rest > 0) parts.push(count("other", rest));
  let what = parts.join(historyT("stepGroup.join"));
  if (what && capitalize) what = what.charAt(0).toUpperCase() + what.slice(1);
  const failed = cards.filter((card) => card.status === "failed").length;
  const declined = cards.filter((card) => card.status === "declined").length;
  return {
    what,
    steps: historyT("stepGroup.steps", cards.length),
    failed: failed ? historyT("stepGroup.failed", failed) : "",
    declined: declined ? historyT("stepGroup.declined", declined) : "",
  };
}

/** The whole summary line, as the row reads it. */
export function groupSummaryText(summary: GroupSummary): string {
  return [summary.what, summary.steps, summary.failed, summary.declined].filter(Boolean).join(" · ");
}

// --------------------------------------------------------------------------
// The turn's DOM
// --------------------------------------------------------------------------

const HEAD = "step-group-head";

function has(node: Element, name: string): boolean {
  return !!node.classList && node.classList.contains(name);
}

/** A step kind from its card's `step-<kind>` class. */
export function stepKind(node: Element): string {
  const match = /(?:^|\s)step-([a-z_]+)(?:\s|$)/.exec(String(node.className || "").replace(/step-child/g, ""));
  return match ? (match[1] as string) : "code";
}

/** What one child of a turn is, for grouping. */
export function turnItem(node: HTMLElement): TurnItem {
  if (has(node, "md")) {
    // H-31: a narration whose words are on the card after it is empty here.
    if (has(node, "said") || !(node.textContent || "").trim()) return { type: "empty" };
    return node.dataset && node.dataset.progress === "1" ? { type: "progress" } : { type: "other" };
  }
  if (has(node, "activity")) {
    const state = String((node.dataset && node.dataset.state) || "");
    const status: CardStatus =
      state === "running" ? "running" : state === "failed" ? "failed" : state === "declined" ? "declined" : "done";
    return { type: "card", kind: has(node, "subagent") ? "subagent" : "cell", status };
  }
  if (has(node, "step")) {
    const kind = stepKind(node);
    // The plan and a review say what the turn is doing: always in view. A
    // memory change is not a step of work and is never grouped with them.
    if (kind === "plan" || kind === "review" || kind === "memory") return { type: "other" };
    const status: CardStatus = has(node, "running")
      ? "running"
      : has(node, "declined")
        ? "declined"
        : has(node, "err")
          ? "failed"
          : "done";
    return { type: "card", kind, status };
  }
  return { type: "other" };
}

/** The first member each group's row was made for, so a regroup finds its row again. */
const firstOf = new WeakMap<HTMLElement, HTMLElement>();
let idSeq = 0;

function memberId(node: HTMLElement): string {
  if (!node.id) {
    idSeq += 1;
    node.id = "sg-m-" + idSeq;
  }
  return node.id;
}

function buildHead(wrap: HTMLElement): HTMLElement {
  const head = document.createElement("button");
  head.className = HEAD;
  head.setAttribute("type", "button");
  head.setAttribute("aria-expanded", "false");
  const chev = document.createElement("span");
  chev.className = "sg-chev";
  paintIcon(chev, "chevron-down", 14);
  head.appendChild(chev);
  const label = document.createElement("span");
  label.className = "sg-lbl";
  head.appendChild(label);
  head.onclick = () => {
    const open = head.getAttribute("aria-expanded") === "true";
    head.setAttribute("aria-expanded", open ? "false" : "true");
    regroupTurn(wrap);
  };
  return head;
}

function paintLabel(head: HTMLElement, summary: GroupSummary): void {
  const label = Array.from(head.children).find((kid) => has(kid, "sg-lbl")) as HTMLElement | undefined;
  if (!label) return;
  label.textContent = "";
  const parts: Array<[string, string]> = [
    [summary.what, "sg-what"],
    [summary.steps, "sg-count"],
    [summary.failed, "sg-failed"],
    [summary.declined, "sg-declined"],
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

function release(node: HTMLElement): void {
  node.classList.remove("sg-member");
  node.classList.remove("sg-hidden");
}

/**
 * Group the turn's runs of cards under their summary rows, as the turn is now.
 * Safe to call at any time and as often as wanted.
 */
export function regroupTurn(wrap: HTMLElement | null | undefined): void {
  if (!wrap || !wrap.children) return;
  const kids = Array.from(wrap.children) as HTMLElement[];
  const heads = kids.filter((node) => has(node, HEAD));
  const nodes = kids.filter((node) => !has(node, HEAD));
  const items = nodes.map(turnItem);
  const spans = groupSpans(items);
  if (!spans.length && !heads.length) return;
  const used = new Set<HTMLElement>();
  const grouped = new Set<HTMLElement>();
  // H-31: while the turn runs, its newest card stays in view under a closed
  // group, as the running one does: only the steps before it fold.
  let newest = -1;
  if (!(wrap.dataset && wrap.dataset.turnEnd)) {
    items.forEach((item, i) => {
      if (item.type === "card") newest = i;
    });
  }
  for (const span of spans) {
    const first = nodes[span.start] as HTMLElement;
    let head = heads.find((h) => !used.has(h) && firstOf.get(h) === first) || null;
    if (!head) {
      head = buildHead(wrap);
      firstOf.set(head, first);
      wrap.insertBefore(head, first);
    }
    used.add(head);
    const open = head.getAttribute("aria-expanded") === "true";
    const members = nodes.slice(span.start, span.end + 1);
    const cards = span.cards.map((i) => items[i] as Extract<TurnItem, { type: "card" }>);
    members.forEach((node, offset) => {
      grouped.add(node);
      node.classList.add("sg-member");
      const item = items[span.start + offset] as TurnItem;
      // The running step stays in view while its group is closed, and so
      // does a running turn's newest step (H-31).
      const keep =
        open || (item.type === "card" && (item.status === "running" || span.start + offset === newest));
      node.classList.toggle("sg-hidden", !keep);
    });
    head.setAttribute("aria-controls", members.map(memberId).join(" "));
    head.classList.toggle("sg-has-failed", cards.some((card) => card.status === "failed"));
    paintLabel(head, groupSummary(cards));
  }
  for (const head of heads) if (!used.has(head)) head.remove();
  for (const node of nodes) if (!grouped.has(node) && has(node, "sg-member")) release(node);
}

/** A card changed: regroup the turn it is a direct child of (a nested card has no group). */
export function regroupCardTurn(card: Element | null | undefined): void {
  const wrap = card ? (card.parentElement as HTMLElement | null) : null;
  if (wrap && has(wrap, "msg") && has(wrap, "assistant")) regroupTurn(wrap);
}

/**
 * Record what a prose block holds: "1" while it is only the server's progress
 * lines, "0" once anything else is written into it (it then ends a group).
 */
export function noteProse(md: HTMLElement | null | undefined, text: string): void {
  if (!md || !md.dataset || !String(text || "").trim()) return;
  if (md.dataset.progress === "0") return;
  md.dataset.progress = isProgressLine(text) ? "1" : "0";
}
