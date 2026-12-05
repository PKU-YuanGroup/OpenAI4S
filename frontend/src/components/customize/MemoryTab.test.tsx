import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const hookState: unknown[] = [];
let hookCursor = 0;
const effects: Array<() => void> = [];

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) {
      hookState.push(typeof initial === "function" ? (initial as () => unknown)() : initial);
    }
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] =
          typeof value === "function" ? (value as (prev: unknown) => unknown)(hookState[index]) : value;
      },
    ];
  },
  useRef: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push({ current: initial });
    return hookState[index];
  },
  useEffect: (fn: () => void, deps: unknown[]) => {
    const index = hookCursor++;
    const old = hookState[index] as unknown[] | undefined;
    if (old && deps.every((value, i) => value === old[i])) return;
    hookState[index] = deps;
    effects.push(() => void fn());
  },
}));

const mocks = vi.hoisted(() => ({ fetch: vi.fn(), custTab: vi.fn(), alive: (): boolean => true }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));
vi.mock("./use-timer-lease", () => ({ useAlive: () => mocks.alive, useTimerLease: () => ({}) }));
vi.mock("../../features/customize/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../features/customize/actions")>()),
  custTab: mocks.custTab,
}));

import { MemoryTab } from "./MemoryTab";

type Node = {
  type?: unknown;
  props?: Record<string, unknown> & {
    children?: unknown;
    disabled?: boolean;
    onClick?: () => unknown;
    onInput?: (e: unknown) => void;
  };
};

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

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

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join("");
  if (typeof node === "string" || typeof node === "number") return String(node);
  return node && typeof node === "object" ? text((node as Node).props?.children) : "";
}

function render(): Node {
  hookCursor = 0;
  return MemoryTab() as Node;
}

async function settle(): Promise<void> {
  effects.splice(0).forEach((effect) => effect());
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const posts = () =>
  mocks.fetch.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "POST");
const saveButton = () => find(render(), (node) => node.type === "button" && text(node) === "common.save")!;

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  mocks.fetch.mockReset();
  mocks.custTab.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("MemoryTab first read", () => {
  it("asks for the switch, the memories, the categories and the context at once", async () => {
    mocks.fetch.mockImplementation(() => new Promise<Response>(() => {}));
    render();
    await settle();
    const asked = mocks.fetch.mock.calls.map(([url]) => String(url).replace(/\?.*$/, ""));
    expect(asked.sort()).toEqual([
      "/api/v1/memory",
      // G-125: the automatic-capture switch is read with the rest.
      "/api/v1/memory/auto",
      "/api/v1/memory/categories",
      "/api/v1/memory/context",
      "/api/v1/memory/enabled",
      // H-47: what capture proposed, kept or dismissed in place.
      "/api/v1/memory/pending",
    ]);
  });
});

