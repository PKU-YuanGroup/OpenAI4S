import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it, vi } from "vitest";

// G-130: the cache share was only in the token chip's hover card, so a run
// with 760k input tokens and one with 3.7M (90% from cache) could not be told
// apart by cost. The chip keeps the owner's design; the Usage page carries the
// split in the open, the share of input read from cache, and a note on how
// cached input is counted and billed.

vi.mock("../customize/api", () => ({ api: vi.fn(), apiErrorText: String }));

import { UsageBody, cacheShare } from "../../components/customize/UsageTab";
import { sanitizeUsage } from "./usage";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function expand(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(expand);
  if (!node || typeof node !== "object") return node;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return expand((vnode.type as (p: unknown) => unknown)(vnode.props));
  return { ...vnode, props: { ...vnode.props, children: expand(vnode.props?.children) } };
}

function find(node: unknown, match: (n: VNode) => boolean): VNode | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, match);
      if (hit) return hit;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const vnode = node as VNode;
  if (match(vnode)) return vnode;
  return find(vnode.props?.children, match);
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("|");
  return textOf((node as VNode).props?.children);
}

const REPORT = sanitizeUsage({
  total: { calls: 40, fresh_input: 370_000, cached_input: 3_330_000, output: 20_000 },
  days: [],
  sessions: [],
  models: [],
});

describe("cached input on the Usage page (G-130)", () => {
  it("states the share of input read from the cache", () => {
    expect(cacheShare({ ...REPORT.total })).toBe("90%");
    expect(cacheShare({ ...REPORT.total, fresh_input: 0, cached_input: 0 })).toBe("–");
    const totals = find(expand(UsageBody({ report: REPORT })), (n) => !!n.props && "data-usage-totals" in n.props);
    const text = textOf(totals);
    expect(text).toContain("Input from cache|90%");
    expect(text).toContain("New input|370k");
    expect(text).toContain("Cached input|3.3M");
  });

  it("explains how cached input is counted and billed", () => {
    const note = find(expand(UsageBody({ report: REPORT })), (n) => !!n.props && "data-usage-footnote" in n.props);
    expect(textOf(note)).toMatch(/Cached input is context sent again/);
    expect(textOf(note)).toMatch(/fraction of the new-input price/);
  });

  it("leaves the token chip as the owner designed it: no cost there", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const chip = readFileSync(join(here, "..", "send", "progress.ts"), "utf8");
    // Its copy strings name no cost, price or currency.
    expect(chip).not.toMatch(/:\s*"[^"\n]*(\bcost|\bprice|\bUSD\b|\$\d|费用|价格|美元)/i);
  });
});
