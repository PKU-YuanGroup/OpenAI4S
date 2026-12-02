/**
 * R1-UIA-10: a finished `host.exec_background` job is also stored as a
 * Notebook row (TEAM-11): kernel "python — background", the job id as its
 * cell id, the job's whole run as its wall time. Drawn like any Cell it read
 * "Python [2]" / "produced by cell 2", a Cell the agent never ran. Wherever a
 * Cell row is drawn it now says it is that job: its id and how it ended.
 * The server's row is unchanged.
 */

import { nbT } from "./copy";
import { kernelLabel } from "./labels";

export type BackgroundJobState = "running" | "completed" | "failed" | "stopped";
export type BackgroundJob = { id: string; state: BackgroundJobState };

type CellLike = {
  kernel_id?: unknown;
  producing_cell_id?: unknown;
  status?: unknown;
  live?: unknown;
} | null | undefined;

/**
 * The job a row records, or null for any other row. Both marks are needed: a
 * conda env named "background" also gives a kernel id ending in it, but its
 * cells never carry a job id (`exec-…`).
 */
export function backgroundJob(cell: CellLike): BackgroundJob | null {
  if (!cell) return null;
  const kernel = String(cell.kernel_id || "");
  const id = String(cell.producing_cell_id || "");
  if (!/background$/.test(kernel) || !id.startsWith("exec-")) return null;
  const status = String(cell.status || (cell.live ? "running" : "ok"));
  let state: BackgroundJobState = "failed";
  if (status === "ok" || status === "done" || status === "completed") state = "completed";
  else if (status === "running" || status === "queued") state = "running";
  else if (status === "interrupted" || status === "cancelled" || status === "stopped") state = "stopped";
  return { id, state };
}

/** "background job exec-… · completed", in the UI language. */
export function backgroundJobText(job: BackgroundJob): string {
  return nbT("nb.cell.backgroundJob", job.id, nbT("nb.cell.backgroundJob." + job.state));
}

/** "produced by background job exec-… · completed", in the UI language. */
export function backgroundJobProducedBy(job: BackgroundJob): string {
  return nbT("nb.cell.backgroundJob.producedBy", job.id, nbT("nb.cell.backgroundJob." + job.state));
}

/** A Notebook cell's code-block head: "Python [2]", and for a job "Python [2] · background job exec-… · completed". */
export function cellHeadLabel(cell: CellLike & { language?: unknown; cell_index?: unknown }): string {
  const lang = String((cell && (cell.language || cell.kernel_id)) || "python");
  const idx = cell && cell.cell_index != null ? String(cell.cell_index) : "…";
  const job = backgroundJob(cell);
  return kernelLabel(lang) + " [" + idx + "]" + (job ? " · " + backgroundJobText(job) : "");
}
