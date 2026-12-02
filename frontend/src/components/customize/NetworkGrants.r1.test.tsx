import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// R1-UIC-15: Settings -> Network lists the grants in effect
// (`grants` of GET /network/settings) by scope, and each revocable row sends
// its own `revoke` route once, then the settings are read again. Rendered
// without a DOM: hooks are a cursor over an array, as in NetworkSettings.test.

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

const mocks = vi.hoisted(() => ({ fetch: vi.fn() }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string) => key,
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));

import { NetworkGrants, readNetworkSettings, type NetworkSettings } from "./NetworkSettings";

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

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

async function settle(): Promise<void> {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const EGRESS = { mode: "ask", source: "default", env_value: null, modes: ["off", "ask", "allowlist"] };
const GRANTS = [
  { host: "files.example.edu", scope: "process", source: "request_network_access", revoke: { method: "DELETE", path: "/network/grants/files.example.edu" } },
  { host: "api.example.net", scope: "session", rule_scope: "conversation", rule_id: "perm_a", revoke: { method: "DELETE", path: "/permissions/perm_a" } },
  { host: "data.example.org", scope: "saved_rule", rule_scope: "project", rule_id: "perm_b", revoke: { method: "DELETE", path: "/permissions/perm_b" } },
  { host: "cdn.example.com", scope: "once", root_frame_id: "f-1", cell_id: "c-1", revoke: null },
];
const settings = (grants: unknown): NetworkSettings => readNetworkSettings({ egress: EGRESS, grants })!;

let saved: NetworkSettings | null = null;

function render(state: NetworkSettings): Node[] {
  hookCursor = 0;
  return walk(NetworkGrants({ grants: state.grants, onSaved: (next) => (saved = next) }));
}

const rowOf = (tree: Node[], host: string) => tree.find((node) => node.props?.["data-grant-host"] === host);
const buttonOf = (row: Node | undefined) => (row ? walk(row.props?.children).find((node) => node.type === "button") : undefined);
const status = (tree: Node[]) => tree.find((node) => node.props?.role === "status");

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  saved = null;
  mocks.fetch.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("R1-UIC-15: the network grants in effect", () => {
  it("lists them by scope in plain words; a once row has no revoke and ends with its Cell", () => {
    const tree = render(settings(GRANTS));
    const box = tree.find((node) => node.props?.["data-network-grants"] !== undefined);
    expect(box).toBeTruthy();
    const scopes = tree.filter((node) => node.props?.["data-grant-scope"]).map((node) => node.props!["data-grant-scope"]);
    expect(scopes).toEqual(["process", "session", "saved_rule", "once"]);
    const all = text(box);
    expect(all).toContain("Allowed for every session until the server stops");
    expect(all).toContain("Saved rules for one session");
    expect(all).toContain("For one project");
    expect(all).toContain("Allowed once, for a running Cell");
    for (const host of ["files.example.edu", "api.example.net", "data.example.org"]) {
      expect(text(buttonOf(rowOf(tree, host)))).toBe("Revoke");
    }
    const once = rowOf(tree, "cdn.example.com");
    expect(buttonOf(once)).toBeUndefined();
    expect(text(once)).toContain("Ends when that Cell finishes");
  });

  it("sends the row's own route once, then reads the settings again", async () => {
    let answer: (value: Response) => void = () => undefined;
    mocks.fetch
      .mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)))
      .mockImplementationOnce(() => Promise.resolve(response({ egress: EGRESS, grants: GRANTS.slice(0, 2) })));
    let tree = render(settings(GRANTS));
    const press = buttonOf(rowOf(tree, "data.example.org"))!.props!.onClick as () => void;
    press();
    press(); // a second press while the first runs sends nothing
    await settle();
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    const [url, init] = mocks.fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/permissions\/perm_b$/);
    expect(init.method).toBe("DELETE");
    tree = render(settings(GRANTS));
    const busy = buttonOf(rowOf(tree, "data.example.org"))!;
    expect(text(busy)).toBe("Revoking…");
    expect(buttonOf(rowOf(tree, "files.example.edu"))!.props!.disabled).toBe(true);
    answer(response({ ok: true }));
    await settle();
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    expect(String(mocks.fetch.mock.calls[1]![0])).toMatch(/\/network\/settings$/);
    expect(saved!.grants!.map((row) => row.host)).toEqual(["files.example.edu", "api.example.net"]);
    tree = render(settings(GRANTS));
    expect(text(status(tree))).toBe("data.example.org revoked");
    expect(buttonOf(rowOf(tree, "files.example.edu"))!.props!.disabled).toBe(false);
  });

  it("a 403 reads as a sentence, and the list is still read again", async () => {
    mocks.fetch
      .mockImplementationOnce(() =>
        Promise.resolve(response({ error: "admin only", code: "admin_only", status: 403 }, 403)),
      )
      .mockImplementationOnce(() => Promise.resolve(response({ egress: EGRESS, grants: GRANTS })));
    const tree = render(settings(GRANTS));
    (buttonOf(rowOf(tree, "files.example.edu"))!.props!.onClick as () => void)();
    await settle();
    expect(String(mocks.fetch.mock.calls[0]![0])).toMatch(/\/network\/grants\/files\.example\.edu$/);
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    const note = status(render(settings(GRANTS)))!;
    expect(text(note)).toBe("You may not revoke this grant. Ask an administrator.");
    expect(String(note.props!.class)).toContain("err");
  });

  it("an empty list says nothing is allowed beyond the setting; an older daemon shows nothing", () => {
    const empty = render(settings([]));
    expect(text(empty[0])).toContain("Nothing is allowed beyond the saved setting above.");
    expect(empty.some((node) => node.type === "button")).toBe(false);
    hookCursor = 0;
    expect(NetworkGrants({ grants: settings(undefined).grants, onSaved: () => undefined })).toBeNull();
  });
});
