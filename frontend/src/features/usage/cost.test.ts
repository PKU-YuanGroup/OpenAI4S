import { describe, expect, it, vi } from "vitest";

// G-129: no cost was shown anywhere. Settings -> Models takes the user's own
// price per million new-input, cached-input and output tokens per model;
// the Usage page (and only it) shows an estimated cost for those models,
// called an estimate, and says how many calls it could not price.

const sent = vi.hoisted(() => [] as Array<{ path: string; body: unknown }>);
vi.mock("../customize/api", () => ({
  api: vi.fn(async (path: string, init?: RequestInit) => {
    sent.push({ path, body: init?.body ? JSON.parse(String(init.body)) : null });
    return { currency: "CNY", models: { "m-1": { input: 2, output: 8 } }, known_models: ["m-1", "m-2"] };
  }),
  apiErrorText: String,
}));

import { UsageBody } from "../../components/customize/UsageTab";
import { draftsOf } from "../../components/customize/ModelPrices";
import { pricesBody, sanitizePrices, savePrices } from "./prices";
import { formatCost, sanitizeUsage } from "./usage";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function expand(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(expand);
  if (!node || typeof node !== "object") return node;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return expand((vnode.type as (p: unknown) => unknown)(vnode.props));
  return { ...vnode, props: { ...vnode.props, children: expand(vnode.props?.children) } };
}

function all(node: unknown, match: (n: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) all(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (match(vnode)) out.push(vnode);
  return all(vnode.props?.children, match, out);
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).filter(Boolean).join("|");
  return textOf((node as VNode).props?.children);
}

const BASE = {
  total: { calls: 3, fresh_input: 400_000, cached_input: 600_000, output: 100_000 },
  days: [{ day: "2026-12-01", calls: 3, fresh_input: 400_000, cached_input: 600_000, output: 100_000 }],
  sessions: [{ session_id: "f1", name: "S", project_id: "p", calls: 3, fresh_input: 1, cached_input: 1, output: 1 }],
  models: [{ model: "m-1", calls: 3, fresh_input: 1, cached_input: 1, output: 1 }],
};

describe("estimated cost on the Usage page (G-129)", () => {
  it("shows no cost until a price was entered, and says where to enter one", () => {
    const tree = expand(UsageBody({ report: sanitizeUsage(BASE) }));
    expect(all(tree, (n) => n.type === "th").map(textOf)).not.toContain("Estimated cost");
    const note = all(tree, (n) => !!n.props && "data-usage-cost-note" in n.props)[0]!;
    expect(textOf(note)).toMatch(/Settings → Models/);
  });

  it("shows the estimate, its currency and the unpriced calls when prices exist", () => {
    const report = sanitizeUsage({
      ...BASE,
      total: { ...BASE.total, cost: 1.9, unpriced_calls: 1 },
      days: [{ ...BASE.days[0], cost: 1.9, unpriced_calls: 1 }],
      cost_estimate: { currency: "USD", priced_models: ["m-1"] },
    });
    const tree = expand(UsageBody({ report }));
    const totals = all(tree, (n) => !!n.props && "data-usage-totals" in n.props)[0]!;
    expect(textOf(totals)).toContain("Estimated cost|USD 1.90");
    // A cost column in every table.
    for (const table of all(tree, (n) => n.type === "table")) {
      expect(textOf(all(table, (n) => n.type === "thead")[0])).toMatch(/Estimated cost$/);
    }
    const note = textOf(all(tree, (n) => !!n.props && "data-usage-cost-note" in n.props)[0]);
    expect(note).toMatch(/^An estimate from the prices entered in Settings → Models \(USD\), not a bill/);
    expect(note).toContain("1 calls of models without a price");
    expect(formatCost(0.01234, "CNY")).toBe("CNY 0.0123");
  });

  it("keeps a malformed estimate out", () => {
    const report = sanitizeUsage({ ...BASE, cost_estimate: { currency: "dollars" }, total: { ...BASE.total, cost: -1 } });
    expect(report.cost_estimate).toBeNull();
    expect(report.total.cost).toBeUndefined();
  });
});

describe("prices in Settings -> Models (G-129)", () => {
  it("turns the typed rows into prices, or names the first problem", () => {
    expect(
      pricesBody("usd", [
        { model: " m-1 ", input: "2", cached: "", output: "8" },
        { model: "", input: "", cached: "", output: "" },
        { model: "m-2", input: "0.5", cached: "0.1", output: "1" },
      ]),
    ).toEqual({
      body: { currency: "USD", models: { "m-1": { input: 2, output: 8 }, "m-2": { input: 0.5, cached: 0.1, output: 1 } } },
    });
    expect(pricesBody("USD", [{ model: "", input: "1", cached: "", output: "1" }])).toEqual({ problem: "model" });
    expect(pricesBody("USD", [{ model: "m", input: "1", cached: "", output: "" }])).toEqual({ problem: "required" });
    expect(pricesBody("USD", [{ model: "m", input: "-1", cached: "", output: "1" }])).toEqual({ problem: "number" });
  });

  it("saves through PUT /usage/prices and shows what the server kept", async () => {
    const table = await savePrices("cny", [{ model: "m-1", input: "2", cached: "", output: "8" }]);
    expect(sent.at(-1)).toEqual({
      path: "/usage/prices",
      body: { currency: "CNY", models: { "m-1": { input: 2, output: 8 } } },
    });
    expect(table.currency).toBe("CNY");
    expect(draftsOf(table)).toEqual([{ model: "m-1", input: "2", cached: "", output: "8" }]);
    expect(draftsOf(sanitizePrices({}))).toEqual([{ model: "", input: "", cached: "", output: "" }]);
  });
});
