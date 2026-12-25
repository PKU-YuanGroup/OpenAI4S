/**
 * G-72: the kernel monitor's data. `GET /kernels/monitor` is sampled by the
 * daemon from outside the workers and rate-limited there; this module reads
 * it, keeps the last answer in a signal the panel (and the sidebar summary)
 * render from, groups the kernels by project and session, and stops a
 * session's kernels through `POST /kernels/monitor/stop`. The Notebook's Stop
 * goes through the same functions with its own route, so the two share one
 * request per session and one reading of the answer.
 */
import { signal } from "@preact/signals";
import { api, apiErrorText } from "../timeline/api";
import { computeT } from "./copy";

export type MonitorPoint = { t: number; rss: number; cpu: number | null };

export type LastCell = {
  cell_index: number | null;
  title: string | null;
  code: string;
  status: string | null;
  at: number | null;
};

export type KernelRow = {
  key: string;
  frame_id: string;
  session_title: string | null;
  project_id: string;
  project_name: string | null;
  language: string;
  generation_id: string | null;
  state: "busy" | "idle";
  turn_running: boolean;
  idle_s: number;
  cells_run: number;
  last_cell: LastCell | null;
  can_stop: boolean;
  rss_bytes: number | null;
  cpu_percent: number | null;
  process_count: number;
  growing: boolean;
  history: MonitorPoint[];
};

export type MonitorView = {
  sampled_at: number;
  sampler: string;
  host: {
    cpu_count: number | null;
    memory_total_bytes: number | null;
    disk: { total_bytes: number | null; free_bytes: number | null };
  };
  kernels: KernelRow[];
  totals: { kernels: number; rss_bytes: number };
};

export type SessionGroup = {
  frame_id: string;
  title: string | null;
  turn_running: boolean;
  can_stop: boolean;
  kernels: KernelRow[];
};

export type ProjectGroup = { project_id: string; project_name: string | null; sessions: SessionGroup[] };

/** The last answer; `null` before the first one. */
export const kernelMonitor = signal<MonitorView | null>(null);
/** Why the last read failed ("" when it did not). */
export const kernelMonitorError = signal("");
/** Sessions whose Stop is in flight. */
export const stoppingSessions = signal<ReadonlySet<string>>(new Set());

const num = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;
const str = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const rec = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" ? (value as Record<string, unknown>) : {};

function parseRow(raw: unknown): KernelRow | null {
  const row = rec(raw);
  const key = str(row.key);
  const frame = str(row.frame_id);
  if (!key || !frame) return null;
  const last = rec(row.last_cell);
  return {
    key,
    frame_id: frame,
    session_title: str(row.session_title),
    project_id: str(row.project_id) || "default",
    project_name: str(row.project_name),
    language: str(row.language) || "python",
    generation_id: str(row.generation_id),
    state: row.state === "busy" ? "busy" : "idle",
    turn_running: row.turn_running === true,
    idle_s: num(row.idle_s) ?? 0,
    cells_run: num(row.cells_run) ?? 0,
    last_cell:
      row.last_cell && typeof row.last_cell === "object"
        ? {
            cell_index: num(last.cell_index),
            title: str(last.title),
            code: typeof last.code === "string" ? last.code : "",
            status: str(last.status),
            at: num(last.at),
          }
        : null,
    can_stop: row.can_stop === true,
    rss_bytes: num(row.rss_bytes),
    cpu_percent: num(row.cpu_percent),
    process_count: num(row.process_count) ?? 0,
    growing: row.growing === true,
    history: (Array.isArray(row.history) ? row.history : [])
      .map((p) => rec(p))
      .filter((p) => num(p.rss) != null)
      .map((p) => ({ t: num(p.t) ?? 0, rss: num(p.rss) ?? 0, cpu: num(p.cpu) })),
  };
}

/** The route's answer, read defensively; `null` when it is not one. */
export function parseMonitor(raw: unknown): MonitorView | null {
  const body = rec(raw);
  if (!Array.isArray(body.kernels)) return null;
  const host = rec(body.host);
  const disk = rec(host.disk);
  const kernels = body.kernels.map(parseRow).filter((row): row is KernelRow => row != null);
  return {
    sampled_at: num(body.sampled_at) ?? 0,
    sampler: str(body.sampler) || "unavailable",
    host: {
      cpu_count: num(host.cpu_count),
      memory_total_bytes: num(host.memory_total_bytes),
      disk: { total_bytes: num(disk.total_bytes), free_bytes: num(disk.free_bytes) },
    },
    kernels,
    totals: {
      kernels: kernels.length,
      rss_bytes: kernels.reduce((sum, row) => sum + (row.rss_bytes || 0), 0),
    },
  };
}

