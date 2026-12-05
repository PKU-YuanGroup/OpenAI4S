/**
 * H-87: a Running card's second line -- what the session is doing now.
 *
 * The card said "active now" whatever the turn was doing. `GET /frames` rows
 * of a running session now carry `current_step` (the running Cell, else the
 * host step without a result yet, read from the turn's live window); a turn
 * blocked on the person says what it waits for instead.
 */

import { LANG } from "../../i18n/runtime";
import { stepTitleText } from "../send/step-title";
import type { SessionLike } from "./paging";

/** Feature-local copy: en.ts / zh.ts are generated extracts. */
const COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    thinking: "Working out the next step",
    cell: "Running cell: {0}",
    cellNumbered: "Running analysis · cell {0}",
    approval: "Waiting for your approval",
    approvalFor: "Waiting for your approval: {0}",
    answer: "Waiting for your answer to its question",
  },
  zh: {
    thinking: "正在考虑下一步",
    cell: "正在运行单元：{0}",
    cellNumbered: "正在分析 · 单元 {0}",
    approval: "等你批准",
    approvalFor: "等你批准：{0}",
    answer: "等你回答它的问题",
  },
};

export function runActivityT(key: string, ...args: unknown[]): string {
  const table = COPY[LANG === "zh" ? "zh" : "en"];
  const raw = table[key] ?? COPY.en[key] ?? key;
  return raw.replace(/\{(\d+)\}/g, (m, i) => (args[+i] != null ? String(args[+i]) : m));
}

/** `cell_run.activity_title` for a cell with no leading comment of its own. */
const GENERATED_CELL = /^Running analysis · cell (\d+)$/;

/** The step in the UI's words, or "" when the row names none. */
export function currentStepText(f: SessionLike): string {
  const step = f.current_step;
  const title = step && typeof step.title === "string" ? step.title.trim() : "";
  if (!title) return "";
  if (step && step.kind === "cell") {
    const generated = GENERATED_CELL.exec(title);
    return generated ? runActivityT("cellNumbered", generated[1]) : runActivityT("cell", title);
  }
  return stepTitleText(title);
}

/**
 * What the card's second line says: what the turn waits for when it waits on
 * the person, else its current step, else that the model is choosing one.
 */
export function runCardActivity(f: SessionLike): string {
  const step = currentStepText(f);
  if (f.awaiting_approval) return step ? runActivityT("approvalFor", step) : runActivityT("approval");
  if (f.awaiting_answer) return runActivityT("answer");
  return step || runActivityT("thinking");
}
