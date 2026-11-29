/**
 * Submission-receipt helpers shared by the chat send path and the Notebook.
 *
 * Pure and dependency-free on purpose: `send/` already imports
 * `notebook/kernel`, so the Notebook importing `send/admission` for these
 * would close a cycle. Both import them from here instead.
 *
 * A receipt key is a 128-bit id the client mints and stores BEFORE dispatch,
 * one independent localStorage key per submission (never a container, so two
 * tabs cannot clobber each other), holding only its mint time. Every storage
 * access is guarded: a private window, a full quota or blocked site data
 * leaves the page working with nothing remembered.
 */

/** The one shape the server accepts: 32 lowercase hex characters. */
export const CLIENT_REQUEST_ID_RE = /^[0-9a-f]{32}$/;

/**
 * 128 bits from the platform CSPRNG as 32 lowercase hex characters. Throws
 * rather than fall back: a weak id is a key another submission can collide
 * with, and a collision answers one submission with another's receipt.
 */
export function mintClientRequestId(): string {
  const cryptoObj = (globalThis as { crypto?: Crypto }).crypto;
  if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
    throw new Error("a submission receipt requires crypto.getRandomValues");
  }
  const bytes = new Uint8Array(16);
  cryptoObj.getRandomValues(bytes);
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Where an execution stands in a session snapshot: 0 running, n queued, null absent. */
export function executionPosition(snapshot: unknown, executionId: unknown): number | null {
  if (!executionId || !snapshot || typeof snapshot !== "object") return null;
  const snap = snapshot as { owner?: { execution_id?: unknown } | null; queue?: unknown };
  if (snap.owner && snap.owner.execution_id === executionId) return 0;
  const queue = Array.isArray(snap.queue) ? (snap.queue as Array<Record<string, unknown>>) : [];
  const item = queue.find((row) => row && row.execution_id === executionId);
  if (!item) return null;
  const position = Number(item.queue_position);
  return Number.isFinite(position) && position > 0 ? position : 1;
}

function storage(): Storage | null {
  try {
    const s = (globalThis as { localStorage?: Storage }).localStorage;
    return s || null;
  } catch {
    return null;
  }
}

/** One independent write, stamped with the mint time. No read, so no race to lose. */
export function rememberStamp(prefix: string, id: string, now: number = Date.now()): void {
  try {
    storage()?.setItem(prefix + id, String(now));
  } catch {
    /* quota / private mode */
  }
}

export function forgetStamp(prefix: string, id: string): void {
  try {
    storage()?.removeItem(prefix + id);
  } catch {
    /* quota / private mode */
  }
}

/** Every id stored under `prefix`, oldest first; ties break on the id. */
export function outstandingStamps(prefix: string): string[] {
  const store = storage();
  if (!store) return [];
  const found: Array<[string, number]> = [];
  try {
    for (let i = 0; i < store.length; i++) {
      const key = store.key(i);
      if (key && key.startsWith(prefix)) {
        found.push([key.slice(prefix.length), Number(store.getItem(key)) || 0]);
      }
    }
  } catch {
    return [];
  }
  found.sort((a, b) => a[1] - b[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  return found.map((pair) => pair[0]).filter(Boolean);
}

/**
 * Whether a stored id is still inside its dispatch lease. A missing,
 * unparseable or future stamp is not a lease: trusting one would make a
 * corrupted value protect a key permanently.
 */
export function stampWithinGrace(prefix: string, id: string, graceMs: number): boolean {
  let raw: string | null = null;
  try {
    raw = storage()?.getItem(prefix + id) ?? null;
  } catch {
    return false;
  }
  const minted = Number(raw);
  if (!raw || !Number.isFinite(minted) || minted <= 0 || minted > Date.now()) return false;
  return Date.now() - minted < graceMs;
}

/** Milliseconds until a stored id leaves its lease; 0 when it already has (or has no stamp). */
export function stampGraceLeft(prefix: string, id: string, graceMs: number): number {
  let raw: string | null = null;
  try {
    raw = storage()?.getItem(prefix + id) ?? null;
  } catch {
    return 0;
  }
  const minted = Number(raw);
  if (!raw || !Number.isFinite(minted) || minted <= 0 || minted > Date.now()) return 0;
  return Math.max(0, graceMs - (Date.now() - minted));
}
