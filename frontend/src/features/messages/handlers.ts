/**
 * F-10 WS types: `text_reset` / `text_chunk` / `user_message`.
 *
 * Port of app.js:5220 and 5270-5276. Later lanes must not re-register these.
 * `step` / `plan_*` / `await_permission` stay F-11; `notebook_cell_*` stay F-14.
 */

import { noteHistoryMutation } from "../../stores/session";
import { eventFrameId, isStaleTurnEvent, mine } from "../ws/guards";
import { hasWsHandler, registerWsHandler } from "../ws/registry";
import type { WsMessage } from "../ws/types";
import { storedCandidateOwnsChunk } from "./identity";
import { messagesHost } from "./dom";
import { noteLiveProposedMemories } from "./memoryNote";
import { showLiveUserMessage } from "./list";
import { down } from "./scroll";
import { showSkillSuggestion } from "./skillSuggestion";
import { feed, startStream } from "./stream";
import { noteModelWait } from "./turnStatus";

/** The turn's request, broadcast to every tab viewing the session. */
function handleUserMessage(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (!mine(fid)) return;
  // null: this transcript already shows the row (a REST read, a replay).
  if (!showLiveUserMessage(m as Record<string, unknown>)) return;
  noteHistoryMutation();
  down();
}

function handleTextReset(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (mine(fid) && !isStaleTurnEvent(m)) { noteHistoryMutation(); startStream(); }
}

function handleTextChunk(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (!mine(fid) || isStaleTurnEvent(m)) return;
  noteHistoryMutation();
  feed(
    String(m.block_type || "text"),
    String(m.chunk || ""),
    m,
    storedCandidateOwnsChunk(m),
  );
}

/**
 * G-59: a model request of the open turn is being sent again; the status row
 * says which attempt of how many and why. Live only (the server does not
 * replay it), like the prose notice that follows it.
 */
function handleModelWait(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (!mine(fid) || isStaleTurnEvent(m)) return;
  noteModelWait(m as unknown as Record<string, unknown>);
}

/** G-107: the answer just delivered looks reusable; offer "Save as a skill". */
function handleSkillSuggestion(m: WsMessage): void {
  const fid = eventFrameId(m);
  if (!mine(fid) || isStaleTurnEvent(m)) return;
  showSkillSuggestion(m, messagesHost());
}

/** H-51: the capture after a turn proposed memories; Keep / Dismiss under the answer. */
function handleMemoryProposed(m: WsMessage): void {
  if (mine(eventFrameId(m))) noteLiveProposedMemories(m as unknown as Record<string, unknown>);
}

function registerUnlessPresent(type: string, handler: (m: WsMessage) => void): void {
  if (!hasWsHandler(type)) registerWsHandler(type, handler);
}

export function registerMessageHandlers(): void {
  registerUnlessPresent("text_reset", handleTextReset);
  registerUnlessPresent("text_chunk", handleTextChunk);
  registerUnlessPresent("user_message", handleUserMessage);
  registerUnlessPresent("model_wait", handleModelWait);
  registerUnlessPresent("skill_suggestion", handleSkillSuggestion);
  registerUnlessPresent("memory_proposed", handleMemoryProposed);
}
