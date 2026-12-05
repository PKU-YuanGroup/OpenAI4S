import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useRef: (initial: unknown) => ({ current: initial }),
  useEffect: () => undefined,
}));

// The dock mounts the panel with Preact; the wiring test only needs to see it asked.
const mountCompute = vi.hoisted(() => vi.fn());
vi.mock("./index", async (original) => ({
  ...(await original<typeof import("./index")>()),
  mountCompute,
}));

import { setLang } from "../../i18n/runtime";
import { KernelCard, MonitorBody, SessionBlock } from "./ComputePanel";
import { openKernelMonitor } from "./index";
import { ComputeSummary, summaryText } from "./Summary";
import { computeCount, computeT } from "./copy";
import {
  formatBytes,
  groupKernels,
  kernelMonitor,
  kernelMonitorError,
  parseMonitor,
  refreshKernelMonitor,
  resetKernelMonitor,
  sparklinePoints,
  stopSessionKernels,
  stoppingSessions,
} from "./monitor";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return textOf((vnode.type as (p: unknown) => unknown)(vnode.props || {}));
  return textOf(vnode.props?.children);
}

function find(node: unknown, test: (n: VNode) => boolean): VNode | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, test);
      if (hit) return hit;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return find((vnode.type as (p: unknown) => unknown)(vnode.props || {}), test);
  if (test(vnode)) return vnode;
  return find(vnode.props?.children, test);
}

const MIB = 1024 * 1024;

function row(over: Record<string, unknown> = {}) {
  return {
    key: "gen-1",
    frame_id: "f-1",
    session_title: "Clustering run",
    project_id: "p-1",
    project_name: "Atlas",
    language: "python",
    generation_id: "gen-1",
    state: "idle",
    turn_running: false,
    idle_s: 125,
    cells_run: 12,
    last_cell: { cell_index: 12, title: "Fit k-means", code: "model = fit(x)", status: "ok", at: 1 },
    can_stop: true,
    rss_bytes: 412 * MIB,
    cpu_percent: 85.4,
    process_count: 1,
    growing: false,
    history: [
      { t: 1, rss: 400 * MIB, cpu: null },
      { t: 2, rss: 412 * MIB, cpu: 85.4 },
    ],
    ...over,
  };
}

function view(kernels: unknown[]) {
  return {
    sampled_at: 1,
    sampler: "ps",
    host: { cpu_count: 18, memory_total_bytes: 48 * 1024 * MIB, disk: { total_bytes: 500 * 1024 * MIB, free_bytes: 120 * 1024 * MIB } },
    kernels,
    totals: { kernels: kernels.length, rss_bytes: 0 },
  };
}

beforeEach(() => {
  resetKernelMonitor();
});

