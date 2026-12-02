/**
 * G-128: the personal Usage page's data (`GET /usage?days=7|30&tz=`).
 *
 * The server sums the model calls it already recorded, by day, session and
 * model, with new input, cached input and output apart. Here the answer is
 * sanitized and the numbers are worded; no figure is invented on this side.
 */

import { api } from "../customize/api";

export type UsageBucket = {
  calls: number;
  fresh_input: number;
  cached_input: number;
  output: number;
  reasoning: number;
  unknown_calls: number;
  /** G-129: the estimate over the calls a price was entered for. */
  cost?: number;
  unpriced_calls?: number;
};

export type UsageDay = UsageBucket & { day: string };
export type UsageModel = UsageBucket & { model: string };
/**
 * H-57: what the calls were spent on. `unattributed` is an agent call
 * recorded before calls carried a purpose; `other` one that named none.
 */
export type UsagePurpose = UsageBucket & { purpose: string };
export type UsageSession = UsageBucket & {
  session_id: string;
  name: string;
  project_id: string;
  deleted: boolean;
};

export type UsageReport = {
  days_range: number;
  scope: "own_sessions" | "all_sessions";
  total: UsageBucket;
  days: UsageDay[];
  sessions: UsageSession[];
  models: UsageModel[];
  /** H-57: the same calls, by purpose (empty from an older server). */
  purposes: UsagePurpose[];
  /** G-129: present only when some model has a price the user entered. */
  cost_estimate: { currency: string; priced_models: string[] } | null;
};

export const USAGE_RANGES = [7, 30] as const;
export type UsageRange = (typeof USAGE_RANGES)[number];

function count(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function bucket(raw: unknown): UsageBucket {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const out: UsageBucket = {
    calls: count(row.calls),
    fresh_input: count(row.fresh_input),
    cached_input: count(row.cached_input),
    output: count(row.output),
    reasoning: count(row.reasoning),
    unknown_calls: count(row.unknown_calls),
  };
  const cost = Number(row.cost);
  if (row.cost != null && Number.isFinite(cost) && cost >= 0) {
    out.cost = cost;
    out.unpriced_calls = count(row.unpriced_calls);
  }
  return out;
}

function rows(raw: unknown): Record<string, unknown>[] {
  return Array.isArray(raw)
    ? raw.filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
    : [];
}

export function sanitizeUsage(raw: unknown): UsageReport {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return {
    days_range: count(row.days_range) || 7,
    scope: row.scope === "own_sessions" ? "own_sessions" : "all_sessions",
    total: bucket(row.total),
    days: rows(row.days).map((item) => ({ ...bucket(item), day: text(item.day) })),
    sessions: rows(row.sessions).map((item) => ({
      ...bucket(item),
      session_id: text(item.session_id),
      name: text(item.name),
      project_id: text(item.project_id),
      deleted: item.deleted === true,
    })),
    models: rows(row.models).map((item) => ({ ...bucket(item), model: text(item.model) })),
    purposes: rows(row.purposes).map((item) => ({ ...bucket(item), purpose: text(item.purpose) || "other" })),
    cost_estimate: costEstimate(row.cost_estimate),
  };
}

function costEstimate(raw: unknown): UsageReport["cost_estimate"] {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  const currency = text(row.currency);
  if (!/^[A-Z]{3}$/.test(currency)) return null;
  const priced = Array.isArray(row.priced_models) ? row.priced_models.map(text).filter(Boolean) : [];
  return { currency, priced_models: priced };
}

/** An estimated amount: two decimals, or four below one unit. */
export function formatCost(amount: number, currency: string): string {
  const digits = amount > 0 && amount < 1 ? 4 : 2;
  return currency + " " + amount.toFixed(digits);
}

/** Minutes east of UTC, as the server's day boundaries want them. */
export function tzOffsetMinutes(date: Date = new Date()): number {
  return -date.getTimezoneOffset();
}

export async function readUsage(days: UsageRange): Promise<UsageReport> {
  return sanitizeUsage(await api(`/usage?days=${days}&tz=${tzOffsetMinutes()}`));
}

/** Every token the bucket counts: new input, cached input and output. */
export function totalTokens(row: UsageBucket): number {
  return row.fresh_input + row.cached_input + row.output;
}

/** A token count in a few characters: 950, 12.3k, 4.1M. */
export function formatCount(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return (n / 1000).toFixed(n < 10_000 ? 1 : 0).replace(/\.0$/, "") + "k";
  return (n / 1_000_000).toFixed(n < 10_000_000 ? 1 : 0).replace(/\.0$/, "") + "M";
}
