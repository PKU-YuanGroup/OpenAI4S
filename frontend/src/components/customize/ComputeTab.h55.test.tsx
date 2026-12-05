import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// H-55: Compute said "This machine: Python 3.13.15" and "Common Python
// packages in the built-in environment: 11 of 34 installed … Not installed:
// biopython, plotly, scanpy" -- the daemon's own venv -- while sessions ran
// in the managed `python` environment (3.11.18), which has them.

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
import { ComputeTab } from "./ComputeTab";
import { serviceLine } from "./DiagnosticsTab";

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

function render(): Node {
  hookCursor = 0;
  return ComputeTab() as Node;
}

const STATUS = {
  environments: [
    {
      language: "python",
      status: "ready",
      environment: "python",
      source: "metadata",
      python_version: "3.11.18",
      package_count: 2,
      packages: [
        { name: "numpy", installed: true, version: null },
        { name: "scanpy", installed: true, version: null },
        { name: "torch", installed: false, version: null },
      ],
    },
  ],
};
const HOST = { python: "3.13.15", machine: "arm64", cpu_count: 10, ram_gb: 34.4, disk_free_gb: 120.5 };

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  effects.length = 0;
  mocks.lease = createTimerLease();
  mocks.fetch.mockReset().mockImplementation((url: string) => {
    if (url === "/api/v1/environments/status") return reply(STATUS);
    if (url === "/api/v1/compute/local/hostinfo") return reply(HOST);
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

describe("H-55 Compute describes the session environment", () => {
  it("names the environment the package list was read from, with its Python", async () => {
    render();
    effects.splice(0).forEach((effect) => effect());
    for (let i = 0; i < 30; i += 1) await Promise.resolve();
    const shown = text(expanded(render()));

    expect(shown).toContain("Common Python packages in the “python” environment");
    expect(shown).toContain("Where new sessions run · Python 3.11.18");
    expect(shown).toContain("2 of 3 installed: numpy, scanpy");
    expect(shown).not.toContain("built-in environment");
    // The daemon's own Python is not presented as this machine's.
    expect(shown).toContain("arm64 · 10 CPU · 34.4 GB RAM · 120.5 GB free");
    expect(shown).not.toContain("3.13.15");
  });

  it("moves the daemon's own Python to Diagnostics", () => {
    const line = serviceLine(
      { python: "3.13.15", openai4s: "1.0.3", platform: "Darwin", machine: "arm64" },
      "en",
    );
    expect(line).toBe("version 1.0.3 · its own Python 3.13.15 · Darwin arm64");
    expect(serviceLine({}, "en")).toBe("");
  });
});