describe("G-72 kernel monitor data", () => {
  it("reads the route defensively and recomputes the totals", () => {
    const parsed = parseMonitor(view([row(), { key: "" }, row({ key: "gen-2", rss_bytes: 100 * MIB, history: "x" })]))!;
    expect(parsed.kernels.map((k) => k.key)).toEqual(["gen-1", "gen-2"]);
    expect(parsed.kernels[1]!.history).toEqual([]);
    expect(parsed.totals).toEqual({ kernels: 2, rss_bytes: 512 * MIB });
    expect(parseMonitor({ error: "x" })).toBeNull();
  });

  it("groups kernels by project, then session", () => {
    const parsed = parseMonitor(
      view([
        row(),
        row({ key: "gen-r", language: "r" }),
        row({ key: "gen-3", frame_id: "f-2", session_title: "QC" }),
        row({ key: "gen-4", frame_id: "f-9", project_id: "p-2", project_name: "Other" }),
      ]),
    )!;
    const groups = groupKernels(parsed.kernels);
    expect(groups.map((g) => g.project_id)).toEqual(["p-1", "p-2"]);
    expect(groups[0]!.sessions.map((s) => [s.frame_id, s.kernels.length])).toEqual([
      ["f-1", 2],
      ["f-2", 1],
    ]);
  });

  it("formats sizes and draws a sparkline only from two points", () => {
    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(412 * MIB)).toBe("412.0 MB");
    expect(formatBytes(1.5 * 1024 * MIB)).toBe("1.5 GB");
    expect(sparklinePoints([5], 10, 10)).toBe("");
    expect(sparklinePoints([0, 10], 10, 10)).toBe("0.0,10.0 10.0,0.0");
  });

  it("keeps the last answer when a read fails, and says why", async () => {
    await refreshKernelMonitor(async () => view([row()]));
    expect(kernelMonitor.value?.kernels).toHaveLength(1);
    await refreshKernelMonitor(async () => {
      throw new Error("HTTP 500");
    });
    expect(kernelMonitor.value?.kernels).toHaveLength(1);
    expect(kernelMonitorError.value).toBe("HTTP 500");
  });

  it("stops a session once at a time and reports a refusal", async () => {
    let release: () => void = () => undefined;
    const post = vi.fn(() => new Promise<void>((resolve) => (release = resolve)));
    const first = stopSessionKernels("f-1", post);
    expect(stoppingSessions.value.has("f-1")).toBe(true);
    expect(await stopSessionKernels("f-1", post)).toEqual({ ok: false });
    release();
    expect(await first).toEqual({ ok: true });
    expect(stoppingSessions.value.has("f-1")).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
    const refused = await stopSessionKernels("f-1", async () => {
      throw new Error("only the session owner or an admin may control its kernel");
    });
    expect(refused.ok).toBe(false);
    expect(refused.error).toContain("owner");
  });
});

