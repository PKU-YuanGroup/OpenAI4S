/**
 * G-72: the Compute dock pane -- every live kernel this daemon runs for the
 * sessions this user may read, grouped by project and session: memory and CPU
 * with small sparklines, busy or idle, how long idle, Cells run, the last
 * Cell's title and code, a Growing badge, and Stop per session.
 *
 * H-93: inside a session, that session comes first under a "This session"
 * mark, and every other session folds into one summary row (how many
 * sessions, kernels and how much memory) that expands to the full list.
 */
import { useEffect, useRef } from "preact/hooks";
import { currentId } from "../../stores/session";
import { askConfirm } from "../chrome/dialog";
import { hint } from "../sessions/chrome";
import { computeCount, computeT } from "./copy";
import {
  askToStop,
  formatBytes,
  formatIdle,
  groupKernels,
  splitCurrentSession,
  kernelMonitor,
  kernelMonitorError,
  refreshKernelMonitor,
  rememberStopLine,
  sparklinePoints,
  stopSessionKernels,
  stoppingSessions,
  type KernelRow,
  type MonitorView,
  type ProjectGroup,
  type SessionGroup,
} from "./monitor";

/** While the pane is visible; the daemon rate-limits the sampling itself. */
export const PANEL_POLL_MS = 5000;

const SPARK_W = 72;
const SPARK_H = 18;

function Sparkline({ values, label }: { values: number[]; label: string }) {
  const points = sparklinePoints(values, SPARK_W, SPARK_H);
  if (!points) return null;
  return (
    <svg
      class="cm-spark"
      width={SPARK_W}
      height={SPARK_H}
      viewBox={`0 0 ${SPARK_W} ${SPARK_H}`}
      role="img"
      aria-label={label}
    >
      <title>{label}</title>
      <polyline points={points} fill="none" stroke="currentColor" stroke-width="1.5" />
    </svg>
  );
}

function languageLabel(language: string): string {
  return language === "r" ? computeT("compute.lang.r") : computeT("compute.lang.python");
}

export function KernelCard({ row }: { row: KernelRow }) {
  const cpu = row.cpu_percent == null ? computeT("compute.cpuUnknown") : computeT("compute.cpu", row.cpu_percent.toFixed(0) + "%");
  const last = row.last_cell;
  const lastName = last
    ? last.title || computeT("compute.lastCellNumbered", last.cell_index != null ? last.cell_index : "?")
    : "";
  return (
    <div class="cm-kernel" data-kernel-key={row.key} data-state={row.state}>
      <div class="cm-kernel-head">
        <span class="cm-lang">{languageLabel(row.language)}</span>
        <span class={"cm-state " + row.state}>{computeT(row.state === "busy" ? "compute.busy" : "compute.idle")}</span>
        {row.growing ? (
          <span class="cm-growing" title={computeT("compute.growingTitle")}>
            {computeT("compute.growing")}
          </span>
        ) : null}
      </div>
      <div class="cm-metrics">
        <span class="cm-metric">
          {computeT("compute.memory", formatBytes(row.rss_bytes))}
          <Sparkline values={row.history.map((p) => p.rss)} label={computeT("compute.memChart")} />
        </span>
        <span class="cm-metric">
          {cpu}
          <Sparkline
            values={row.history.map((p) => (p.cpu == null ? NaN : p.cpu))}
            label={computeT("compute.cpuChart")}
          />
        </span>
      </div>
      <div class="cm-facts">
        {row.state === "idle" ? <span>{computeT("compute.idleFor", formatIdle(row.idle_s))}</span> : null}
        <span>{computeCount("compute.cells", row.cells_run)}</span>
        {row.process_count > 1 ? <span>{computeT("compute.processes", row.process_count)}</span> : null}
      </div>
      {last ? (
        <details class="cm-last">
          <summary>{computeT("compute.lastCell", lastName)}</summary>
          <pre class="cm-code">
            <code>{last.code}</code>
          </pre>
        </details>
      ) : (
        <div class="cm-facts">{computeT("compute.noCells")}</div>
      )}
    </div>
  );
}

async function confirmAndStop(session: SessionGroup): Promise<void> {
  const name = () => session.title || computeT("compute.untitled");
  const ask = () =>
    askConfirm(computeT("compute.stopConfirm", name()), { danger: true, okLabel: computeT("compute.stop") });
  if (!(await askToStop(session.frame_id, ask))) return;
  const outcome = await stopSessionKernels(session.frame_id);
  if (outcome.kind === "refused") hint(computeT("compute.stopFailed", outcome.error), true);
  else if (outcome.kind === "none") hint(computeT("compute.stopNone", name()));
  else if (outcome.kind !== "busy") {
    const unconfirmed = outcome.kind === "unconfirmed";
    const line = () =>
      unconfirmed
        ? computeT("compute.stopUnconfirmed", name())
        : outcome.kind === "stopped"
          ? computeCount("compute.stopped", outcome.cancelled, name())
          : computeT("compute.stoppedUncounted", name());
    hint(line(), unconfirmed);
    rememberStopLine(session.frame_id, line, unconfirmed);
  }
  await refreshKernelMonitor();
}

