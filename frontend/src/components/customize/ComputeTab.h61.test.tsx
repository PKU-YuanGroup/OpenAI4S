import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// H-61: opening Settings -> Compute showed "Python ? · · ? CPU · ? GB RAM ·
// ? GB free" until the host read answered, and a GPU row saying there is no
// GPU before the GPU read had answered either.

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

const mocks = vi.hoisted(() => ({ fetch: vi.fn(), lease: null as unknown }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string, ...args: unknown[]) => [key, ...args].join(" "),
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));
vi.mock("./use-timer-lease", () => ({ useAlive: () => () => true, useTimerLease: () => mocks.lease }));

import { createTimerLease, resetTimerLeases } from "../../features/customize/timers";
import { ComputeTab, hostLine } from "./ComputeTab";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

const reply = (body: unknown) =>
  Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(JSON.stringify(body)) });

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join("");
  if (typeof node === "string" || typeof node === "number") return String(node);
  return node && typeof node === "object" ? text((node as Node).props?.children) : "";
}

function expanded(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(expanded);
  if (!node || typeof node !== "object") return node;
  const vnode = node as Node;
  if (typeof vnode.type === "function") {
    return expanded((vnode.type as (props: unknown) => unknown)(vnode.props));
  }
  return { ...vnode, props: { ...vnode.props, children: expanded(vnode.props?.children) } };
}

function render(): string {
  hookCursor = 0;
  return text(expanded(ComputeTab()));
}

const HOST = { python: "3.13.15", machine: "arm64", cpu_count: 10, ram_gb: 34.4, disk_free_gb: 120.5 };
let hostReply: () => Promise<unknown> = () => reply(HOST);

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  hostReply = () => reply(HOST);
  mocks.lease = createTimerLease();
  mocks.fetch.mockReset().mockImplementation((url: string) => {
    if (url === "/api/v1/environments/status") return reply({ environments: [] });
    if (url === "/api/v1/compute/local/hostinfo") return hostReply();
    if (url === "/api/v1/compute/jobs") return reply({ jobs: [] });
    if (url === "/api/v1/compute/gpu") return reply({ available: false });
    return reply({});
  });
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  resetTimerLeases();
  vi.unstubAllGlobals();
});

async function settle() {
  effects.splice(0).forEach((effect) => effect());
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
}

describe("H-61 Compute before its reads answer", () => {
  it("says it is reading instead of a row of question marks, then shows the numbers", async () => {
    const first = render();
    expect(first).toContain("cust.compute.host");
    expect(first).not.toContain("?");
    expect(first).toContain("Reading…");
    // No "no GPU" verdict before the GPU read answered.
    expect(first).not.toContain("None on this machine.");

    await settle();
    const loaded = render();
    expect(loaded).toContain("arm64 · 10 CPU · 34.4 GB RAM · 120.5 GB free");
    expect(loaded).not.toContain("Reading…");
    expect(loaded).not.toContain("?");
  });

  it("says the machine could not be read when the read fails", async () => {
    hostReply = () => Promise.reject(new Error("offline"));
    render();
    await settle();
    const shown = render();
    expect(shown).toContain("Could not read this machine's details.");
    expect(shown).not.toContain("?");
  });

  it("marks a field the read did not carry with a dash", () => {
    expect(hostLine(null)).toBe("Reading…");
    expect(hostLine({ machine: "arm64", cpu_count: 10 })).toBe("arm64 · 10 CPU · — GB RAM · — GB free");
  });
});
