/**
 * G-73: the sidebar's compute line -- how many kernels run and how much
 * memory they hold -- which opens the kernel monitor. It reads the same
 * `kernelMonitor` signal as the dock pane; on its own it re-reads every
 * 15 s while the page is visible (the daemon rate-limits the sampling).
 */
import { useEffect } from "preact/hooks";
import { iconSvg } from "../icons/paths";
import { computeT } from "./copy";
import { openKernelMonitor } from "./index";
import { formatBytes, kernelMonitor, refreshKernelMonitor, type MonitorView } from "./monitor";

export const SUMMARY_POLL_MS = 15000;

/** "2 kernels · 461.6 MB", or that none runs; `null` before the first read. */
export function summaryText(view: MonitorView | null): string | null {
  if (!view) return null;
  if (!view.totals.kernels) return computeT("compute.summaryNone");
  return computeT("compute.summary", view.totals.kernels, formatBytes(view.totals.rss_bytes));
}

export function ComputeSummary() {
  useEffect(() => {
    void refreshKernelMonitor();
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      void refreshKernelMonitor();
    }, SUMMARY_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);
  const view = kernelMonitor.value;
  const meta = summaryText(view);
  const growing = !!view && view.kernels.some((row) => row.growing);
  return (
    <button
      id="compute-summary"
      class={"side-nav-item compute-summary" + (growing ? " growing" : "")}
      type="button"
      title={computeT("compute.summaryTitle")}
      onClick={() => void openKernelMonitor()}
    >
      <span class="ic" dangerouslySetInnerHTML={{ __html: iconSvg("grid", 16) }} />
      <span>{computeT("compute.tab")}</span>
      {meta ? <span class="compute-summary-meta">{meta}</span> : null}
    </button>
  );
}
