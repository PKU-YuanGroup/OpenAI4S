/**
 * F-10 message stream. Importing this module assigns the lane's contract
 * names onto `window` (the F-06 `bootWs()` / F-07 `t()` pattern) and
 * registers `text_reset` / `text_chunk`.
 *
 * Do not import `compat/window-exports` from here — that module installs
 * the S Proxy as a side effect and would clobber a test's own `window.S`.
 */

import { isReady } from "../../compat/stub";
import "./messages.css";
import { registerMessageHandlers } from "./handlers";
import { insertMessageByTime, renderStored } from "./list";
import { bindProposedMemories } from "./memoryNote";
import { openConversation, recoverConversation, alignHistoryAfterTurn, bindTranscriptLanguage, reconcileFinishedTurn } from "./open";
import { down, updateJumpPill } from "./scroll";
import { feed, flushRender, startStream, _mdStableCut } from "./stream";

export type { MdCutState, MdFence } from "./cut";
export {
  _mdStableCut,
  emptyMdCutState,
  mdStableCut,
  shouldAdvanceSealed,
} from "./cut";
export {
  bindStreamingPre,
  countNewlines,
  liveOutputDelta,
  toolMetaLabel,
} from "./delta";
export type { LiveOutputDelta, StreamingPreHandle } from "./delta";
export { $, el, ensureMessageDom, messagesHost } from "./dom";
export {
  MESSAGE_PAGE_SIZE,
  MESSAGE_WALK_MAX_PAGES,
  apiGet,
  fetchAllMessages,
  fetchOlderMessages,
  fetchRecentMessages,
} from "./fetch";
export { registerMessageHandlers } from "./handlers";
export {
  INITIAL_RENDER_BATCH,
  cancelFramedRender,
  insertMessageByTime,
  interleaveHistory,
  nextBatchEnd,
  renderEmptySession,
  renderStored,
  scheduleFramedRender,
  setRenderStoredStepImpl,
} from "./list";
export type { HistoryItem, StoredMessage } from "./list";
export { openConversation } from "./open";
export {
  bindMessageScroll,
  down,
  flushScrollNow,
  messagesAtBottom,
  paintJumpPill,
  unbindMessageScroll,
  updateJumpPill,
} from "./scroll";
export {
  TOOL_LABELS,
  ensure,
  feed,
  flushRender,
  scheduleRender,
  sealText,
  startStream,
} from "./stream";
export type { LiveStream } from "./stream";
export { HistoryLoadStatus } from "./components";

export type MessagesTarget = Record<string, unknown>;

/**
 * Assign F-10 contract names. Safe to call more than once: WS handlers use
 * `registerUnlessPresent`. DOM-free: this runs at module import, before the
 * Shell renders `#messages`. A host created here was reused by Preact for
 * the Shell's first `<div>` (`#conn-banner`), taking the scroll listener with
 * it; `bindMessageScroll()` belongs after `render()`.
 */
export function installMessages(
  target: MessagesTarget = globalThis as unknown as MessagesTarget,
): void {
  registerMessageHandlers();
  // openConversation is owned here: F-13's is otherwise identical but paints
  // its first page with a synchronous forEach, which is the 640-message
  // stall this lane exists to remove. The fetch* names stay with F-13,
  // whose copies also drive the earlier-messages store and its hint.
  target.openConversation = openConversation;
  target.recoverConversation = recoverConversation;
  target.alignHistoryAfterTurn = alignHistoryAfterTurn;
  target.reconcileFinishedTurn = reconcileFinishedTurn;
  target.down = down;
  target.updateJumpPill = updateJumpPill;
  target.insertMessageByTime = insertMessageByTime;
  target.renderStored = renderStored;
  target.feed = feed;
  target.startStream = startStream;
  target.flushRender = flushRender;
  target._mdStableCut = _mdStableCut;
  // DOM-free: a language switch re-reads the open conversation (SYNC-20).
  bindTranscriptLanguage();
  // H-51: each committed transcript read shows the session's open proposals.
  bindProposedMemories();
}

const hostWindow = (globalThis as unknown as { window?: MessagesTarget }).window;
if (hostWindow) installMessages(hostWindow);

/** Capability check for this lane's window names. Uses `isReady`, not typeof. */
export function messagesReady(target: MessagesTarget = globalThis as unknown as MessagesTarget): boolean {
  return isReady(target.openConversation) && isReady(target.down);
}