describe("G-72 kernel monitor panel", () => {
  it("shows memory, CPU, idle time, cells and the last cell", () => {
    const parsed = parseMonitor(view([row()]))!;
    const text = textOf(KernelCard({ row: parsed.kernels[0]! }));
    expect(text).toContain(computeT("compute.memory", "412.0 MB"));
    expect(text).toContain(computeT("compute.cpu", "85%"));
    expect(text).toContain(computeT("compute.idleFor", computeT("compute.minutes", 2)));
    expect(text).toContain(computeT("compute.cells", 12));
    expect(text).toContain(computeT("compute.lastCell", "Fit k-means"));
    expect(text).toContain("model = fit(x)");
    expect(text).not.toContain(computeT("compute.growing"));
  });

  it("badges growing memory and a busy kernel", () => {
    const parsed = parseMonitor(view([row({ growing: true, state: "busy", last_cell: null })]))!;
    const text = textOf(KernelCard({ row: parsed.kernels[0]! }));
    expect(text).toContain(computeT("compute.growing"));
    expect(text).toContain(computeT("compute.busy"));
    expect(text).not.toContain(computeT("compute.idleFor", ""));
    expect(text).toContain(computeT("compute.noCells"));
  });

  it("offers Stop per session, disabled for someone who may not", () => {
    const parsed = parseMonitor(view([row(), row({ key: "k2", frame_id: "f-2", can_stop: false })]))!;
    const [mine, theirs] = groupKernels(parsed.kernels)[0]!.sessions;
    const stop = (s: typeof mine) =>
      find(SessionBlock({ session: s! }), (n) => n.props?.["data-action"] === "stop-session-kernels")!;
    expect(stop(mine).props!.disabled).toBe(false);
    expect(stop(theirs).props!.disabled).toBe(true);
    expect(stop(theirs).props!.title).toBe(computeT("compute.ownerOnly"));
  });

  it("opens in the dock through the published setActiveTab", () => {
    const setActiveTab = vi.fn();
    expect(openKernelMonitor({ setActiveTab })).toBe(true);
    expect(setActiveTab).toHaveBeenCalledWith("compute");
    expect(openKernelMonitor({})).toBe(false);
  });

  it("joins the dock strip once shown, and shows its own pane", async () => {
    class Node {
      children: Node[] = [];
      className = "";
      textContent = "";
      title = "";
      dataset: Record<string, string> = {};
      hidden = new Set<string>();
      classList = {
        add: (name: string) => {
          this.className += " " + name;
        },
        toggle: (name: string, on: boolean) => {
          if (on) this.hidden.add(name);
          else this.hidden.delete(name);
        },
      };
      onclick: (() => void) | null = null;
      set innerHTML(_value: string) {
        this.children = [];
      }
      appendChild(child: Node) {
        this.children.push(child);
        return child;
      }
    }
    const bar = new Node();
    const panes: Record<string, Node> = {};
    vi.stubGlobal("document", {
      getElementById: (id: string) => {
        if (id === "dock-tabs") return bar;
        if (id.startsWith("dock-")) return (panes[id] ||= new Node());
        return null;
      },
      createElement: () => new Node(),
    });
    try {
      const { renderDockTabs, setActiveTab } = await import("../artifacts/ui");
      const tabs = () => bar.children.map((tab) => tab.dataset.dockTab || "");
      renderDockTabs();
      expect(tabs()).not.toContain("compute");
      setActiveTab("compute");
      expect(tabs()).toContain("compute");
      expect(mountCompute).toHaveBeenCalled();
      expect(panes["dock-compute"]!.hidden.has("hidden")).toBe(false);
      expect(panes["dock-notebook"]!.hidden.has("hidden")).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("G-73: the sidebar line counts kernels and memory and opens the monitor", () => {
    expect(summaryText(null)).toBeNull();
    expect(summaryText(parseMonitor(view([]))!)).toBe(computeT("compute.summaryNone"));
    const two = parseMonitor(view([row(), row({ key: "k2", rss_bytes: 100 * MIB })]))!;
    expect(summaryText(two)).toBe(computeT("compute.summary", 2, "512.0 MB"));

    kernelMonitor.value = parseMonitor(view([row({ growing: true })]));
    const setActiveTab = vi.fn();
    vi.stubGlobal("setActiveTab", setActiveTab);
    try {
      const button = ComputeSummary() as VNode;
      expect(button.props!.id).toBe("compute-summary");
      expect(String(button.props!.class)).toContain("growing");
      expect(textOf(button)).toContain(computeT("compute.summary", 1, "412.0 MB"));
      (button.props!.onClick as () => void)();
      expect(setActiveTab).toHaveBeenCalledWith("compute");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("names the machine, the totals and an empty monitor", () => {
    const busy = parseMonitor(view([row()]))!;
    const text = textOf(MonitorBody({ view: busy, error: "" }));
    expect(text).toContain(computeT("compute.host", 18, "48.0 GB"));
    expect(text).toContain(computeCount("compute.totals", 1, "412.0 MB"));
    expect(text).toContain(computeT("compute.project", "Atlas"));
    const empty = parseMonitor(view([]))!;
    expect(textOf(MonitorBody({ view: empty, error: "" }))).toContain(computeT("compute.empty"));
  });

  it("H-61: one kernel and one cell are singular, two are plural", async () => {
    await setLang("en");
    const one = parseMonitor(view([row({ cells_run: 1 })]))!;
    expect(textOf(MonitorBody({ view: one, error: "" }))).toContain("1 kernel · 412.0 MB");
    expect(textOf(MonitorBody({ view: one, error: "" }))).not.toContain("1 kernels");
    expect(textOf(KernelCard({ row: one.kernels[0]! }))).toContain("1 cell");
    expect(textOf(KernelCard({ row: one.kernels[0]! }))).not.toContain("1 cells");
    const two = parseMonitor(view([row(), row({ key: "gen-2", cells_run: 2 })]))!;
    expect(textOf(MonitorBody({ view: two, error: "" }))).toContain("2 kernels · 824.0 MB");
    expect(textOf(KernelCard({ row: two.kernels[1]! }))).toContain("2 cells");
  });
});
