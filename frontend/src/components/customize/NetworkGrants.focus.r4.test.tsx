import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// R4-LEAD-3: after Revoke the keyboard stays in the list. The pressed button
// is disabled while the request runs and its row is then removed, so focus
// fell to the document body: seen in a real browser with 129 rows, where a
// keyboard user was sent back to the top of the page after every revoke.
// The place focus goes to is one function, tested here on stand-in elements
// (this suite has no DOM); the browser run is recorded in the commit message.
//
// R5-REV-8: the component tests draw the list as a browser does. Preact draws
// a state change on a later microtask (its default `debounceRendering` is
// `Promise.prototype.then`), never during the call that made it; until then
// the page keeps the rows it drew last, every Revoke button disabled while the
// request ran, and focusing a disabled button does nothing. A refocus run at
// once instead of on a timer finds only those buttons, as it did in the
// browser before R4-LEAD-3.

const hookState: unknown[] = [];
let hookCursor = 0;

/** The page's stand-in for Preact's render; `mount` sets it. */
let redraw: (() => void) | null = null;
let redrawQueued = false;

function stateChanged(): void {
  if (redrawQueued) return;
  redrawQueued = true;
  queueMicrotask(() => {
    redrawQueued = false;
    redraw?.();
  });
}

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push(initial);
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] = value;
        stateChanged();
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

import { NetworkGrants, readNetworkSettings, refocusAfterRevoke } from "./NetworkSettings";

type Stand = { name: string; focus: ReturnType<typeof vi.fn> };

function stand(name: string): Stand {
  return { name, focus: vi.fn() };
}

/** A list as the page renders it: its Revoke buttons, and the two fallbacks. */
function list(buttons: number, opts: { empty?: boolean; inside?: unknown[] } = {}) {
  const revokes = Array.from({ length: buttons }, (_, i) => stand(`revoke-${i}`));
  const empty = opts.empty ? stand("empty") : null;
  const name = stand("name");
  const root = {
    querySelectorAll: (selector: string) => (selector === "button[data-grant-revoke]" ? revokes : []),
    querySelector: (selector: string) =>
      selector === "[data-network-grants-empty]" ? empty : selector === "[data-network-grants-name]" ? name : null,
    contains: (node: unknown) => [...revokes, empty, name, ...(opts.inside ?? [])].includes(node as Stand),
  };
  return { root, revokes, empty, name };
}

function focused(all: Array<Stand | null>): string[] {
  return all.filter((item): item is Stand => !!item && item.focus.mock.calls.length > 0).map((item) => item.name);
}

const BODY = { name: "body" };

describe("R4-LEAD-3: where focus goes after Revoke", () => {
  it("goes to the row that took the revoked row's place", () => {
    // Three rows, the middle one revoked: two are left, and the second is the
    // row that was below it.
    const { root, revokes, empty, name } = list(2);
    refocusAfterRevoke(root, 1, BODY, BODY);
    expect(focused([...revokes, empty, name])).toEqual(["revoke-1"]);
  });

  it("goes to the new last row when the last row was revoked", () => {
    const { root, revokes, empty, name } = list(2);
    refocusAfterRevoke(root, 2, BODY, BODY);
    expect(focused([...revokes, empty, name])).toEqual(["revoke-1"]);
  });

  it("goes back to the same row when the revoke was refused and the row stayed", () => {
    const { root, revokes, empty, name } = list(3);
    refocusAfterRevoke(root, 0, BODY, BODY);
    expect(focused([...revokes, empty, name])).toEqual(["revoke-0"]);
  });

  it("goes to the line saying nothing is allowed when the only row was revoked", () => {
    const { root, revokes, empty, name } = list(0, { empty: true });
    refocusAfterRevoke(root, 0, BODY, BODY);
    expect(focused([...revokes, empty, name])).toEqual(["empty"]);
  });

  it("goes to the list's name when rows remain but none can be revoked", () => {
    // Only approvals that end with their Cell are left: no button, no empty line.
    const { root, revokes, empty, name } = list(0);
    refocusAfterRevoke(root, 0, BODY, BODY);
    expect(focused([...revokes, empty, name])).toEqual(["name"]);
  });

  it("takes focus back when nothing holds it, and when it is still inside the list", () => {
    const first = list(2);
    refocusAfterRevoke(first.root, 0, null, BODY);
    expect(focused(first.revokes)).toEqual(["revoke-0"]);

    const inside = { name: "a link in the list" };
    const second = list(2, { inside: [inside] });
    refocusAfterRevoke(second.root, 1, inside, BODY);
    expect(focused(second.revokes)).toEqual(["revoke-1"]);
  });

  it("leaves focus alone when the person has moved it somewhere else", () => {
    const { root, revokes, empty, name } = list(2, { empty: true });
    refocusAfterRevoke(root, 0, { name: "the composer" }, BODY);
    expect(focused([...revokes, empty, name])).toEqual([]);
  });

  it("does nothing without a rendered list or a known place", () => {
    expect(() => refocusAfterRevoke(null, 0, BODY, BODY)).not.toThrow();
    const some = list(2);
    refocusAfterRevoke(some.root, -1, BODY, BODY);
    expect(focused([...some.revokes, some.empty, some.name])).toEqual([]);
    // Nor to a fallback: an unknown place is not "the last row was revoked".
    const none = list(0, { empty: true });
    refocusAfterRevoke(none.root, -1, BODY, BODY);
    expect(focused([...none.revokes, none.empty, none.name])).toEqual([]);
  });
});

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

