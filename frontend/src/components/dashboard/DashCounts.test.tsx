/**
 * G-35: the home header says how many sessions wait on the person and how
 * much memory the running kernels hold, beside "N running".
 */
import { describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({ useEffect: () => undefined, useState: (v: unknown) => [v, () => undefined] }));
vi.mock("../../features/sessions/boot", () => ({ bindWorkbench: () => Promise.resolve() }));
vi.mock("../../features/artifacts/boot", () => ({ finishArtifactsBoot: () => undefined }));
vi.mock("../../features/messages/components", () => ({ HistoryLoadStatus: () => null }));
vi.mock("./ModelSelect", () => ({ ModelKeyNotice: () => null, ModelSelect: () => null }));

import { kernelMonitor, type MonitorView } from "../../features/compute/monitor";
import { waitingFrameIds } from "../../features/sessions/dashboard";
import { setLang } from "../../i18n/runtime";
import { dashF } from "./copy";
import { DashComputeCount, dashComputeText } from "./DashCounts";
import { Shell } from "./Shell";

function view(kernels: number, rss: number): MonitorView {
  return {
    sampled_at: 0,
    sampler: "ps",
    host: { cpu_count: 4, memory_total_bytes: null, disk: { total_bytes: null, free_bytes: null } },
    kernels: [],
    totals: { kernels, rss_bytes: rss },
  };
}

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function findById(node: unknown, id: string): VNode | null {
  if (!node || typeof node !== "object") return null;
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = findById(child, id);
      if (hit) return hit;
    }
    return null;
  }
  const vnode = node as VNode;
  if (vnode.props?.id === id) return vnode;
  return findById(vnode.props?.children, id);
}

function containsType(node: unknown, type: unknown): boolean {
  if (!node || typeof node !== "object") return false;
  if (Array.isArray(node)) return node.some((child) => containsType(child, type));
  const vnode = node as VNode;
  return vnode.type === type || containsType(vnode.props?.children, type);
}

describe("the home header's counts", () => {
  it("has a waiting count and the kernel memory beside the running count", () => {
    const tree = Shell();
    expect(findById(tree, "dash-running-count")).not.toBeNull();
    expect(findById(tree, "dash-waiting-count")).not.toBeNull();
    expect(containsType(tree, DashComputeCount)).toBe(true);
  });

  it("counts each session waiting on the person once", () => {
    const attention = new Set(["f-approval", "f-restore"]);
    const running = [
      { id: "f-approval", awaiting_approval: true },
      { id: "f-older", awaiting_approval: true },
      { id: "f-busy", awaiting_approval: false },
    ];
    expect([...waitingFrameIds(attention, running)].sort()).toEqual(["f-approval", "f-older", "f-restore"]);
    expect(waitingFrameIds(new Set(), []).size).toBe(0);
  });

  it("shows kernel memory only once a kernel runs", () => {
    expect(dashComputeText(null)).toBeNull();
    expect(dashComputeText(view(0, 0))).toBeNull();
    const text = dashComputeText(view(2, 461.6 * 1024 * 1024));
    expect(text).toMatch(/MB/);
    expect(text).toMatch(/461/);

    kernelMonitor.value = null;
    expect(DashComputeCount()).toBeNull();
    kernelMonitor.value = view(1, 1024 * 1024 * 3);
    const node = DashComputeCount() as unknown as VNode;
    expect(node.props?.id).toBe("dash-compute");
    kernelMonitor.value = null;
  });

  it("H-61: names one running kernel in the singular", async () => {
    await setLang("en");
    kernelMonitor.value = view(1, 1024 * 1024 * 3);
    const one = String((DashComputeCount() as unknown as VNode).props?.title);
    kernelMonitor.value = view(2, 1024 * 1024 * 3);
    const two = String((DashComputeCount() as unknown as VNode).props?.title);
    kernelMonitor.value = null;
    expect(one).toBe(dashF("dash.count.computeTip.one", 1));
    expect(one).not.toContain("1 running kernels");
    expect(two).toBe(dashF("dash.count.computeTip", 2));
  });
});