// H-47: the page grouped memories by category only, every row tagged Global.
describe("MemoryTab groups (H-47)", () => {
  const saved = [
    { memory_id: "mem_u_1", project_id: "global", block: "preference", content: "Label figures in English" },
    { memory_id: "mem_u_2", project_id: "proj_a", block: "fact", content: "Plates are 384-well" },
  ];
  const queue = {
    pending: [
      { memory_id: "mem_a_1", project_id: "global", block: "user", content: "Works on zebrafish", status: "pending" },
      { memory_id: "mem_a_2", project_id: "global", block: "preference", content: "Prefers R", status: "pending" },
    ],
    held: [{ memory_id: "mem_a_3", project_id: "global", block: "user", content: "Is a postdoc", status: "held" }],
  };

  function findAll(node: unknown, match: (node: Node) => boolean, out: Node[] = []): Node[] {
    if (Array.isArray(node)) node.forEach((child) => findAll(child, match, out));
    else if (node && typeof node === "object") {
      if (match(node as Node)) out.push(node as Node);
      findAll((node as Node).props?.children, match, out);
    }
    return out;
  }
  const button = (label: string) => find(render(), (node) => node.type === "button" && text(node) === label)!;
  const group = (id: string) => find(render(), (node) => node.props?.["data-memory-group"] === id)!;
  const posted = () =>
    posts().map(([url, init]) => [String(url), (init as RequestInit).body ?? null] as [string, unknown]);

  async function open(): Promise<void> {
    mocks.fetch.mockImplementation((url: string, init?: RequestInit) => {
      if (init?.method === "POST") return Promise.resolve(response({ ok: true }));
      if (url.startsWith("/api/v1/memory/enabled")) return Promise.resolve(response({ enabled: true }));
      if (url.startsWith("/api/v1/memory/pending")) return Promise.resolve(response({ project_id: "all", ...queue }));
      if (url.startsWith("/api/v1/memory?")) return Promise.resolve(response({ enabled: true, memories: saved }));
      return Promise.resolve(response({}));
    });
    render();
    await settle();
  }

  it("lists About you and each project with its count, and what waits for review apart", async () => {
    await open();
    const tree = render();
    const groups = findAll(tree, (node) => typeof node.props?.["data-memory-group"] === "string");
    expect(groups.map((node) => node.props!["data-memory-group"])).toEqual(["global", "proj_a"]);
    const count = (id: string, cls: string) =>
      text(find(group(id), (node) => node.props?.class === cls)?.props?.children ?? "");
    expect([count("global", "mem-group-count"), count("global", "mem-group-review")]).toEqual(["1", "3 to review"]);
    expect([count("proj_a", "mem-group-count"), count("proj_a", "mem-group-review")]).toEqual(["1", ""]);
    // It opens on the group with proposals; they sit apart from what is saved.
    expect(group("global").props!["aria-pressed"]).toBe(true);
    const review = find(tree, (node) => node.props?.["data-memory-review"] === "")!;
    expect(findAll(review, (node) => typeof node.props?.["data-memory-status"] === "string").map(
      (node) => node.props!["data-memory-status"],
    )).toEqual(["pending", "pending", "held"]);
    expect(text(tree)).toContain("Preference · 1");
    expect(text(tree)).not.toContain("Plates are 384-well");

    group("proj_a").props!.onClick!();
    expect(text(render())).toContain("Plates are 384-well");
    expect(find(render(), (node) => node.props?.["data-memory-review"] === "")).toBeNull();
  });

  it("keeps or dismisses a proposal in place, by the row's own scope, and all at once", async () => {
    await open();
    const keep = findAll(render(), (node) => node.type === "button" && text(node) === "Keep");
    expect(keep).toHaveLength(3);
    keep[0]!.props!.onClick!();
    await settle();
    expect(posted()).toEqual([["/api/v1/memory/mem_a_1/confirm?project_id=global", null]]);

    mocks.fetch.mockClear();
    button("Dismiss all 2").props!.onClick!();
    await settle();
    // Only the pending ones: a held claim about the person is decided one by one.
    expect(posted().map(([url]) => url)).toEqual([
      "/api/v1/memory/mem_a_1/dismiss?project_id=global",
      "/api/v1/memory/mem_a_2/dismiss?project_id=global",
    ]);
    const said = find(render(), (node) => !!node.props && "note" in node.props)!.props!.note;
    expect(said).toEqual({ text: "Dismissed 2.", err: false });
    expect(button("Keep all 2")).toBeTruthy();
  });

  it("moves an entry to another project or category in one request", async () => {
    await open();
    group("proj_a").props!.onClick!();
    find(render(), (node) => node.props?.name === "folder")!.props!.onClick!();
    const panel = () => find(render(), (node) => node.props?.["data-memory-move"] === "")!;
    const selects = () => findAll(panel(), (node) => node.type === "select");
    expect(selects().map((node) => node.props!.value)).toEqual(["proj_a", "fact"]);
    (selects()[0]!.props!.onChange as (e: unknown) => void)({ target: { value: "global" } });
    (selects()[1]!.props!.onChange as (e: unknown) => void)({ target: { value: "preference" } });
    button("Move").props!.onClick!();
    await settle();
    expect(posted()).toEqual([
      ["/api/v1/memory/mem_u_2/move?project_id=proj_a", JSON.stringify({ to: "global", block: "preference" })],
    ]);
    expect(find(render(), (node) => node.props?.["data-memory-move"] === "")).toBeNull();
  });
});

describe("MemoryTab add", () => {
  it("saves a memory once however often Save is pressed while the write is in flight", async () => {
    let finish!: (value: Response) => void;
    mocks.fetch.mockImplementation((url: string, init?: RequestInit) => {
      if (init?.method === "POST") return new Promise<Response>((resolve) => (finish = resolve));
      if (url.startsWith("/api/v1/memory/enabled")) return Promise.resolve(response({ enabled: true }));
      return Promise.resolve(response({}));
    });
    render();
    await settle();

    find(render(), (node) => node.type === "input" && node.props?.placeholder === "cust.memory.contentPlaceholder")!
      .props!.onInput!({ target: { value: "prefers tea" } });
    void saveButton().props!.onClick!();
    expect(saveButton().props!.disabled).toBe(true);
    void saveButton().props!.onClick!();
    expect(posts()).toHaveLength(1);

    finish(response({ memory_id: "m-1" }));
    await settle();
    expect(posts()).toHaveLength(1);
    expect(saveButton().props!.disabled).toBe(false);
  });
});

// M-81: the type menu showed the stored enum and the context line was
// "1 injected · 0 omitted · 0 inherited from global · 0 hidden by …".
describe("memory types and what a new conversation gets", () => {
  it("names each type and says what it is for", async () => {
    const { MEMORY_BLOCKS, memoryBlockHint, memoryBlockLabel } = await import("../../features/customize/memory");
    expect(MEMORY_BLOCKS.map(memoryBlockLabel)).toEqual(["About you", "Project context", "Preference", "Fact", "Other"]);
    expect(MEMORY_BLOCKS.every((block) => memoryBlockHint(block).length > 0)).toBe(true);
    expect(memoryBlockLabel("custom")).toBe("custom");
  });

  it("says how many memories a new conversation starts with, and the rest only when it is not zero", async () => {
    const { memoryAppliedText } = await import("../../features/customize/memory");
    expect(memoryAppliedText({ included_count: 1, omitted: [], inherited_count: 0, overridden_count: 0 })).toBe(
      "Saved memories added to each new conversation: 1",
    );
    expect(memoryAppliedText({ included_count: 3, omitted: [{}, {}], inherited_count: 1, overridden_count: 0 })).toBe(
      "Saved memories added to each new conversation: 3; 2 more left out for length; 1 of them from Global",
    );
  });
});