const EGRESS = { mode: "ask", source: "default", env_value: null, modes: ["off", "ask", "allowlist"] };
const RULE = {
  host: "granted.example",
  scope: "saved_rule",
  rule_scope: "global",
  tool: "request_network_access",
  source: "permission rule",
  effect: "grant",
  rule_id: "perm_a",
  revoke: { method: "DELETE", path: "/permissions/perm_a" },
};
const ONCE = { host: "once.example", scope: "once", effect: "grant", source: "approval card", revoke: null };

let onSaved: () => void = () => undefined;

function render(grants: unknown[]): Node[] {
  hookCursor = 0;
  const settings = readNetworkSettings({ egress: EGRESS, categories: [], grants });
  return walk(NetworkGrants({ grants: settings ? settings.grants : null, onSaved: () => onSaved() }));
}

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

async function settle(): Promise<void> {
  for (let round = 0; round < 3; round += 1) {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

const row = (host: string, scope: string, extra: Record<string, unknown> = {}) => ({
  host,
  scope,
  effect: "grant",
  revoke: { method: "DELETE", path: `/network/grants/${host}` },
  ...extra,
});

const buttonFor = (tree: Node[], host: string): Node => {
  const item = tree.find((node) => node.props?.["data-grant-host"] === host);
  return walk(item?.props?.children).find((node) => node.type === "button")!;
};

type Drawn = { host: string; focus(): void };

/**
 * The list as a browser holds it: this suite draws no DOM, so the component's
 * ref is given a stand-in page built from what the component last rendered.
 * It is rendered again only on the microtask after a state change (see
 * `stateChanged`), and a Revoke button rendered disabled takes no focus.
 * `focused` names what took focus: a row's host, "empty" or "name".
 */
function mount(sent: unknown[], active: unknown = BODY) {
  const focused: string[] = [];
  let grants = readNetworkSettings({ egress: EGRESS, categories: [], grants: sent })!.grants;
  let tree: Node[] = [];
  let page: { buttons: Drawn[]; empty: Drawn | null; name: Drawn | null } = { buttons: [], empty: null, name: null };
  const element = (host: string, disabled = false): Drawn => ({
    host,
    focus: () => {
      if (!disabled) focused.push(host);
    },
  });
  const has = (attribute: string) => tree.some((node) => !!node.props && attribute in node.props);
  redraw = () => {
    hookCursor = 0;
    tree = walk(
      NetworkGrants({
        grants,
        onSaved: (next) => {
          grants = next.grants;
          onSaved();
          stateChanged(); // the page that holds the list is drawn again
        },
      }),
    );
    page = {
      buttons: tree
        .filter((node) => node.props?.["data-grant-host"])
        .flatMap((item) => {
          const button = walk(item.props?.children).find((node) => node.type === "button");
          return button ? [element(String(item.props!["data-grant-host"]), button.props?.disabled === true)] : [];
        }),
      empty: has("data-network-grants-empty") ? element("empty") : null,
      name: has("data-network-grants-name") ? element("name") : null,
    };
  };
  redraw();
  const ref = hookState.find(
    (slot): slot is { current: unknown } => !!slot && typeof slot === "object" && "current" in slot && slot.current === null,
  );
  if (!ref) throw new Error("the list has no ref to hold its element");
  ref.current = {
    querySelectorAll: (selector: string) => (selector === "button[data-grant-revoke]" ? page.buttons : []),
    querySelector: (selector: string) =>
      selector === "[data-network-grants-empty]" ? page.empty : selector === "[data-network-grants-name]" ? page.name : null,
    contains: (node: unknown) => [...page.buttons, page.empty, page.name].includes(node as Drawn),
    ownerDocument: { activeElement: active, body: BODY },
  };
  return { focused, press: (host: string) => (buttonFor(tree, host).props!.onClick as () => void)() };
}

describe("R4-LEAD-3: the list carries what the refocus reads", () => {
  beforeEach(() => {
    hookState.length = 0;
    hookCursor = 0;
  });

  it("marks each Revoke button, and only those", () => {
    const nodes = render([RULE, ONCE]);
    const buttons = nodes.filter((node) => node.type === "button");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]!.props).toHaveProperty("data-grant-revoke");
  });

  it("makes the list's name and the empty line reachable by a script, not by Tab", () => {
    const name = render([RULE]).filter((node) => node.props && "data-network-grants-name" in node.props);
    expect(name).toHaveLength(1);
    expect(name[0]!.props?.tabIndex).toBe(-1);

    const empty = render([]).filter((node) => node.props && "data-network-grants-empty" in node.props);
    expect(empty).toHaveLength(1);
    expect(empty[0]!.props?.tabIndex).toBe(-1);
  });
});

