import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// R3-NET-8: a row listed as a grant whose host a saved deny rule closes
// (`closed_by_deny: true` in GET /network/settings) says the host cannot be
// reached, instead of reading as one more host in effect.
// R3-NET-9: a 403 on a session's row comes from session control
// (`owner_only`), so the note names the session's owner, not only an
// administrator. Rendered without a DOM, as NetworkGrants.r1.test.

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

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

async function settle(): Promise<void> {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const EGRESS = { mode: "ask", source: "default", env_value: null, modes: ["off", "ask", "allowlist"] };
// As GET /network/settings lists them: one session's approval a deny rule
// closes, and the same session's approval of a host nothing closes.
const CLOSED = {
  host: "denied.example",
  scope: "session",
  source: "request_network_access",
  effect: "grant",
  root_frame_id: "f-a",
  closed_by_deny: true,
  revoke: { method: "DELETE", path: "/frames/f-a/network-grants/denied.example" },
};
const OPEN = {
  ...CLOSED,
  host: "open.example",
  closed_by_deny: undefined,
  revoke: { method: "DELETE", path: "/frames/f-a/network-grants/open.example" },
};

function render(grants: unknown): Node[] {
  hookCursor = 0;
  const state = readNetworkSettings({ egress: EGRESS, grants })!;
  return walk(NetworkGrants({ grants: state.grants, onSaved: () => undefined }));
}

const rowOf = (tree: Node[], host: string) => tree.find((node) => node.props?.["data-grant-host"] === host);
const buttonOf = (row: Node | undefined) => (row ? walk(row.props?.children).find((node) => node.type === "button") : undefined);
const status = (tree: Node[]) => tree.find((node) => node.props?.role === "status");

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  mocks.fetch.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("R3-NET-8: a grant a deny rule closes says it cannot be reached", () => {
  it("marks the closed row and leaves an open one as it was", () => {
    const tree = render([CLOSED, OPEN]);
    const closed = rowOf(tree, "denied.example")!;
    expect(text(closed).replace(/\s+/g, " ").trim()).toBe(
      "denied.example A deny rule closes this host; it cannot be reached now Revoke",
    );
    expect(walk(closed.props?.children).some((node) => node.props?.["data-grant-closed"] !== undefined)).toBe(true);
    const open = rowOf(tree, "open.example")!;
    expect(text(open).replace(/\s+/g, " ").trim()).toBe("open.example Revoke");
    expect(walk(open.props?.children).some((node) => node.props?.["data-grant-closed"] !== undefined)).toBe(false);
  });

  it("reads only a true flag: an older daemon's row is not marked", () => {
    const state = readNetworkSettings({ egress: EGRESS, grants: [{ ...CLOSED, closed_by_deny: "yes" }, OPEN] })!;
    expect(state.grants!.map((row) => row.closedByDeny)).toEqual([false, false]);
  });
});

describe("R3-NET-9: a refused revoke names who can do it", () => {
  async function refusedWith(code: string): Promise<string> {
    mocks.fetch
      .mockImplementationOnce(() => Promise.resolve(response({ error: "refused", code, status: 403 }, 403)))
      .mockImplementationOnce(() => Promise.resolve(response({ egress: EGRESS, grants: [OPEN] })));
    const tree = render([OPEN]);
    (buttonOf(rowOf(tree, "open.example"))!.props!.onClick as () => void)();
    await settle();
    expect(String(mocks.fetch.mock.calls[0]![0])).toMatch(/\/frames\/f-a\/network-grants\/open\.example$/);
    const note = status(render([OPEN]))!;
    expect(String(note.props!.class)).toContain("err");
    return text(note);
  }

  it("a session's row refused by session control names the session's owner", async () => {
    expect(await refusedWith("owner_only")).toBe(
      "Only this session's owner or an administrator can revoke this grant.",
    );
  });

  it("an instance-wide refusal still names an administrator", async () => {
    expect(await refusedWith("admin_only")).toBe("You may not revoke this grant. Ask an administrator.");
  });
});
