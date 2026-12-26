/**
 * A change to a session's files that the session gate refused, because a run, a
 * Cell, a background job or another change held the workspace (409
 * `trusted_capture_busy`).
 *
 * The gate answers before anything is written, so the same change can be made
 * again once that is over. The page printed the server's English sentence
 * and a request id instead, in either language, and said neither.
 */

import { copyLookup } from "../../i18n/copy";

const busyT = copyLookup({
  zh: { "session.busy.retry": "会话正忙，请等当前任务或后台任务结束后再试" },
  en: { "session.busy.retry": "the session is busy; try again when the current run or background job finishes" },
});

/** By status and code, not by class: every lane's `api()` throws an error class of its own. */
export function sessionBusy(error: unknown): boolean {
  const e = error as { status?: unknown; code?: unknown } | null;
  return !!e && e.status === 409 && e.code === "trusted_capture_busy";
}

/** The reason for a "... failed: {0}" line; null for any other error, which its own lane words. */
export function sessionBusyText(error: unknown): string | null {
  return sessionBusy(error) ? busyT("session.busy.retry") : null;
}