export async function refreshKernelMonitor(read: () => Promise<unknown> = () => api("/kernels/monitor")): Promise<void> {
  try {
    const view = parseMonitor(await read());
    if (view) {
      kernelMonitor.value = view;
      kernelMonitorError.value = "";
    }
  } catch (error) {
    kernelMonitorError.value = apiErrorText(error);
  }
}

/** Kernels by project, then by session, in the order the daemon listed them. */
export function groupKernels(rows: readonly KernelRow[]): ProjectGroup[] {
  const projects: ProjectGroup[] = [];
  for (const row of rows) {
    let project = projects.find((p) => p.project_id === row.project_id);
    if (!project) {
      project = { project_id: row.project_id, project_name: row.project_name, sessions: [] };
      projects.push(project);
    }
    let session = project.sessions.find((s) => s.frame_id === row.frame_id);
    if (!session) {
      session = {
        frame_id: row.frame_id,
        title: row.session_title,
        turn_running: row.turn_running,
        can_stop: row.can_stop,
        kernels: [],
      };
      project.sessions.push(session);
    }
    session.kernels.push(row);
  }
  return projects;
}

/** H-93: the other sessions, summed for their folded row. */
export type OtherSessions = {
  groups: ProjectGroup[];
  sessions: number;
  kernels: number;
  /** Their kernels' memory; null when none of them could be read. */
  rss_bytes: number | null;
};

/**
 * H-93: take the session `frameId` out of `groups` and sum the rest. A
 * project left with no session is dropped from the others' list.
 */
export function splitCurrentSession(
  groups: readonly ProjectGroup[],
  frameId: string,
): { current: SessionGroup | null; others: OtherSessions } {
  let current: SessionGroup | null = null;
  const others: OtherSessions = { groups: [], sessions: 0, kernels: 0, rss_bytes: null };
  for (const project of groups) {
    const rest = project.sessions.filter((session) => {
      if (session.frame_id !== frameId) return true;
      current = session;
      return false;
    });
    if (!rest.length) continue;
    others.groups.push({ ...project, sessions: rest });
    for (const session of rest) {
      others.sessions += 1;
      for (const row of session.kernels) {
        others.kernels += 1;
        if (row.rss_bytes != null) others.rss_bytes = (others.rss_bytes || 0) + row.rss_bytes;
      }
    }
  }
  return { current, others };
}

/** "412.0 MB", "1.6 GB"; "—" when unknown. */
export function formatBytes(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value < 1024) return value + " B";
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + " KB";
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + " MB";
  return (value / 1024 ** 3).toFixed(1) + " GB";
}

export function formatIdle(seconds: number): string {
  if (seconds < 60) return computeT("compute.seconds", Math.max(0, Math.round(seconds)));
  if (seconds < 3600) return computeT("compute.minutes", Math.round(seconds / 60));
  return computeT("compute.hours", (seconds / 3600).toFixed(1));
}

/** SVG polyline points for a sparkline of `values` in a `width` × `height` box. */
export function sparklinePoints(values: readonly number[], width: number, height: number): string {
  const finite = values.filter((v) => Number.isFinite(v));
  if (finite.length < 2) return "";
  const max = Math.max(...finite);
  const min = Math.min(...finite);
  const span = max - min || 1;
  const step = width / (finite.length - 1);
  return finite
    .map((v, i) => `${(i * step).toFixed(1)},${(height - ((v - min) / span) * height).toFixed(1)}`)
    .join(" ");
}

/** What the daemon's answer to a stop proves about the session that was asked about. */
export type StopReceipt =
  /** Stopped; `cancelled` queued executions were dropped, the running one not counted. */
  | { kind: "stopped"; cancelled: number }
  /** Stopped, but the answer does not say how many queued executions were dropped. */
  | { kind: "stopped_uncounted" }
  /** The daemon holds no kernel for the session. */
  | { kind: "none" }
  /** Whether the kernel stopped is not known. */
  | { kind: "unconfirmed" };

/** A receipt, or why there is none: the server refused, or this page is already stopping that session. */
export type StopOutcome = StopReceipt | { kind: "refused"; error: string } | { kind: "busy" };

/**
 * Read `{ok, state, frame_id, cancelled_queued}`, which both stop routes
 * answer. The number is shown as fact, so one bad or repeated id makes the
 * list uncountable instead of one shorter.
 */
