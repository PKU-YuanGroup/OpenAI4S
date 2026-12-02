import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// R1-UIC-16: Settings -> Memory's review list shows a proposed correction as
// old -> new (`replaces`, R1-MEM-12), as text, and after Keep the line says
// which memory was replaced (`replaced` in the confirm answer). Rendered
// without a DOM, with the hooks harness of MemoryTab.test.tsx.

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

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown; onClick?: () => unknown } };

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function findAll(node: unknown, match: (node: Node) => boolean, out: Node[] = []): Node[] {
  if (Array.isArray(node)) node.forEach((child) => findAll(child, match, out));
  else if (node && typeof node === "object") {
    if (match(node as Node)) out.push(node as Node);
    findAll((node as Node).props?.children, match, out);
  }
  return out;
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

const OLD = "Aligns reads to <b>hg19</b>";
const NEW = "Aligns reads to hg38";
const queue = {
  pending: [
    {
      memory_id: "mem_fix",
      project_id: "global",
      block: "fact",
      content: NEW,
      status: "pending",
      replaces: { memory_id: "mem_old", content: OLD },
    },
    { memory_id: "mem_new", project_id: "global", block: "fact", content: "Plates are 384-well", status: "pending" },
  ],
  held: [],
};

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  mocks.fetch.mockReset();
  mocks.custTab.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
  mocks.fetch.mockImplementation((url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      return Promise.resolve(
        response(
          url.includes("/mem_fix/")
            ? { memory_id: "mem_fix", status: "confirmed", replaced: { memory_id: "mem_old", content: OLD } }
            : { memory_id: "mem_new", status: "confirmed" },
        ),
      );
    }
    if (url.startsWith("/api/v1/memory/enabled")) return Promise.resolve(response({ enabled: true }));
    if (url.startsWith("/api/v1/memory/pending")) return Promise.resolve(response({ project_id: "all", ...queue }));
    if (url.startsWith("/api/v1/memory?")) return Promise.resolve(response({ enabled: true, memories: [] }));
    return Promise.resolve(response({}));
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("R1-UIC-16: a proposed correction in Settings -> Memory", () => {
  it("shows old -> new as text, marked as a correction; a plain proposal is as before", async () => {
    render();
    await settle();
    const tree = render();
    const fix = findAll(tree, (node) => node.props?.["data-memory-replaces"] !== undefined);
    expect(fix).toHaveLength(1);
    expect(fix[0]!.props!["data-memory-replaces"]).toBe("mem_old");
    expect(text(fix[0])).toBe(`${OLD} → ${NEW}`);
    const rows = findAll(tree, (node) => node.props?.["data-memory-status"] === "pending");
    expect(text(rows[0])).toContain("Correction");
    expect(text(rows[1])).not.toContain("Correction");
    expect(text(rows[1])).not.toContain("→");
  });

  it("after Keep, the line says which memory was replaced", async () => {
    render();
    await settle();
    const keep = findAll(render(), (node) => node.type === "button" && text(node) === "Keep all 2")[0]!;
    keep.props!.onClick!();
    await settle();
    const said = findAll(render(), (node) => !!node.props && "note" in node.props)[0]!.props!.note;
    expect(said).toEqual({ text: `Kept 2. Replaced: “${OLD}”.`, err: false });
  });
});
