/**
 * G-129: the prices the user enters per model (`GET/PUT /usage/prices`), per
 * million tokens of new input, cached input and output, in one currency. The
 * Usage page turns them into an estimated cost; nothing else shows a cost.
 */

import { api } from "../customize/api";

export type ModelPrice = { input: number; cached: number | null; output: number };

export type PriceTable = {
  currency: string;
  models: Record<string, ModelPrice>;
  known_models: string[];
};

function price(value: unknown): number | null {
  const n = typeof value === "number" ? value : NaN;
  return Number.isFinite(n) && n >= 0 ? n : null;
}

export function sanitizePrices(raw: unknown): PriceTable {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const currency = typeof row.currency === "string" && /^[A-Z]{3}$/.test(row.currency) ? row.currency : "USD";
  const models: Record<string, ModelPrice> = {};
  const raws = row.models && typeof row.models === "object" ? (row.models as Record<string, unknown>) : {};
  for (const [model, value] of Object.entries(raws)) {
    const entry = value && typeof value === "object" ? (value as Record<string, unknown>) : {};
    const input = price(entry.input);
    const output = price(entry.output);
    if (!model || input == null || output == null) continue;
    models[model] = { input, cached: price(entry.cached), output };
  }
  const known = Array.isArray(row.known_models)
    ? row.known_models.filter((item): item is string => typeof item === "string" && !!item)
    : [];
  return { currency, models, known_models: known };
}

export async function readPrices(): Promise<PriceTable> {
  return sanitizePrices(await api("/usage/prices"));
}

/** One editable row: what the user typed, before it is a number. */
export type PriceDraft = { model: string; input: string; cached: string; output: string };

/**
 * The rows as the request body, or the first problem in words: a row needs a
 * model id, an input price and an output price; cached may stay empty.
 */
export function pricesBody(
  currency: string,
  rows: PriceDraft[],
): { body: { currency: string; models: Record<string, Record<string, number>> } } | { problem: string } {
  const models: Record<string, Record<string, number>> = {};
  for (const row of rows) {
    const model = row.model.trim();
    if (!model && !row.input.trim() && !row.output.trim() && !row.cached.trim()) continue;
    if (!model) return { problem: "model" };
    const parse = (text: string): number | null => {
      if (!text.trim()) return null;
      const n = Number(text.trim());
      return Number.isFinite(n) && n >= 0 ? n : NaN;
    };
    const input = parse(row.input);
    const output = parse(row.output);
    const cached = parse(row.cached);
    if (input == null || output == null) return { problem: "required" };
    if (Number.isNaN(input) || Number.isNaN(output) || Number.isNaN(cached as number)) return { problem: "number" };
    models[model] = cached == null ? { input, output } : { input, cached, output };
  }
  return { body: { currency: currency.trim().toUpperCase(), models } };
}

export async function savePrices(currency: string, rows: PriceDraft[]): Promise<PriceTable> {
  const result = pricesBody(currency, rows);
  if ("problem" in result) throw new Error(result.problem);
  return sanitizePrices(
    await api("/usage/prices", { method: "PUT", body: JSON.stringify(result.body) }),
  );
}
