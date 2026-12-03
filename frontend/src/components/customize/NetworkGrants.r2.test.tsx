import { beforeEach, describe, expect, it, vi } from "vitest";

// R2-14: since R1-NET-13 the server's scope "session" is two things. A saved
// rule for one session names its rule (`rule_scope`, `rule_id`); an approval
// given to one session with no rule saved has neither, and lasts until the
// server stops. Settings -> Network listed the second under "Saved rules for
// one session". Rendered without a DOM, as NetworkGrants.r1.test.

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
// The rows GET /network/settings answers after R1-NET-13, as the server writes them.
const APPROVED = {
  host: "www.iana.org",
  scope: "session",
  source: "request_network_access",
  granted_at: 1764700000,
  root_frame_id: "f-5fa557b6acb4",
  revoke: { method: "DELETE", path: "/network/grants/www.iana.org" },
};
const RULE = {
  host: "api.example.net",
  scope: "session",
  rule_scope: "conversation",
  source: "permission rule",
  rule_id: "perm_a",
  root_frame_id: "f-5fa557b6acb4",
  revoke: { method: "DELETE", path: "/permissions/perm_a" },
};

function render(grants: unknown): Node[] {
  hookCursor = 0;
  const state = readNetworkSettings({ egress: EGRESS, grants })!;
  return walk(NetworkGrants({ grants: state.grants, onSaved: () => undefined }));
}

const group = (tree: Node[], name: string) => tree.find((node) => node.props?.["data-grant-scope"] === name);

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
});

describe("R2-14: a session's approval is not listed as a saved rule", () => {
  it("lists an approval with no rule behind it under its own words", () => {
    const tree = render([APPROVED, RULE]);
    const approved = group(tree, "session_grant");
    const rules = group(tree, "session");
    expect(text(approved)).toContain("Approved for one session, until the server stops");
    expect(text(approved)).toContain("www.iana.org");
    expect(text(approved)).not.toContain("Saved rules");
    expect(text(rules)).toContain("Saved rules for one session");
    expect(text(rules)).toContain("api.example.net");
    expect(text(rules)).not.toContain("www.iana.org");
  });

  it("keeps each row's own revoke route", () => {
    const tree = render([APPROVED, RULE]);
    const hosts = tree.filter((node) => node.props?.["data-grant-host"]);
    expect(hosts.map((node) => node.props!["data-grant-host"])).toEqual(["www.iana.org", "api.example.net"]);
    for (const row of hosts) {
      const button = walk(row.props?.children).find((node) => node.type === "button");
      expect(text(button)).toBe("Revoke");
    }
  });

  it("says nothing of the group when no session was approved", () => {
    expect(group(render([RULE]), "session_grant")).toBeUndefined();
  });
});
