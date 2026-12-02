/**
 * H-88/H-89: tell the daemon which session the person has open.
 *
 * A session whose turn ended (failed, stopped, finished) stays on the home
 * board until it is opened. "Opened" is a per-person mark the daemon keeps
 * (`POST /frames/{id}/seen`): written when a session is opened, and again
 * when it is left or the page is hidden, so an ending the person watched in
 * the open session does not come back as unread.
 *
 * Marks are best effort: a refused or failed write keeps the card, nothing
 * else. The board's read waits for the writes in flight (`seenSettled`), so a
 * session just left does not flash back onto it.
 */
import { api } from "../sessions/api";
import { currentId } from "../../stores/session";

const inFlight = new Set<Promise<void>>();
let stop: (() => void) | null = null;

/** Mark one session seen now. Resolves when the write has settled. */
export function markSeen(frameId: string | null | undefined, keepalive = false): Promise<void> {
  const id = String(frameId || "").trim();
  if (!id) return Promise.resolve();
  const write: Promise<void> = api(`/frames/${encodeURIComponent(id)}/seen`, {
    method: "POST",
    body: "{}",
    keepalive,
  })
    .then(() => undefined, () => undefined)
    .finally(() => {
      inFlight.delete(write);
    });
  inFlight.add(write);
  return write;
}

/** Settles once every mark written so far has. */
export function seenSettled(): Promise<void> {
  if (!inFlight.size) return Promise.resolve();
  return Promise.all([...inFlight]).then(() => undefined);
}

/** Follow the open session: mark the one opened, and the one left. */
export function bootSeenMarks(): void {
  if (stop) return;
  let open: string | null = null;
  const unsubscribe = currentId.subscribe((next) => {
    const id = next ? String(next) : null;
    if (id === open) return;
    if (open) void markSeen(open);
    open = id;
    if (id) void markSeen(id);
  });
  // The person closes the tab or switches away while the session is open.
  const onHide = (): void => {
    if (document.visibilityState === "hidden" && open) void markSeen(open, true);
  };
  const listens = typeof document !== "undefined" && typeof document.addEventListener === "function";
  if (listens) document.addEventListener("visibilitychange", onHide);
  stop = () => {
    unsubscribe();
    if (listens) document.removeEventListener("visibilitychange", onHide);
  };
}

/** Tests only: forget the subscription and the writes in flight. */
export function resetSeenMarks(): void {
  if (stop) stop();
  stop = null;
  inFlight.clear();
}
