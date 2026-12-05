import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// A rule's decision select is controlled. What the DOM shows after a change
// is whatever the next render says -- and without a render, the user's own
// choice, which the server may have refused.

const hooks = vi.hoisted(() => {
  const stores = new Map<string, unknown[]>();
  const effects: Array<() => void> = [];
  let slots: unknown[] = [];
  let cursor = 0;
  let updates = 0;
  return {
    effects,
    updates: () => updates,
    reset() {
      stores.clear();
      effects.length = 0;
      updates = 0;
    },
    begin(key: string) {
      if (!stores.has(key)) stores.set(key, []);
      slots = stores.get(key)!;
      cursor = 0;
    },
    useState(initial: unknown) {
      const store = slots;
      const index = cursor++;
      if (store.length === index) store.push(typeof initial === "function" ? (initial as () => unknown)() : initial);
      return [
        store[index],
        (value: unknown) => {
          updates += 1;
          store[index] = typeof value === "function" ? (value as (prev: unknown) => unknown)(store[index]) : value;
        },
      ];
    },
    useRef(initial: unknown) {
      const index = cursor++;
      if (slots.length === index) slots.push({ current: initial });
      return slots[index];
    },
    useEffect(fn: () => void, deps: unknown[]) {
      const index = cursor++;
      const old = slots[index] as unknown[] | undefined;
      if (old && deps.every((value, i) => value === old[i])) return;
      slots[index] = deps;
      effects.push(() => void fn());
    },
  };
});

vi.mock("preact/hooks", () => ({ useState: hooks.useState, useRef: hooks.useRef, useEffect: hooks.useEffect }));

const mocks = vi.hoisted(() => ({ fetch: vi.fn(), hint: vi.fn(), alive: (): boolean => true }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));
vi.mock("./use-timer-lease", () => ({ useAlive: () => mocks.alive, useTimerLease: () => ({}) }));
vi.mock("../../features/customize/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../features/customize/actions")>()),
  custTab: vi.fn(),
}));
vi.mock("../../features/customize/host", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../features/customize/host")>()),
  hint: mocks.hint,
}));

import { teamUser } from "../../features/chrome/team-identity";
import { customizeOpen, customizeRefresh, customizeTab } from "../../features/customize/state";
import { currentId } from "../../stores/session";
import { PermissionsTab } from "./PermissionsTab";

type Node = {
  type?: unknown;
  key?: unknown;
  props?: Record<string, unknown> & { children?: unknown; value?: string; disabled?: boolean };
};

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** Render `node` and every component under it, each with hooks of its own. */
function expand(node: unknown, path: string): unknown {
  if (Array.isArray(node)) return node.map((child, i) => expand(child, `${path}/${i}`));
  if (!node || typeof node !== "object") return node;
  const vnode = node as Node;
  if (typeof vnode.type === "function") {
    const where = `${path}/${vnode.type.name}:${String(vnode.key ?? "")}`;
    hooks.begin(where);
    return expand((vnode.type as (props: unknown) => unknown)(vnode.props), where);
  }
  return { ...vnode, props: { ...vnode.props, children: expand(vnode.props?.children, path) } };
}

function find(node: unknown, match: (node: Node) => boolean): Node | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = find(child, match);
      if (found) return found;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const current = node as Node;
  if (match(current)) return current;
  return find(current.props?.children, match);
}

const render = () => expand({ type: PermissionsTab, props: {} }, "root");
const decision = () => find(render(), (node) => node.type === "select" && node.props?.class === "perm-dec")!;
const choose = (value: string) =>
  (decision().props!.onChange as (e: unknown) => void)({ target: { value } });

async function settle(): Promise<void> {
  hooks.effects.splice(0).forEach((effect) => effect());
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function serve(write: () => Promise<Response>) {
  mocks.fetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method === "POST") return write();
    if (url === "/api/v1/permissions") {
      return Promise.resolve(
        response({
          rules: {
            global: [
              { rule_id: "g-1", tool: "write_file", pattern: "*", decision: "allow" },
              { rule_id: "g-2", tool: "env_setup", pattern: "*", decision: "ask" },
            ],
          },
        }),
      );
    }
    if (url === "/api/v1/frames/f-1/permissions") {
      return Promise.resolve(
        response({
          project_id: "",
          root_frame_id: "f-1",
          rules: { conversation: [{ rule_id: "r-1", tool: "bash", pattern: "*", decision: "ask" }] },
        }),
      );
    }
    return Promise.resolve(response({}));
  });
}

beforeEach(() => {
  hooks.reset();
  mocks.fetch.mockReset();
  mocks.hint.mockReset();
  currentId.value = "f-1";
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  currentId.value = null;
  customizeOpen.value = false;
  customizeRefresh.value = {};
  vi.unstubAllGlobals();
});

