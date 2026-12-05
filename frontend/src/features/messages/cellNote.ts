/**
 * G-57: a finished cell's note belongs on its card.
 *
 * After every cell the server writes "The cell finished. First lines of its
 * output:", a preview block and "(68 lines in total; the full output is in the
 * Notebook.)" (`completions.py` `outcome_narration`). Eighteen cells left that
 * three-block paragraph eighteen times, saying what the cell's card above it
 * already says: its line count, with the output one click away. When the note
 * comes right after the turn's last cell card (nothing but step cards between
 * them) it is folded into that card instead -- the card keeps its "N output
 * lines" and gains the stderr count the note mentioned -- live and on reopen.
 *
 * The stored row is unchanged: Copy, the rating key, the end-of-turn
 * reconcile and every export read it as it was written. A note with no cell
 * card to go to (a session from before the execution log, a sub-agent's) stays
 * prose.
 */

import { historyT } from "./copy";
import { el } from "./dom";
import { finishedCellNote, type FinishedCellNote } from "./progress";

/**
 * The cell card a note after it belongs to: the turn's last own cell card,
 * when no prose has been written since (step and approval cards may follow it:
 * a cell's Saving step lands between the cell and its note).
 */
export function cellNoteTarget(wrap: Element | null | undefined): HTMLElement | null {
  if (!wrap) return null;
  const kids = Array.from(wrap.children) as HTMLElement[];
  for (let i = kids.length - 1; i >= 0; i -= 1) {
    const node = kids[i] as HTMLElement;
    if (node.classList.contains("md")) {
      if ((node.textContent || "").trim()) return null;
      continue;
    }
    if (node.classList.contains("activity")) return node.classList.contains("subagent") ? null : node;
  }
  return null;
}

/** The words the card gains from its note: only what the card does not already say. */
export function cellNoteWords(note: FinishedCellNote): string {
  if (note.stderr <= 0) return "";
  return note.stderr === 1 ? historyT("cellNote.stderrOne") : historyT("cellNote.stderr", note.stderr);
}

/** Put the note on `card`: its stderr count beside the line count, once. */
export function applyCellNote(card: HTMLElement, note: FinishedCellNote): void {
  card.dataset.outputNote = "folded";
  if (note.lines != null) card.dataset.noteLines = String(note.lines);
  const words = cellNoteWords(note);
  const head = card.querySelector(".a-head") as HTMLElement | null;
  if (!head || !words) return;
  // The H-64 blocked-request note shares the `.a-note` look (`a-note
  // a-egress`); it is another note, never the one this count goes into.
  let span =
    (Array.from(head.querySelectorAll(".a-note")) as HTMLElement[]).find(
      (node) => !node.classList.contains("a-egress"),
    ) || null;
  if (!span) {
    span = el("span", "a-note");
    const meta = head.querySelector(".meta");
    // Beside the line count, before the time and the chevron.
    if (meta && meta.nextSibling) head.insertBefore(span, meta.nextSibling);
    else head.appendChild(span);
  }
  span.textContent = words;
}

/**
 * Fold `text` into the turn's last cell card when it is wholly a finished
 * cell's note and that card is where it belongs. True when it was folded (the
 * caller then shows no prose for it); false leaves it to be shown as prose.
 */
export function foldCellNote(wrap: Element | null | undefined, text: string): boolean {
  const note = finishedCellNote(text);
  if (!note) return false;
  const card = cellNoteTarget(wrap);
  if (!card) return false;
  applyCellNote(card, note);
  return true;
}
