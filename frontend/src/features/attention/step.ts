/**
 * G-34: what a needs-you card is stuck on, and how long it has waited.
 *
 * "Stuck at: Fetch a web page: eutils.ncbi.nlm.nih.gov · waiting 9m". The
 * step comes from the item's `step` (a pending approval's tool and, where the
 * server judged it safe, a host or program name) or, for the other decision
 * kinds, from the kind and state themselves. The wait is measured from the
 * item's `updated_at`, which for an approval is when it was asked.
 */
import { LANG } from "../../i18n/runtime";
import { publicText } from "../scrub/scrub";
import { attentionT } from "./copy";
import type { AttentionSourceKind } from "./types";

/** R1-UIC-5: `askedByApp` is the daemon's mark on the app's own question. */
export type AttentionStep = { tool: string; target: string | null; askedByApp?: true };

const TOOL_RE = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,39}$/;

/** The server's `step`, or null for anything else (an old daemon sends none). */
export function parseStep(value: unknown): AttentionStep | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  const tool = typeof row.tool === "string" ? row.tool.trim() : "";
  if (!TOOL_RE.test(tool)) return null;
  const target = publicText(row.target, 80) || null;
  // The board parses a page, then its items again into cards: keep the mark
  // through the second pass.
  const app = row.asked_by_app === true || row.askedByApp === true;
  return app ? { tool, target, askedByApp: true } : { tool, target };
}

/** The tool as a person would say it; an unknown tool keeps its own name. */
export function toolLabel(tool: string): string {
  const key = "attention.step.tool." + tool;
  const label = attentionT(key);
  return label !== key ? label : tool;
}

/** The step a card of this kind is stuck on. */
export function stepLabel(kind: AttentionSourceKind, state: string, step: AttentionStep | null): string {
  if (kind === "approval") {
    if (!step) return attentionT("attention.step.approval");
    const tool = toolLabel(step.tool);
    return step.target ? attentionT("attention.step.withTarget", tool, step.target) : tool;
  }
  if (kind === "question") {
    // H-87: what the question is about, when the server could say it safely.
    return step && step.target
      ? attentionT("attention.step.questionAbout", step.target)
      : attentionT("attention.step.question");
  }
  if (kind === "recovery") {
    return attentionT(state === "partial" ? "attention.step.recoveryPartial" : "attention.step.recoveryFailed");
  }
  if (kind === "blocked") return attentionT("attention.step.viewOnly");
  if (kind === "compute") return attentionT("attention.step.compute");
  return "";
}

/** How long since `ms`: "<1m", "9m", "2h 5m", "3d" (or the Chinese words). */
export function waitedFor(ms: number, now = Date.now()): string {
  if (!ms) return "";
  const minutes = Math.max(0, Math.floor((now - ms) / 60_000));
  const zh = LANG === "zh";
  if (minutes < 1) return zh ? "不到 1 分钟" : "<1m";
  if (minutes < 60) return zh ? `${minutes} 分钟` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) {
    const rest = minutes % 60;
    if (zh) return rest ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
    return rest ? `${hours}h ${rest}m` : `${hours}h`;
  }
  const days = Math.floor(hours / 24);
  return zh ? `${days} 天` : `${days}d`;
}

/** The card's line: "Stuck at: <step> · waiting <for>", or "" for progress kinds. */
export function stuckLine(step: string, waited: string): string {
  if (!step) return "";
  return waited ? attentionT("attention.step.line", step, waited) : attentionT("attention.step.lineNoTime", step);
}
