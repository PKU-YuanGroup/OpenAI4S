/**
 * P0-2: submission receipts for manual Notebook Cells -- the storage keys and
 * the read. Stateless; `kernel.ts` owns what the REPL does with an outcome.
 *
 * A manual Cell carries a `client_request_id` the page mints and stores
 * before the POST, under its own prefix (`openai4s.admission.*` is frozen and
 * means pins; `openai4s.message-receipt.*` means chat messages). Ids only: the
 * code stays in the editor it was typed in. A page whose answer was lost asks
 * `GET /frames/{fid}/kernel/admissions/{id}` instead of running the Cell a
 * second time.
 */

import { queueRefusalText } from "../chrome/queue-refusal";
import {
  executionPosition,
  forgetStamp,
  outstandingStamps,
  rememberStamp,
  stampGraceLeft,
  stampWithinGrace,
} from "../receipts/receipts";
import { notebookFetch } from "./cells";

export const REPL_RECEIPT_PREFIX = (fid: string): string => "openai4s.repl-receipt." + fid + ".";

/**
 * How long a just-minted key is protected from a 404: the POST that claims it
 * may not have reached the server yet (another tab's, or this one's behind a
 * slow proxy). Past it a 404 is taken at face value.
 */
export const REPL_RECEIPT_GRACE_MS = 60_000;
/** Automatic re-asks of an unconfirmed receipt before only "Check again" is left. */
export const REPL_RECEIPT_RETRIES = 3;
export const REPL_RECEIPT_RETRY_MS = 3000;

export function rememberReplReceipt(fid: string, id: string): void {
  rememberStamp(REPL_RECEIPT_PREFIX(fid), id);
}

export function forgetReplReceipt(fid: string, id: string): void {
  forgetStamp(REPL_RECEIPT_PREFIX(fid), id);
}

/** This session's stored keys, oldest first. */
export function outstandingReplReceipts(fid: string): string[] {
  return outstandingStamps(REPL_RECEIPT_PREFIX(fid));
}

/**
 * Whether storage holds a stamp for this key at all, a corrupt one included:
 * false when the write was refused (a full quota, blocked site data) or
 * storage cannot be read.
 */
function stampStored(fid: string, id: string): boolean {
  try {
    const s = (globalThis as { localStorage?: Storage }).localStorage;
    return !!s && s.getItem(REPL_RECEIPT_PREFIX(fid) + id) !== null;
  } catch {
    return false;
  }
}

/** Milliseconds left of the grace counted from a mint time kept in memory. */
function mintGraceLeft(minted: number): number {
  const now = Date.now();
  if (!Number.isFinite(minted) || minted <= 0 || minted > now) return 0;
  return Math.max(0, REPL_RECEIPT_GRACE_MS - (now - minted));
}

/**
 * Inside the grace, by the stored stamp. `minted` is the mint time a page
 * kept for its own submission; it stands in only when storage holds no stamp
 * for the key, so the guard does not collapse where storage refused the write.
 */
export function replReceiptWithinGrace(fid: string, id: string, minted?: number): boolean {
  if (minted !== undefined && !stampStored(fid, id)) return mintGraceLeft(minted) > 0;
  return stampWithinGrace(REPL_RECEIPT_PREFIX(fid), id, REPL_RECEIPT_GRACE_MS);
}

export function replReceiptGraceLeft(fid: string, id: string, minted?: number): number {
  if (minted !== undefined && !stampStored(fid, id)) return mintGraceLeft(minted);
  return stampGraceLeft(REPL_RECEIPT_PREFIX(fid), id, REPL_RECEIPT_GRACE_MS);
}

export type ReplReceiptRecord = {
  admission_state?: unknown;
  language?: unknown;
  branch_id?: unknown;
  job_id?: unknown;
  execution_id?: unknown;
  owner?: { kind?: unknown; id?: unknown } | null;
  producing_cell_id?: unknown;
  refusal?: { code?: unknown; status?: unknown } | null;
};

export type ReplReceiptOutcome =
  /** Queue-accepted. `active` only when the session's execution snapshot still names it. */
  | { kind: "accepted"; record: ReplReceiptRecord; active: boolean }
  | { kind: "refused"; record: ReplReceiptRecord }
  | {
      kind: "unconfirmed";
      reason: "pending" | "indeterminate" | "not_found" | "unavailable" | "offline";
      record?: ReplReceiptRecord;
    };

/**
 * Ask once. Read-only: a receipt is never a reason to send again. An accepted
 * receipt is checked against the execution snapshot, because "accepted" says
 * the queue took the Cell, not that it is still running.
 */
export async function queryReplReceipt(fid: string, id: string): Promise<ReplReceiptOutcome> {
  let record: ReplReceiptRecord | null = null;
  try {
    record = (await notebookFetch(
      `/frames/${encodeURIComponent(fid)}/kernel/admissions/${encodeURIComponent(id)}`,
    )) as ReplReceiptRecord | null;
  } catch (e) {
    const status = (e as { status?: unknown } | null)?.status;
    if (status === 404) return { kind: "unconfirmed", reason: "not_found" };
    if (typeof status === "number") return { kind: "unconfirmed", reason: "unavailable" };
    return { kind: "unconfirmed", reason: "offline" };
  }
  const state = record && record.admission_state;
  if (state === "accepted" && record) {
    let active = false;
    try {
      active =
        executionPosition(
          await notebookFetch(`/frames/${encodeURIComponent(fid)}/execution-queue`),
          record.execution_id,
        ) !== null;
    } catch {
      // Unreadable is not "still running": history is the safe place to look.
      active = false;
    }
    return { kind: "accepted", record, active };
  }
  if (state === "refused" && record) return { kind: "refused", record };
  // Only the server's own word is "indeterminate": that state is final, and
  // the REPL forgets a key it reads. An answer this page cannot read (a
  // proxy's page with a 200) settles nothing.
  return {
    kind: "unconfirmed",
    reason: state === "pending" ? "pending" : state === "indeterminate" ? "indeterminate" : "unavailable",
    record: record || undefined,
  };
}

/** Why the server did not take a manual Cell: in words where there are some, else its code. */
export function replRefusalText(record: ReplReceiptRecord | undefined): string {
  const refusal = record && record.refusal;
  return queueRefusalText(refusal) || String((refusal && refusal.code) || "refused");
}
