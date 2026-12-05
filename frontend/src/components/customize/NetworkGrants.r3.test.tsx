import { beforeEach, describe, expect, it, vi } from "vitest";

// R3-NET-2: a rule written for every tool (`*`) answers the network request
// card like any other tool's, so GET /network/settings lists it as a rule
// that approves without asking. Its row says it is a rule for every tool:
// revoking it here makes every other tool ask again too. Rendered without a
// DOM, as NetworkGrants.r2.test.

const hookState: unknown[] = [];
let hookCursor = 0;

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push(initial);
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] = value;
      },
    ];
  },
  useRef: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push({ current: initial });
    return hookState[index];
  },
}));

vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string) => key,
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));

import { NetworkGrants, readNetworkSettings } from "./NetworkSettings";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function walk(node: unknown, out: Node[] = []): Node[] {
  if (Array.isArray(node)) {
    node.forEach((child) => walk(child, out));
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const current = node as Node;
  if (typeof current.type === "function") {
    walk((current.type as (p: unknown) => unknown)(current.props), out);
    return out;
  }
  out.push(current);
  walk(current.props?.children, out);
  return out;
}

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join(" ");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  const current = node as Node;
  if (typeof current.type === "function") return text((current.type as (p: unknown) => unknown)(current.props));
  return text(current.props?.children);
}

const EGRESS = { mode: "ask", source: "default", env_value: null, modes: ["off", "ask", "allowlist"] };
// As GET /network/settings lists them (R3-NET-2).
const EVERY_TOOL = {
  host: "*",
  scope: "saved_rule",
  rule_scope: "global",
  tool: "*",
  source: "permission rule",
  effect: "auto_approve",
  rule_id: "perm_e",
  revoke: { method: "DELETE", path: "/permissions/perm_e" },
};
const EVERY_REQUEST = {
  ...EVERY_TOOL,
  tool: "request_network_access",
  rule_id: "perm_f",
  revoke: { method: "DELETE", path: "/permissions/perm_f" },
};

function render(grants: unknown): Node[] {
  hookCursor = 0;
  const state = readNetworkSettings({ egress: EGRESS, grants })!;
  return walk(NetworkGrants({ grants: state.grants, onSaved: () => undefined }));
}

const rowsOf = (tree: Node[], name: string) =>
  walk(tree.find((node) => node.props?.["data-grant-scope"] === name)?.props?.children)
    .filter((node) => node.props?.["data-grant-host"])
    .map((node) => text(node).replace(/\s+/g, " ").trim());

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
});

// R6-REV-6: a rule whose tool is a glob this tool's name matches answers the
// card as well, and is listed since. Revoking it makes the other tools it
// names ask again, so its row says which tools those are.
const TOOL_GLOB = {
  ...EVERY_TOOL,
  tool: "request_*",
  rule_id: "perm_g",
  revoke: { method: "DELETE", path: "/permissions/perm_g" },
};

describe("R3-NET-2: a rule for every tool is listed as what it does", () => {
  it("is listed among the rules that approve without asking, said to be for every tool", () => {
    const tree = render([EVERY_TOOL, EVERY_REQUEST]);
    expect(rowsOf(tree, "auto_approve")).toEqual([
      "* For every session A rule for every tool; revoked, other tools ask again too Revoke",
      "* For every session Revoke",
    ]);
    expect(tree.find((node) => node.props?.["data-network-grants-empty"] !== undefined)).toBeUndefined();
  });

  it("R6-REV-6: says which tools a rule written for a tool glob is for", () => {
    const tree = render([TOOL_GLOB, EVERY_REQUEST]);
    expect(rowsOf(tree, "auto_approve")).toEqual([
      "* For every session A rule for every tool named like request_*; revoked, those tools ask again too Revoke",
      "* For every session Revoke",
    ]);
  });

  it("R6-REV-6: a row with no tool, as an approval has none, says nothing about tools", () => {
    const tree = render([{ host: "a.example", scope: "process", effect: "grant", revoke: null }]);
    expect(rowsOf(tree, "process")).toEqual(["a.example"]);
  });
});