describe("R4-LEAD-3: Revoke passes on the pressed row's place", () => {
  beforeEach(() => {
    hookState.length = 0;
    hookCursor = 0;
    redraw = null;
    onSaved = () => undefined;
    mocks.fetch.mockReset();
    vi.stubGlobal("fetch", mocks.fetch);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const answers = (first: Response, grants: unknown[]) =>
    mocks.fetch
      .mockImplementationOnce(() => Promise.resolve(first))
      .mockImplementationOnce(() => Promise.resolve(response({ egress: EGRESS, grants })));

  it("focuses the row that moved up, once the list has been drawn again", async () => {
    const grants = [row("a.example", "process"), row("b.example", "process"), row("c.example", "process"), ONCE];
    // The revoke answers at once; the list is read again only when the test says so.
    let listAnswers: (value: Response) => void = () => undefined;
    mocks.fetch
      .mockImplementationOnce(() => Promise.resolve(response({ ok: true })))
      .mockImplementationOnce(() => new Promise<Response>((resolve) => (listAnswers = resolve)));
    const { focused, press } = mount(grants);
    onSaved = () => focused.push("list read again");

    press("b.example");
    await settle();
    // Revoked, and the old rows are still on the page: nothing is focused yet.
    expect(mocks.fetch).toHaveBeenCalledTimes(2);
    expect(focused).toEqual([]);

    listAnswers(response({ egress: EGRESS, grants: [grants[0], grants[2], ONCE] }));
    await settle();
    // c.example moved up into b.example's place. Focused when the list was
    // read, the disabled b.example button would still be there to refuse it.
    expect(focused).toEqual(["list read again", "c.example"]);
  });

  it("counts the place in the order the rows are drawn, not the order they were sent", async () => {
    // Sent saved rule first; drawn under "until the server stops" first.
    const saved = row("saved.example", "saved_rule", { rule_scope: "global", rule_id: "perm_a" });
    const grants = [saved, row("held.example", "process"), row("next.example", "process")];
    answers(response({ ok: true }), [saved, grants[2]]);
    const tree = render(grants);
    expect(tree.filter((node) => node.props?.["data-grant-host"]).map((node) => node.props!["data-grant-host"])).toEqual([
      "held.example",
      "next.example",
      "saved.example",
    ]);
    const { focused, press } = mount(grants);

    press("held.example");
    await settle();

    // First as drawn, so next.example moved up; second as sent, it would be saved.example.
    expect(focused).toEqual(["next.example"]);
  });

  it("counts only the rows that have a Revoke button", async () => {
    const grants = [
      row("no-route.example", "process", { revoke: null }),
      row("held.example", "process"),
      row("next.example", "process"),
      row("last.example", "process"),
    ];
    answers(response({ ok: true }), [grants[0], grants[2], grants[3]]);
    const { focused, press } = mount(grants);

    press("held.example");
    await settle();

    // The first Revoke button, so next.example; second among all rows, it would be last.example.
    expect(focused).toEqual(["next.example"]);
  });

  it("returns to the pressed row when the revoke was refused", async () => {
    const grants = [row("a.example", "process"), row("b.example", "process"), row("c.example", "process")];
    answers(response({ error: "admin only", code: "admin_only", status: 403 }, 403), grants);
    const { focused, press } = mount(grants);

    press("c.example");
    await settle();

    expect(focused).toEqual(["c.example"]);
  });

  it("leaves focus where the person put it while the request ran", async () => {
    const grants = [row("a.example", "process"), row("b.example", "process")];
    answers(response({ ok: true }), [grants[1]]);
    const { focused, press } = mount(grants, { name: "the composer" });

    press("a.example");
    await settle();

    expect(focused).toEqual([]);
  });

  it("a held key is one revoke: a repeated keydown does not press the button again", () => {
    const tree = render([row("a.example", "process")]);
    const onKeyDown = buttonFor(tree, "a.example").props!.onKeyDown as (event: unknown) => void;

    const held = { repeat: true, preventDefault: vi.fn() };
    onKeyDown(held);
    expect(held.preventDefault).toHaveBeenCalledTimes(1);

    const pressed = { repeat: false, preventDefault: vi.fn() };
    onKeyDown(pressed);
    expect(pressed.preventDefault).not.toHaveBeenCalled();
  });
});
