/**
 * H-30: a finished cell's card head ends with what it printed.
 *
 * The head read "title · 20 output lines · 0:03": to learn what a cell found,
 * every card had to be opened, so a 20-cell run could not be scanned. A cell
 * that ended well now shows its last printed line, a failed one the exception
 * headline ("ZeroDivisionError: division by zero", R's "Error in f() : …"),
 * each cut to about 60 characters with the whole line in the title. Live, from
 * `notebook_cell_finished`; on reopen, from the execution-log record: the
 * same fields, so both ends of a turn read the same.
 *
 * A stopped or declined cell gets none: its meta already says how it ended,
 * and a refusal's raw text is not the cell's output.
 */

import { LIVE_OUTPUT_TRUNCATION } from "../stream/cap";
import { el } from "./dom";

/** About 60 characters, the ellipsis included. */
export const DIGEST_CHARS = 60;

/** An exception's own line: `ValueError: …`, `pkg.HostError: …`, R's `Error in …` / `Error: …`. */
const HEADLINE = /^(?:[A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit)\b|Error\b)/;

/** R1-UIA-3: colour and cursor codes (CSI sequences), which a terminal does not print. */
const TERMINAL_CODES = /\x1b\[[0-9;?]*[ -/]*[@-~]/g;

/**
 * The lines a terminal would leave on screen: no colour codes, and of a line
 * redrawn with "\r" (a progress bar) its last non-blank state (R1-UIA-3).
 */
function nonEmptyLines(text: unknown): string[] {
  return String(text || "")
    .replace(LIVE_OUTPUT_TRUNCATION, "")
    .replace(TERMINAL_CODES, "")
    .split(/\r?\n/)
    .map((line) => line.split("\r").map((part) => part.trim()).filter(Boolean).pop() || "")
    .filter(Boolean);
}

/** The exception's type and message: the last headline line, else the last line. */
export function errorHeadline(error: unknown): string {
  const lines = nonEmptyLines(error);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i] as string;
    if (HEADLINE.test(line)) return line;
  }
  return lines[lines.length - 1] || "";
}

/** One line, whitespace collapsed, cut by characters (not UTF-16 units) to `max`. */
export function clipDigest(text: string, max = DIGEST_CHARS): string {
  const chars = Array.from(text.replace(/\s+/g, " ").trim());
  if (chars.length <= max) return chars.join("");
  return chars.slice(0, max - 1).join("").trimEnd() + "…";
}

/**
 * What the head says a cell produced, by the state its card settled in: the
 * last line it printed when it succeeded, the exception headline when it
 * failed, nothing otherwise.
 */
export function outputDigest(state: string, cell: { stdout?: unknown; error?: unknown }): string {
  if (state === "failed") return errorHeadline(cell.error);
  if (state !== "ok") return "";
  const lines = nonEmptyLines(cell.stdout);
  return lines[lines.length - 1] || "";
}

/** Put the digest on `card`'s head, after its line count; none removes it. Idempotent. */
export function paintDigest(card: HTMLElement, full: string): void {
  const head = card.querySelector(".a-head") as HTMLElement | null;
  if (!head) return;
  let span = head.querySelector(".a-digest") as HTMLElement | null;
  if (!full) {
    span?.remove();
    return;
  }
  if (!span) {
    span = el("span", "a-digest");
    // After the line count and the H-25 "· N artifacts", whichever came first.
    const anchor = head.querySelector(".a-artifacts") || head.querySelector(".meta");
    if (anchor && anchor.nextSibling) head.insertBefore(span, anchor.nextSibling);
    else head.appendChild(span);
  }
  span.textContent = clipDigest(full);
  span.title = full;
}

/**
 * What a live card streamed after its code: the output a finish event that
 * carries no `stdout` of its own (an older server) still lets the head digest.
 */
export function streamedOutput(card: HTMLElement): string {
  // H-35: the output has its own block (`cellBody.ts`).
  return String(card.querySelector("pre.a-out")?.textContent || "");
}

/** The digest a settled card's cell earns, painted; a card still running gets none. */
export function digestCard(card: HTMLElement, cell: { stdout?: unknown; error?: unknown }): void {
  paintDigest(card, outputDigest(String(card.dataset.state || ""), cell));
}
