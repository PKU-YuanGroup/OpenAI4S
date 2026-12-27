/**
 * A request that waited for its turn in the session and was then refused with
 * nothing done: it was cancelled while it waited (409 `execution_cancelled`),
 * or the session had switched to another branch by then (409 `branch_changed`).
 *
 * The page printed the server's English sentence for both, in either language.
 * Stopping the kernel is only one of the things that empty the queue, and the
 * server does not say which it was, so it is given as an example.
 */

import { copyLookup } from "../../i18n/copy";

const refusedT = copyLookup({
  zh: {
    "queue.refused.execution_cancelled":
      "还没轮到这次操作，它就被取消了（例如因为内核被停止），所以没有执行。需要的话请再试一次。",
    "queue.refused.branch_changed":
      "还没轮到这次操作，会话就切换到了另一个分支，所以没有执行。请先确认当前分支，需要的话再试一次。",
  },
  en: {
    "queue.refused.execution_cancelled":
      "this was cancelled before it got its turn, for example because the kernel was stopped, so nothing was done. Try again if you still want it.",
    "queue.refused.branch_changed":
      "the session switched to another branch before this got its turn, so nothing was done. Check which branch is open, then try again if you still want it.",
  },
});

/** The reason for a "... failed: {0}" line; "" for any other error, which its own lane words. */
export function queueRefusalText(error: unknown): string {
  const code = (error as { code?: unknown } | null | undefined)?.code;
  return code === "execution_cancelled" || code === "branch_changed" ? refusedT("queue.refused." + code) : "";
}

/**
 * Whether the status line says that a request of this window was cancelled. The
 * rest of the same Stop (the end of the turn it waited for, then "kernel
 * stopped") arrives a moment later. It tells whoever made the request less, so
 * it leaves that line alone.
 */
export function saysCancelled(): boolean {
  const line = typeof document === "undefined" ? null : document.querySelector("#composer-hint");
  return !!line?.textContent?.includes(refusedT("queue.refused.execution_cancelled"));
}
