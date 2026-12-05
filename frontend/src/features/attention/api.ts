import { api } from "../sessions/api";
import { cardsFromItems, decisionsFirst, needsDecision, parseAttentionPage } from "./parse";
import { readPollFlags, shouldFetchAttention } from "./poll";
import { seenSettled } from "./seen";
import {
  attentionCards,
  attentionError,
  attentionHasMore,
  attentionLoading,
  attentionNextCursor,
  attentionReq,
} from "./state";
import { projects } from "../../stores/session";
import { DEFAULT_LIMIT } from "./types";
import type { AttentionPage, ProjectLike } from "./types";

export async function fetchAttentionPage(
  cursor?: string | null,
): Promise<AttentionPage> {
  const q = new URLSearchParams();
  q.set("limit", String(DEFAULT_LIMIT));
  if (cursor) q.set("cursor", cursor);
  const data = await api(`/attention?${q.toString()}`);
  return parseAttentionPage(data);
}

export async function refreshAttention(): Promise<void> {
  if (!shouldFetchAttention(readPollFlags())) return;
  const mine = attentionReq.value + 1;
  attentionReq.value = mine;
  attentionLoading.value = true;
  try {
    // H-88: a session just opened or left is marked seen before the board
    // is read, so its ended-session card does not flash back.
    await seenSettled();
    const page = await fetchAttentionPage();
    if (mine !== attentionReq.value) return;
    if (!shouldFetchAttention(readPollFlags())) return;
    // Decisions only: a running or queued session has its own Running card.
    // H-89: decisions above the cards that report how a turn ended.
    attentionCards.value = decisionsFirst(
      cardsFromItems(page.items, {
        projects: projects.value as ProjectLike[],
      }).filter(needsDecision),
    );
    attentionHasMore.value = page.has_more;
    attentionNextCursor.value = page.next_cursor;
    attentionError.value = null;
  } catch (err) {
    if (mine !== attentionReq.value) return;
    const message = err instanceof Error ? err.message : String(err);
    attentionError.value = message;
  } finally {
    if (mine === attentionReq.value) attentionLoading.value = false;
  }
}