describe("PermissionsTab rule decision", () => {
  it("keeps showing a decision the server took", async () => {
    serve(() => Promise.resolve(response({ ok: true })));
    render();
    await settle();
    expect(decision().props!.value).toBe("ask");

    choose("deny");
    await settle();
    expect(decision().props!.value).toBe("deny");
    expect(mocks.hint).toHaveBeenCalledWith("toast.perm.ruleUpdated");
  });

  it("goes back to the rule's decision when the server refuses the change", async () => {
    let refuse!: () => void;
    serve(() => new Promise<Response>((resolve) => (refuse = () => resolve(response({ error: "locked" }, 409)))));
    render();
    await settle();

    choose("deny");
    expect(decision().props!.disabled).toBe(true);
    const before = hooks.updates();
    refuse();
    await settle();
    // A render has to be asked for: without one Preact never resets the select.
    expect(hooks.updates()).toBeGreaterThan(before);
    expect(decision().props!.value).toBe("ask");
    expect(decision().props!.disabled).toBe(false);
    expect(mocks.hint).toHaveBeenCalledWith("toast.perm.updateFailed locked", true);
  });

  // R9-LOOK-1: a network rule is stored one way for an allow and another for
  // a deny, so the row may hold another text once its decision is changed.
  it("reads the rules again once a decision is changed, and not when it is refused", async () => {
    customizeOpen.value = true;
    customizeTab.value = "permissions";
    const reads = () =>
      mocks.fetch.mock.calls.filter((call) => call[0] === "/api/v1/frames/f-1/permissions" && !call[1]?.method).length;
    serve(() => Promise.resolve(response({ ok: true })));
    render();
    await settle();
    const before = reads();
    expect(before).toBeGreaterThan(0);

    choose("deny");
    await settle();
    render();
    await settle();
    expect(reads()).toBe(before + 1);

    serve(() => Promise.resolve(response({ error: "locked" }, 409)));
    choose("allow");
    await settle();
    render();
    await settle();
    expect(reads()).toBe(before + 1);
  });
});

