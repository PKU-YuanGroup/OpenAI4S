import { formatBytes, kernelMonitor, type MonitorView } from "../../features/compute/monitor";
import { dashF } from "./copy";

/**
 * G-35: the home header's kernel memory ("461.6 MB compute"). It reads the
 * kernel monitor signal the sidebar Compute line keeps fresh (G-73); nothing
 * shows before the first read or while no kernel runs.
 */
export function dashComputeText(view: MonitorView | null): string | null {
  if (!view || !view.totals.kernels) return null;
  return dashF("dash.count.compute", formatBytes(view.totals.rss_bytes));
}

export function DashComputeCount() {
  const view = kernelMonitor.value;
  const text = dashComputeText(view);
  if (!text || !view) return null;
  return (
    <span
      id="dash-compute"
      class="dash-count compute"
      title={dashF(
        view.totals.kernels === 1 ? "dash.count.computeTip.one" : "dash.count.computeTip",
        view.totals.kernels,
      )}
    >
      {text}
    </span>
  );
}
