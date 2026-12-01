/**
 * G-107: under an answer whose work looks reusable, a chip offers to save it
 * as a Skill.
 *
 * The server marks such an answer with `skill_suggestion` (the model said
 * `reusable`, or the turn ran several cells over input files): on the stored
 * row for a reload and as a `skill_suggestion` event live. The chip opens the
 * existing "Save as skill" editor, prefilled from the session; nothing is
 * saved until the person saves it there.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import "./skillSuggestion.css";

const COPY: CopyTable = {
  en: {
    "skillSuggestion.lead": "This looks reusable.",
    "skillSuggestion.action": "Save as a skill",
    "skillSuggestion.title": "Opens the skill editor prefilled from this session. Nothing is saved until you save it there.",
  },
  zh: {
    "skillSuggestion.lead": "这套流程看起来可以复用。",
    "skillSuggestion.action": "保存为技能",
    "skillSuggestion.title": "打开技能编辑器，内容按本会话预填。在编辑器里保存之前不会保存任何东西。",
  },
};

export const skillSuggestionT = copyLookup(COPY);

let saver: (() => void) | null = null;

/** The Save as skill flow (`sessions/actions.ts` registers it). */
export function setSkillSaver(fn: (() => void) | null): void {
  saver = fn;
}

export function isSkillSuggestion(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const reason = (value as { reason?: unknown }).reason;
  return reason === "model" || reason === "repeatable";
}

/** The chip, or null when ``value`` is not a suggestion. */
export function skillSuggestionChip(value: unknown): HTMLElement | null {
  if (!isSkillSuggestion(value) || typeof document === "undefined") return null;
  const chip = document.createElement("div");
  chip.className = "skill-suggestion";
  const lead = document.createElement("span");
  lead.className = "skill-suggestion-lead";
  lead.textContent = skillSuggestionT("skillSuggestion.lead");
  const button = document.createElement("button");
  button.setAttribute("type", "button");
  button.className = "outline-btn small";
  button.textContent = skillSuggestionT("skillSuggestion.action");
  button.title = skillSuggestionT("skillSuggestion.title");
  button.dataset.action = "save-as-skill-suggestion";
  button.onclick = () => saver?.();
  chip.appendChild(lead);
  chip.appendChild(button);
  return chip;
}

type HostLike = { querySelectorAll(selector: string): ArrayLike<Element> } | null;

/** Live: the chip goes under the newest answer of the open transcript. */
export function showSkillSuggestion(value: unknown, host: HostLike): boolean {
  if (!host) return false;
  const rows = Array.from(host.querySelectorAll(":scope > .msg.assistant"));
  const last = rows[rows.length - 1] as HTMLElement | undefined;
  if (!last || last.querySelector(".skill-suggestion")) return false;
  const chip = skillSuggestionChip(value);
  if (!chip) return false;
  last.appendChild(chip);
  return true;
}