export function SessionBlock({ session, current = false }: { session: SessionGroup; current?: boolean }) {
  const stopping = stoppingSessions.value.has(session.frame_id);
  return (
    <section class={current ? "cm-session current" : "cm-session"} data-frame-id={session.frame_id}>
      <div class="cm-session-head">
        {current ? <span class="cm-current-mark">{computeT("compute.current")}</span> : null}
        <span class="cm-session-title">{session.title || computeT("compute.untitled")}</span>
        <button
          type="button"
          class="outline-btn small danger cm-stop"
          data-action="stop-session-kernels"
          disabled={!session.can_stop || stopping}
          title={session.can_stop ? computeT("compute.stopTitle") : computeT("compute.ownerOnly")}
          onClick={() => void confirmAndStop(session)}
        >
          {computeT(stopping ? "compute.stopping" : "compute.stop")}
        </button>
      </div>
      {session.kernels.map((row) => (
        <KernelCard key={row.key} row={row} />
      ))}
    </section>
  );
}

function ProjectList({ groups }: { groups: readonly ProjectGroup[] }) {
  return (
    <>
      {groups.map((project) => (
        <div class="cm-project" key={project.project_id} data-project-id={project.project_id}>
          <div class="cm-project-head">{computeT("compute.project", project.project_name || project.project_id)}</div>
          {project.sessions.map((session) => (
            <SessionBlock key={session.frame_id} session={session} />
          ))}
        </div>
      ))}
    </>
  );
}

/**
 * H-93: the open session first, with its mark (or a line saying it has no
 * kernel), then the others folded into one expandable row. The native
 * `<details>` keeps its open state across the 5 s repaints.
 */
function CurrentFirst({ frameId, groups }: { frameId: string; groups: readonly ProjectGroup[] }) {
  const { current, others } = splitCurrentSession(groups, frameId);
  return (
    <>
      {current ? (
        <SessionBlock session={current} current />
      ) : (
        <div class="cm-note cm-current-none">
          <span class="cm-current-mark">{computeT("compute.current")}</span> {computeT("compute.currentNone")}
        </div>
      )}
      {others.sessions > 0 ? (
        <details class="cm-others">
          <summary>
            {computeT(
              "compute.others",
              computeCount("compute.sessionCount", others.sessions),
              computeCount("compute.kernelCount", others.kernels),
              formatBytes(others.rss_bytes),
            )}
          </summary>
          <ProjectList groups={others.groups} />
        </details>
      ) : null}
    </>
  );
}

export function MonitorBody({
  view,
  error,
  current = null,
}: {
  view: MonitorView | null;
  error: string;
  /** H-93: the session open in the workbench, or null on the home page. */
  current?: string | null;
}) {
  if (!view) return <div class="cm-note">{error ? computeT("compute.loadFailed", error) : "…"}</div>;
  const host = view.host;
  const groups = groupKernels(view.kernels);
  return (
    <>
      <div class="cm-host">
        <div>
          {computeT(
            "compute.host",
            host.cpu_count == null ? "—" : host.cpu_count,
            formatBytes(host.memory_total_bytes),
          )}
        </div>
        {host.disk.total_bytes != null ? (
          <div>{computeT("compute.disk", formatBytes(host.disk.free_bytes), formatBytes(host.disk.total_bytes))}</div>
        ) : null}
        <div class="cm-totals">
          {computeCount("compute.totals", view.totals.kernels, formatBytes(view.totals.rss_bytes))}
        </div>
      </div>
      {error ? <div class="cm-note err">{computeT("compute.loadFailed", error)}</div> : null}
      {view.sampler === "unavailable" ? <div class="cm-note">{computeT("compute.unavailable")}</div> : null}
      {groups.length === 0 ? <div class="cm-note">{computeT("compute.empty")}</div> : null}
      {groups.length && current ? <CurrentFirst frameId={current} groups={groups} /> : <ProjectList groups={groups} />}
    </>
  );
}

export function ComputePanel() {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    void refreshKernelMonitor();
    const timer = window.setInterval(() => {
      const pane = root.current?.closest(".dock-pane");
      if (pane && pane.classList.contains("hidden")) return;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      void refreshKernelMonitor();
    }, PANEL_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <div class="cm-root" ref={root}>
      <h2 class="cm-title">{computeT("compute.title")}</h2>
      <MonitorBody view={kernelMonitor.value} error={kernelMonitorError.value} current={currentId.value} />
    </div>
  );
}
