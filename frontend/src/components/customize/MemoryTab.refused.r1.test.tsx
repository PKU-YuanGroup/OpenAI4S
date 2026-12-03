import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// R1-UIC-18: Settings -> Memory says what automatic capture refused today
// (`refused_today` of GET /memory/auto, R1-MEM-22: a count per reason), in
// plain words in the page's language, and nothing when there were none.
// Rendered without a DOM, with the hooks harness of MemoryTab.test.tsx.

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

import { setLang } from "../../i18n/runtime";
import { MemoryTab, refusedTodayText } from "./MemoryTab";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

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

async function open(refused: unknown): Promise<Node | null> {
  mocks.fetch.mockImplementation((url: string) => {
    if (url.startsWith("/api/v1/memory/auto")) {
      return Promise.resolve(
        response({ enabled: true, switch: true, calls_today: 3, daily_cap: 20, ...(refused === undefined ? {} : { refused_today: refused }) }),
      );
    }
    if (url.startsWith("/api/v1/memory/enabled")) return Promise.resolve(response({ enabled: true }));
    if (url.startsWith("/api/v1/memory/pending")) return Promise.resolve(response({ project_id: "all", pending: [], held: [] }));
    if (url.startsWith("/api/v1/memory?")) return Promise.resolve(response({ enabled: true, memories: [] }));
    return Promise.resolve(response({}));
  });
  render();
  await settle();
  const tree = render();
  expect(find(tree, (node) => node.props?.["data-memory-auto"] === "")).toBeTruthy();
  return find(tree, (node) => node.props?.["data-memory-refused"] === "");
}

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  mocks.fetch.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(async () => {
  vi.unstubAllGlobals();
  vi.stubGlobal("document", { querySelectorAll: () => [], documentElement: {} });
  await setLang("en");
  vi.unstubAllGlobals();
});

describe("R1-UIC-18: what memory capture refused today", () => {
  it("the Memory tab says the counts by reason under automatic capture", async () => {
    const line = await open({ credential: 2, multi_line: 1, too_long: 1, code: 0 });
    expect(line).toBeTruthy();
    expect(text(line)).toBe("Not saved today: 2 looked like a password or key; 1 ran over several lines; 1 too long.");
  });

  it("says nothing when nothing was refused, or the daemon does not say", async () => {
    expect(await open({})).toBeNull();
    hookState.length = 0;
    expect(await open({ credential: 0 })).toBeNull();
    hookState.length = 0;
    expect(await open(undefined)).toBeNull();
  });

  it("an unknown reason keeps its stored name; junk counts are left out; Chinese too", async () => {
    expect(refusedTodayText({ duplicate: 3, code: "2", empty: -1, other: 1 })).toBe("Not saved today: duplicate: 3; other: 1.");
    vi.stubGlobal("document", { querySelectorAll: () => [], documentElement: {} });
    await setLang("zh");
    expect(refusedTodayText({ code: 1, credential: 2, duplicate: 3 })).toBe(
      "今天没有保存：1 条含有代码；2 条像是密码或密钥；duplicate：3 条。",
    );
  });
});