function findAll(node: unknown, match: (node: Node) => boolean, out: Node[] = []): Node[] {
  if (Array.isArray(node)) {
    for (const child of node) findAll(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const current = node as Node;
  if (match(current)) out.push(current);
  return findAll(current.props?.children, match, out);
}

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join("");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  return text((node as Node).props?.children);
}

const withClass = (tree: unknown, cls: string) => findAll(tree, (node) => node.props?.class === cls);

// PERM-2: with no session open the tab said "only global defaults are shown
// below" and returned before reading anything, so nothing was below.
describe("PermissionsTab without a session", () => {
  beforeEach(() => {
    currentId.value = null;
    serve(() => Promise.resolve(response({ ok: true })));
  });

  it("reads and lists the global rules", async () => {
    render();
    await settle();
    const tree = render();

    expect(mocks.fetch.mock.calls.map((call) => call[0])).toContain("/api/v1/permissions");
    expect(withClass(tree, "perm-sec-h").map(text)).toEqual(["cust.perm.scope.global"]);
    expect(withClass(tree, "perm-rtool").map(text)).toEqual(["write_file", "env_setup"]);
    expect(text(tree)).toContain("cust.perm.noSessionNote");
  });

  it("says what each tool does and what the rules amount to", async () => {
    render();
    await settle();
    const tree = render();

    expect(withClass(tree, "perm-rdesc").map(text)).toEqual([
      "Write a file in the session workspace",
      "Install packages into the kernel environment",
    ]);
    // Read from the rules, not a fixed sentence: here a write is allowed and
    // installs ask, which the old description had the other way round.
    const summary = withClass(tree, "cust-note").map(text)[0]!;
    expect(summary).toContain("writing files partly need approval");
    expect(summary).toMatch(/package installs[^;]* need your approval/);
  });

  it("offers the conversation and project scopes once a session is open", async () => {
    currentId.value = "f-1";
    render();
    await settle();
    expect(withClass(render(), "perm-sec-h").map(text)).toEqual([
      "cust.perm.scope.conversation",
      "cust.perm.scope.project",
      "cust.perm.scope.global",
    ]);
  });
});

// PERM-3: 30+ rows of raw tool names became collapsible groups.
describe("PermissionsTab groups", () => {
  beforeEach(() => {
    currentId.value = null;
    serve(() => Promise.resolve(response({ ok: true })));
  });

  it("groups a scope's rules by what they govern, with what they amount to", async () => {
    render();
    await settle();
    const tree = render();
    const groups = withClass(tree, "perm-grp");
    expect(groups.map((node) => node.type)).toEqual(["details", "details"]);
    expect(groups.map((node) => node.props!["data-category"])).toEqual(["write", "install"]);
    expect(withClass(tree, "perm-grp-h").map(text)).toEqual([
      "Writing files · All allowed · 1 rule",
      "Packages and environments · Needs approval · 1 rule",
    ]);
    // The raw tool name and pattern are inside the group, not on its header.
    expect(withClass(groups[1], "perm-rtool").map(text)).toEqual(["env_setup"]);
    expect(withClass(groups[1], "perm-rpat mono").map(text)).toEqual(["*"]);
    // The add-rule form and Restore defaults stay.
    expect(withClass(tree, "perm-rule perm-add")).toHaveLength(1);
    expect(find(tree, (node) => node.type === "button" && text(node) === "cust.perm.resetBtn")).not.toBeNull();
  });
});

// PERM-1: package installs ask every time, so no allow rule is written for one.
describe("PermissionsTab and package installs", () => {
  beforeEach(() => {
    currentId.value = null;
    serve(() => Promise.resolve(response({ ok: true })));
  });

  const addRow = (tree: unknown) => find(tree, (node) => node.props?.class === "perm-rule perm-add")!;

  it("does not save an allow rule for installs, and says why", async () => {
    render();
    await settle();
    let row = addRow(render());
    const inputs = findAll(row, (node) => node.type === "input");
    (inputs[0]!.props!.onInput as (e: unknown) => void)({ target: { value: "env_setup" } });
    row = addRow(render());
    (find(row, (node) => node.type === "select")!.props!.onChange as (e: unknown) => void)({
      target: { value: "allow" },
    });
    row = addRow(render());
    // The allow choice is off for an install, with the reason beside it.
    const allowOption = find(row, (node) => node.type === "option" && node.props?.value === "allow")!;
    expect(allowOption.props!.disabled).toBe(true);
    expect(text(row)).toContain("Package installs ask every time");
    await (find(row, (node) => node.type === "button")!.props!.onClick as () => Promise<void>)();
    await settle();
    expect(mocks.fetch.mock.calls.some((call) => (call[1] as RequestInit | undefined)?.method === "POST")).toBe(
      false,
    );
    expect(mocks.hint).toHaveBeenCalledWith(expect.stringContaining("Package installs ask every time"), true);
  });

  it("locks the allow choice on an install rule", async () => {
    render();
    await settle();
    const selects = findAll(render(), (node) => node.type === "select" && node.props?.class === "perm-dec");
    const allowDisabled = (select: Node) =>
      !!find(select, (node) => node.type === "option" && node.props?.value === "allow")!.props!.disabled;
    // write_file *, env_setup *, then the add row.
    expect(selects.map(allowDisabled)).toEqual([false, true, false]);
  });
});

// TEAM-23: Restore defaults and the global tier answered a member with 403
// `admin_only` and nothing on screen.
describe("PermissionsTab for a team member", () => {
  beforeEach(() => {
    currentId.value = null;
    serve(() => Promise.resolve(response({ error: "admin only", code: "admin_only" }, 403)));
  });
  afterEach(() => {
    teamUser.value = null;
  });
  const selects = (tree: unknown) =>
    findAll(tree, (node) => node.type === "select" && node.props?.class === "perm-dec");

  const resetButton = (tree: unknown) =>
    find(tree, (node) => node.type === "button" && text(node) === "cust.perm.resetBtn")!;

  it("locks the global tier and Restore defaults, with the reason", async () => {
    teamUser.value = { username: "bob", role: "member" };
    render();
    await settle();
    const tree = render();
    expect(resetButton(tree).props!.disabled).toBe(true);
    expect(text(tree)).toMatch(/Only an administrator can restore/);
    // The two global rules are shown, locked, with no delete and no add row.
    expect(selects(tree).map((node) => !!node.props!.disabled)).toEqual([true, true]);
    expect(withClass(tree, "icon-ghost")).toHaveLength(0);
    expect(withClass(tree, "perm-rule perm-add")).toHaveLength(0);
    expect(findAll(tree, (node) => "data-admin-only" in (node.props || {}))).toHaveLength(1);
  });

  it("leaves everything editable for an admin", async () => {
    teamUser.value = { username: "alice", role: "admin" };
    render();
    await settle();
    const tree = render();
    expect(resetButton(tree).props!.disabled).toBe(false);
    expect(selects(tree).map((node) => !!node.props!.disabled)).toEqual([false, false, false]);
    expect(withClass(tree, "icon-ghost")).toHaveLength(2);
    expect(withClass(tree, "perm-rule perm-add")).toHaveLength(1);
    expect(findAll(tree, (node) => "data-admin-only" in (node.props || {}))).toHaveLength(0);
  });
});

// Item 14: the server refuses a network rule that would match no request,
// and the page says which forms a rule takes.
describe("PermissionsTab and a network rule that names no host", () => {
  const refusal = { error: "Not saved: ...", code: "network_rule_refused", status: 400 };
  const posted: Array<Record<string, unknown>> = [];

  beforeEach(() => {
    currentId.value = null;
    posted.length = 0;
    mocks.fetch.mockImplementation((url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posted.push(JSON.parse(String(init.body)));
        return Promise.resolve(response(refusal, 400));
      }
      if (url === "/api/v1/permissions") {
        return Promise.resolve(
          response({
            rules: {
              global: [
                { rule_id: "k-1", tool: "request_network_access", pattern: "10.0.0.0/8", decision: "deny" },
              ],
            },
          }),
        );
      }
      return Promise.resolve(response({}));
    });
  });

  const addRow = (tree: unknown) => find(tree, (node) => node.props?.class === "perm-rule perm-add")!;
  const lastHint = () => mocks.hint.mock.calls[mocks.hint.mock.calls.length - 1]!;

  it("says so when such a rule is added", async () => {
    render();
    await settle();
    let row = addRow(render());
    (findAll(row, (node) => node.type === "input")[0]!.props!.onInput as (e: unknown) => void)({
      target: { value: "request_network_access" },
    });
    row = addRow(render());
    (findAll(row, (node) => node.type === "input")[1]!.props!.onInput as (e: unknown) => void)({
      target: { value: " example.org/data " },
    });
    row = addRow(render());
    await (find(row, (node) => node.type === "button")!.props!.onClick as () => Promise<void>)();
    await settle();

    expect(posted).toEqual([
      { scope: "global", scope_id: "", tool: "request_network_access", pattern: "example.org/data", decision: "ask" },
    ]);
    const [said, isError] = lastHint();
    expect(isError).toBe(true);
    expect(said).toContain("“example.org/data”");
    expect(said).toContain("*.example.org");
    expect(said).not.toContain("toast.addFailed");
  });

  /** Type into the add row: tool, pattern and (optionally) decision. */
  const typeRule = (tool: string, pattern: string, decision?: string) => {
    let row = addRow(render());
    (findAll(row, (node) => node.type === "input")[0]!.props!.onInput as (e: unknown) => void)({
      target: { value: tool },
    });
    row = addRow(render());
    (findAll(row, (node) => node.type === "input")[1]!.props!.onInput as (e: unknown) => void)({
      target: { value: pattern },
    });
    if (decision) {
      row = addRow(render());
      (find(row, (node) => node.type === "select")!.props!.onChange as (e: unknown) => void)({
        target: { value: decision },
      });
    }
    return find(addRow(render()), (node) => node.type === "button")!.props!.onClick as () => Promise<void>;
  };

  // Owner decision 14: sent as `*`, an allow typed as only spaces answered
  // every network request, and the refusal never showed here.
  it("sends a network rule of only spaces as typed, and says why it is refused", async () => {
    render();
    await settle();
    await typeRule("request_network_access", "   ", "allow")();
    await settle();

    expect(posted).toEqual([
      { scope: "global", scope_id: "", tool: "request_network_access", pattern: "   ", decision: "allow" },
    ]);
    const [said, isError] = lastHint();
    expect(isError).toBe(true);
    expect(said).toContain("“   ”");
    expect(said).toContain("*.example.org");
    expect(said).not.toContain("toast.addFailed");
  });

  it("still sends an empty box, and another tool's spaces, as *", async () => {
    render();
    await settle();
    await typeRule("request_network_access", "", "allow")();
    await settle();
    await typeRule("bash", "   ")();
    await settle();

    expect(posted.map((body) => [body.tool, body.pattern])).toEqual([
      ["request_network_access", "*"],
      ["bash", "*"],
    ]);
  });

  it("says so when a kept rule is changed to a decision it names nothing under", async () => {
    render();
    await settle();
    (decision().props!.onChange as (e: unknown) => void)({ target: { value: "allow" } });
    await settle();

    expect(posted).toEqual([
      { scope: "global", scope_id: "", tool: "request_network_access", pattern: "10.0.0.0/8", decision: "allow" },
    ]);
    const [said, isError] = lastHint();
    expect(isError).toBe(true);
    expect(said).toContain("“10.0.0.0/8”");
    expect(said).toContain("2001:db8::1");
    // The select goes back to the rule's own decision.
    expect(decision().props!.value).toBe("deny");
  });
});
