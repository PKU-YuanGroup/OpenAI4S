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
};

export type UsageDay = UsageBucket & { day: string };
export type UsageModel = UsageBucket & { model: string };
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
  return {
    calls: count(row.calls),
    fresh_input: count(row.fresh_input),
    cached_input: count(row.cached_input),
    output: count(row.output),
    reasoning: count(row.reasoning),
    unknown_calls: count(row.unknown_calls),
  };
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
  };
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
