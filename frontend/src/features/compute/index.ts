import { h, render } from "preact";
import { ComputePanel } from "./ComputePanel";
import { computeT } from "./copy";
import { refreshKernelMonitor } from "./monitor";
import "./compute.css";

export { kernelMonitor, refreshKernelMonitor } from "./monitor";

let mounted = false;

/** Mount the kernel monitor into `#dock-compute` once; later shows refresh it. */
export function mountCompute(): void {
  if (typeof document === "undefined") return;
  if (mounted) {
    void refreshKernelMonitor();
    return;
  }
  const root = document.getElementById("dock-compute");
  if (!root) return;
  render(h(ComputePanel, {}), root);
  mounted = true;
}

/** The dock tab's label (feature-local copy; the generated extract stays untouched). */
export function computeTabLabel(): string {
  return computeT("compute.tab");
}

type DockHost = { setActiveTab?: (tab: string) => void };

/**
 * Show the monitor in the dock. Through the published `setActiveTab` (the
 * artifacts lane's `installArtifacts`), because the dock module imports this
 * one and a static import back would be a cycle.
 */
export function openKernelMonitor(host: DockHost = globalThis as unknown as DockHost): boolean {
  if (typeof host.setActiveTab !== "function") return false;
  host.setActiveTab("compute");
  return true;
}
