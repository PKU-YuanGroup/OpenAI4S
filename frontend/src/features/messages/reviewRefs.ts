/**
 * H-17: a review finding's references, as links a reader can follow.
 *
 * The server (`server/review_refs.py`) resolves what a finding's evidence
 * names: a step, labelled with the title its card shows, and an answer
 * sentence, with its text. Each becomes a link under the finding that
 * scrolls the conversation to that step's card or that sentence of the
 * answer and flashes it. Cell numbers are never the only locator: a step
 * link reads as its card's title. The raw evidence fragment stays behind
 * "View evidence" (`reviewCard.ts`).
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { hint } from "../sessions/chrome";
import { el, messagesHost } from "./dom";

const COPY: CopyTable = {
  en: {
    "reviewRefs.step": "Step: {0}",
    "reviewRefs.answer": "In the answer: “{0}”",
    "reviewRefs.cellTitle": "Analysis · cell {0}",
    "reviewRefs.stepMissing": "That step is not on screen; load earlier messages to see it.",
    "reviewRefs.answerMissing": "That sentence is not in the answer on screen.",
  },
  zh: {
    "reviewRefs.step": "步骤：{0}",
    "reviewRefs.answer": "回答中：“{0}”",
    "reviewRefs.cellTitle": "分析 · 单元 {0}",
    "reviewRefs.stepMissing": "这个步骤不在当前页面上；加载更早的消息即可看到。",
    "reviewRefs.answerMissing": "当前显示的回答里找不到这句话。",
  },
};

export const reviewRefsT = copyLookup(COPY);

type Rec = Record<string, unknown>;

/** `cell_run.activity_title` for a Cell with no leading comment of its own. */
const DEFAULT_CELL_TITLE = /^Running analysis · cell (\d+)$/;

function rec(value: unknown): Rec {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : {};
}

/** The card of a Cell on screen, by its index (the latest one if repeated). */
export function cellCardByIndex(index: unknown): HTMLElement | null {
  const host = messagesHost();
  if (!host || index == null) return null;
  const cards = Array.from(host.querySelectorAll(".activity")) as HTMLElement[];
  return cards.filter((card) => card.dataset.cellIndex === String(index)).pop() || null;
}

/** A step link's label: the title its card shows, else the server's. */
function stepLabel(ref: Rec): string {
  const card = cellCardByIndex(ref.cell_index);
  const shown = card?.querySelector(".a-head .lbl")?.textContent?.trim();
  if (shown) return shown;
  const label = String(ref.label || "").trim();
  const generated = DEFAULT_CELL_TITLE.exec(label);
  return generated ? reviewRefsT("reviewRefs.cellTitle", generated[1]) : label;
}

/** Text as the rendered answer shows it: no emphasis marks, one space, lower case. */
function plain(text: string): string {
  return text.replace(/[*`]+/g, "").replace(/\s+/g, " ").trim().toLowerCase();
}

/** The answer paragraph, item or cell that holds a sentence (the latest answer first). */
export function answerSentence(text: unknown): HTMLElement | null {
  const host = messagesHost();
  const needle = plain(String(text || "")).slice(0, 60);
  if (!host || !needle) return null;
  const blocks = Array.from(host.querySelectorAll(".msg.assistant .md p, .msg.assistant .md li, .msg.assistant .md td")) as HTMLElement[];
  for (let i = blocks.length - 1; i >= 0; i--) {
    if (plain(String(blocks[i]!.textContent || "")).includes(needle)) return blocks[i]!;
  }
  return null;
}

/** Scroll to a transcript node and flash it (the Files panel's "Show in conversation"). */
async function reveal(node: HTMLElement): Promise<void> {
  const { revealInTranscript } = await import("../artifacts/locate");
  revealInTranscript(node);
}

function follow(ref: Rec): void {
  const node = ref.kind === "cell" ? cellCardByIndex(ref.cell_index) : answerSentence(ref.text);
  if (node) {
    void reveal(node);
    return;
  }
  hint(reviewRefsT(ref.kind === "cell" ? "reviewRefs.stepMissing" : "reviewRefs.answerMissing"));
}

/** The links one finding carries, or null when it names nothing on record. */
export function reviewRefLinks(raw: unknown): HTMLElement | null {
  const refs = (Array.isArray(raw) ? raw : []).map(rec).filter((ref) => ref.kind === "cell" || ref.kind === "answer");
  if (!refs.length) return null;
  const box = el("div", "review-refs");
  for (const ref of refs) {
    const label =
      ref.kind === "cell"
        ? reviewRefsT("reviewRefs.step", stepLabel(ref))
        : reviewRefsT("reviewRefs.answer", String(ref.label || ref.text || ""));
    const link = el("button", "review-ref " + String(ref.kind), label) as HTMLButtonElement;
    link.type = "button";
    link.onclick = (event) => {
      // The card head toggles open on click; a link inside the body must not.
      event?.stopPropagation?.();
      follow(ref);
    };
    box.appendChild(link);
  }
  return box;
}
