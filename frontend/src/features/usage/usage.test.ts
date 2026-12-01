import { afterEach, describe, expect, it, vi } from "vitest";

// G-128: there was no usage page. Settings -> Usage shows seven or thirty
// days of model calls by day, session and model, with new input, cached
// input and output as separate columns, from `GET /usage`.

const sent = vi.hoisted(() => [] as string[]);
vi.mock("../customize/api", () => ({
  api: vi.fn(async (path: string) => {
    sent.push(path);
    return {};
  }),
  apiErrorText: (e: unknown) => String(e),
}));

import { UsageBody } from "../../components/customize/UsageTab";
import { custTabLabel, CUST_TABS, OPERATOR_TABS } from "../customize/tabs";
import { formatCount, readUsage, sanitizeUsage, totalTokens, tzOffsetMinutes } from "./usage";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

/** Expand function components (none of these use hooks) into plain elements. */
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
  if (Array.isArray(node)) return node.map(textOf).join("|");
  return textOf((node as VNode).props?.children);
}

const RAW = {
  days_range: 7,
  scope: "all_sessions",
  total: { calls: 5, fresh_input: 2700, cached_input: 600, output: 180, reasoning: 40, unknown_calls: 1 },
  days: [
    { day: "2026-11-30", calls: 2, fresh_input: 2000, cached_input: 0, output: 100 },
    { day: "2026-12-01", calls: 3, fresh_input: 700, cached_input: 600, output: 80 },
  ],
  sessions: [
    { session_id: "f1", name: "Titration fit", project_id: "p1", calls: 2, fresh_input: 2400, cached_input: 600, output: 150 },
    { session_id: "f2", name: "", project_id: "p1", deleted: true, calls: 3, fresh_input: 300, cached_input: 0, output: 30 },
  ],
  models: [{ model: "model-a", calls: 5, fresh_input: 2700, cached_input: 600, output: 180 }],
};

afterEach(() => {
  sent.length = 0;
});

describe("usage page data (G-128)", () => {
  it("keeps the three token kinds apart and counts nothing negative", () => {
    const report = sanitizeUsage({ ...RAW, total: { ...RAW.total, output: -5 } });
    expect(report.total).toMatchObject({ fresh_input: 2700, cached_input: 600, output: 0, unknown_calls: 1 });
    expect(report.sessions[1]!.deleted).toBe(true);
    expect(totalTokens(sanitizeUsage(RAW).total)).toBe(3480);
    expect(formatCount(950)).toBe("950");
    expect(formatCount(12_345)).toBe("12k");
    expect(formatCount(1_234)).toBe("1.2k");
    expect(formatCount(4_100_000)).toBe("4.1M");
  });

  it("asks for the range and the local day boundary", async () => {
    await readUsage(30);
    expect(sent).toEqual([`/usage?days=30&tz=${tzOffsetMinutes()}`]);
  });

  it("is a Settings tab everyone has, not an operator's page", () => {
    expect(CUST_TABS).toContain("usage");
    expect(OPERATOR_TABS.has("usage")).toBe(false);
    expect(custTabLabel("usage")).toBe("Usage");
  });
});

describe("Settings -> Usage (G-128)", () => {
  const tree = expand(UsageBody({ report: sanitizeUsage(RAW) }));

  it("shows totals with new input, cached input and output apart", () => {
    const totals = all(tree, (n) => !!n.props && "data-usage-totals" in n.props)[0]!;
    const text = textOf(totals);
    expect(text).toContain("New input");
    expect(text).toContain("Cached input");
    expect(text).toContain("Output");
    expect(text).toContain("2.7k");
    expect(textOf(tree)).toContain("1 model calls did not report their usage");
  });

  it("has a table by day, by session and by model, each with the split columns", () => {
    const tables = all(tree, (n) => n.type === "table");
    expect(tables).toHaveLength(3);
    for (const table of tables) {
      const heads = all(table, (n) => n.type === "thead")[0]!;
      expect(textOf(heads).split("|").filter(Boolean).slice(1)).toEqual(["Model calls", "New input", "Cached input", "Output"]);
    }
    expect(textOf(tables[0])).toContain("2026-12-01");
    const sessions = textOf(tables[1]);
    expect(sessions).toContain("Titration fit");
    expect(sessions).toContain("Deleted session");
    // A deleted session is not a link; a live one is a button.
    expect(all(tables[1], (n) => n.type === "button")).toHaveLength(1);
    expect(textOf(tables[2])).toContain("model-a");
  });

  it("says when the range has no calls", () => {
    const empty = expand(UsageBody({ report: sanitizeUsage({ total: { calls: 0 } }) }));
    expect(textOf(empty)).toBe("No model calls in this range.");
  });
});