export function readStopReceipt(raw: unknown, frameId: string): StopReceipt {
  const body = rec(raw);
  if (body.ok !== true || body.frame_id !== frameId) return { kind: "unconfirmed" };
  if (body.state === "none") return { kind: "none" };
  if (body.state !== "stopped") return { kind: "unconfirmed" };
  const ids = body.cancelled_queued;
  if (!Array.isArray(ids) || !ids.every((id) => str(id) != null) || new Set(ids).size !== ids.length)
    return { kind: "stopped_uncounted" };
  return { kind: "stopped", cancelled: ids.length };
}

/** Sessions whose "stop the kernel?" is on screen. */
const askingToStop = new Set<string>();

/**
 * Put the question, unless this session's is already on screen or its stop is
 * already out. True only for the click whose question was answered yes.
 */
export async function askToStop(frameId: string, ask: () => Promise<boolean>): Promise<boolean> {
  if (askingToStop.has(frameId) || stoppingSessions.value.has(frameId)) return false;
  askingToStop.add(frameId);
  try {
    return await ask();
  } finally {
    askingToStop.delete(frameId);
  }
}

/**
 * Stop a session's kernels; the caller has already asked the user. Sent once:
 * a lost answer, a 5xx and an answer that is no receipt leave open whether the
 * kernel stopped, and a second stop could cancel work queued since the first.
 * Only a 4xx is the server saying that it stopped nothing.
 */
export async function stopSessionKernels(
  frameId: string,
  post: (frameId: string) => Promise<unknown> = (id) =>
    api("/kernels/monitor/stop", { method: "POST", body: JSON.stringify({ frame_id: id }) }),
): Promise<StopOutcome> {
  if (stoppingSessions.value.has(frameId)) return { kind: "busy" };
  stoppingSessions.value = new Set([...stoppingSessions.value, frameId]);
  startedAgain.delete(frameId);
  try {
    return readStopReceipt(await post(frameId), frameId);
  } catch (error) {
    const status = (error as { status?: unknown } | null)?.status;
    return typeof status === "number" && status >= 400 && status < 500
      ? { kind: "refused", error: apiErrorText(error) }
      : { kind: "unconfirmed" };
  } finally {
    const next = new Set(stoppingSessions.value);
    next.delete(frameId);
    stoppingSessions.value = next;
  }
}

/** How long after the answer the end of the same stop may still arrive over the socket. */
const STOP_EVENT_LAG_MS = 10_000;

/**
 * What the page last said about how a stop ended, and of which session: `say`
 * words it in the language of the moment, `error` marks one that could not be
 * confirmed.
 */
interface StopLine {
  frameId: string;
  say: () => string;
  error: boolean;
  at: number;
}

const NO_STOP_LINE: StopLine = { frameId: "", say: () => "", error: false, at: 0 };
let saidStopped = NO_STOP_LINE;
/** Sessions where something has started since they were stopped. The answer to that stop may still be under way. */
const startedAgain = new Set<string>();

/**
 * Remember the line that told the user how a kernel stop ended. Not when the
 * session is at work again: the answer came late, and what ends next there is
 * not the stopped turn.
 */
export function rememberStopLine(frameId: string, say: () => string, error = false): void {
  if (!startedAgain.has(frameId)) saidStopped = { frameId, say, error, at: Date.now() };
}

/** The socket's "kernel stopped", said as `say`. What started before it has been stopped too. */
export function noteStopped(frameId: string, say: () => string): void {
  startedAgain.delete(frameId);
  rememberStopLine(frameId, say);
}

/**
 * That line, for whatever of the same stop is still to come. The answer and the
 * events travel over two connections, and the socket's "kernel stopped", the
 * end of the stopped turn and the re-read of its transcript would each write
 * over, or clear, the number of cancelled items. Empty when nothing was
 * stopped just now, something has started since, another session was opened, or
 * the reader has put the line away.
 */
export function recentStopLine(): StopLine {
  return Date.now() - saidStopped.at < STOP_EVENT_LAG_MS ? saidStopped : NO_STOP_LINE;
}

export function forgetStopLine(): void {
  saidStopped = NO_STOP_LINE;
}

/**
 * A turn, or a Cell or kernel outside one, has started: how the last stop ended
 * is no longer the news. The server lets nothing start before it has sent
 * "kernel stopped", so a start that comes earlier is one that has been stopped,
 * sent again by a socket that was away.
 */
export function noteStart(): void {
  if (saidStopped.frameId) startedAgain.add(saidStopped.frameId);
  forgetStopLine();
}

/** Tests. */
export function resetKernelMonitor(): void {
  kernelMonitor.value = null;
  kernelMonitorError.value = "";
  stoppingSessions.value = new Set();
  askingToStop.clear();
  startedAgain.clear();
  forgetStopLine();
}
