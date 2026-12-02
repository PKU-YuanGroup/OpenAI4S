import { describe, expect, it, vi } from "vitest";

// H-57: the Usage page could not say what the tokens were spent on. The server
// now splits every metered call by purpose; the page shows that split as its
// own table, beside (not instead of) the day, session and model tables, and a
// call of unknown purpose stays visible as "Other" / "Unattributed".

vi.mock("../customize/api", () => ({ api: vi.fn(), apiErrorText: String }));

import { UsageBody, purposeLabel } from "../../components/customize/UsageTab";
import { sanitizeUsage } from "./usage";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function expand(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(expand);
  if (!node || typeof node !== "object") return node;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return expand((vnode.type as (p: unknown) => unknown)(vnode.props));
  return { ...vnode, props: { ...vnode.props, children: expand(vnode.props?.children) } };
}

function findAll(node: unknown, match: (n: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) findAll(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (match(vnode)) out.push(vnode);
  findAll(vnode.props?.children, match, out);
  return out;
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("|");
  return textOf((node as VNode).props?.children);
}

const row = (extra: Record<string, unknown>) => ({
  calls: 1,
  fresh_input: 100,
  cached_input: 0,
  output: 10,
  ...extra,
});

describe("usage by purpose (H-57)", () => {
  it("lists every purpose the server returned, unknown ones included", () => {
    const report = sanitizeUsage({
      total: row({ calls: 4, fresh_input: 400, output: 40 }),
      days: [],
      sessions: [],
      models: [],
      purposes: [
        row({ purpose: "agent" }),
        row({ purpose: "title" }),
        row({ purpose: "unattributed" }),
        row({ purpose: "" }),
        row({ purpose: "brand_new_kind" }),
      ],
    });
    const rows = findAll(expand(UsageBody({ report })), (n) => !!n.props && "data-usage-purpose" in n.props);
    expect(rows.map((n) => n.props?.["data-usage-purpose"])).toEqual([
      "agent",
      "title",
      "unattributed",
      "other",
      "brand_new_kind",
    ]);
    const labels = rows.map((n) => textOf(n).split("|")[0]);
    expect(labels).toEqual([
      "Agent turns",
      "Session titles",
      "Unattributed (recorded earlier)",
      "Other",
      "brand_new_kind",
    ]);
  });

  it("keeps the page as it was for a server without purposes", () => {
    const report = sanitizeUsage({ total: row({}), days: [], sessions: [], models: [] });
    expect(report.purposes).toEqual([]);
    const rows = findAll(expand(UsageBody({ report })), (n) => !!n.props && "data-usage-purpose" in n.props);
    expect(rows).toEqual([]);
  });

  it("names each purpose in both languages", () => {
    expect(purposeLabel("review_recheck")).toBe("Review re-check");
    expect(purposeLabel("memory")).toBe("Memory capture");
  });
});
