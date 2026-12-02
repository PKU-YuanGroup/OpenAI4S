/**
 * H-31: the model's one-line narration and the step it narrates share a row.
 *
 * While a turn ran, every cell was a card plus a block of the model's prose
 * ("A2 printed 8 ticks as expected; on to A3"): 20 cells took six or seven
 * screens, and because a sentence stood between every two cards, the G-54
 * groups (three or more cards in a row) never formed until the turn ended.
 *
 * A block of the model's words that is one short line, directly followed by a
 * card of work (a Cell's card, or a step that is not the plan, a review, a
 * question, a delegation or a memory change), now goes on that card: the
 * block is hidden in place (`.said`) and its words are the card's first line
 * (`.card-said`). The block then counts as empty, so consecutive narrated
 * cards are adjacent and group, live as on reopen. Nothing is moved and the
 * stored rows are unchanged (Copy, the rating key and exports read them);
 * longer prose -- the model's analysis -- stays prose.
 *
 * `pairNarration` is idempotent and runs with every regroup of a turn
 * (`turnProcess.ts` `refreshTurn`).
 */

import { el } from "./dom";
import { stepKind } from "./stepGroup";

/** A block hidden because its words are on the card after it. */
export const SAID = "said";
const CAPTION = "card-said";
/** Longer than this is not one line of narration. */
export const NARRATION_CHARS = 160;
/** Steps that are not a step of work, or must stay whole (the delegation card). */
const UNNARRATED = new Set(["plan", "review", "question", "delegate", "memory"]);
/** Anything but a run of text: such a block is content, not narration. */
const BLOCKS = "pre, table, ul, ol, img, blockquote, h1, h2, h3, h4, h5, h6, hr, figure, .katex-display";

function has(node: Element, name: string): boolean {
  return !!node.classList && node.classList.contains(name);
}

/** True for a prose block hidden because its words are on the next card. */
export function isSaid(node: Element): boolean {
  return has(node, "md") && has(node, SAID);
}

function narratable(card: HTMLElement | undefined): card is HTMLElement {
  if (!card) return false;
  if (has(card, "activity")) return !has(card, "subagent");
  return has(card, "step") && !UNNARRATED.has(stepKind(card));
}

/** The block's words when they are one short line of the model's own, else "". */
export function narrationLine(md: HTMLElement): string {
  if (!has(md, "md") || (md.dataset && md.dataset.progress === "1")) return "";
  const text = (md.textContent || "").trim();
  if (!text || text.length > NARRATION_CHARS || text.includes("\n")) return "";
  // One paragraph: rendered blocks are not separated by a newline in the text.
  return md.querySelector(BLOCKS) || md.querySelectorAll("p").length > 1 ? "" : text;
}

function caption(card: HTMLElement): HTMLElement | undefined {
  return (Array.from(card.children) as HTMLElement[]).find((kid) => has(kid, CAPTION));
}

/** Pair every narrating block of `wrap` with the card after it, as the turn is now. */
export function pairNarration(wrap: HTMLElement | null | undefined): void {
  if (!wrap || !wrap.children) return;
  const kids = Array.from(wrap.children) as HTMLElement[];
  const narrated = new Set<HTMLElement>();
  kids.forEach((node, i) => {
    if (!has(node, "md")) return;
    // A group's row may stand between a block and its card.
    let next: HTMLElement | undefined;
    for (let j = i + 1; j < kids.length; j += 1) {
      const kid = kids[j] as HTMLElement;
      if (has(kid, "step-group-head")) continue;
      next = kid;
      break;
    }
    const words = narratable(next) && typeof next.insertBefore === "function" ? narrationLine(node) : "";
    node.classList.toggle(SAID, !!words);
    if (!words || !next) return;
    narrated.add(next);
    let line = caption(next);
    if (!line) {
      line = el("div", CAPTION);
      next.insertBefore(line, next.firstChild);
    }
    if (line.textContent !== words) line.textContent = words;
  });
  for (const node of kids) if (!narrated.has(node)) caption(node)?.remove();
}
