/**
 * G-47: ask a side question without interrupting the session.
 *
 * `/btw <question>` in the composer (or the Send menu's "Ask a side question")
 * posts to `/frames/{id}/side-question`: one metered model call from the
 * session's context, stored nowhere. The answer shows in a dismissible card
 * above the composer; the running turn and its queue are untouched.
 */

import { effect } from "@preact/signals";
import { currentId } from "../../stores/session";
import { credentialMissing } from "../customize/models";
import { api, apiErrorText } from "../sessions/api";
import { hint } from "../sessions/chrome";
import "./composer.css";
import { composerT } from "./copy";

const BTW = /^\/btw(?:\s+([\s\S]*))?$/i;

/** The question of a `/btw` draft ("" when it names none), or null for any other text. */
export function sideQuestionText(text: string): string | null {
  const match = BTW.exec(String(text || "").trim());
  return match ? (match[1] || "").trim() : null;
}

/** Why a side question cannot be asked now, or "" when it can. */
export function sideQuestionUnavailable(): string {
  if (!currentId.value) return composerT("composer2.sideNoSession");
  if (credentialMissing.value) return composerT("composer2.sideNoModel");
  return "";
}

let inFlight = false;

let watching = false;

/** A card answers about the session it was asked in: a switch takes it away. */
function watchSession(): void {
  if (watching) return;
  watching = true;
  let first = true;
  effect(() => {
    void currentId.value;
    if (first) {
      first = false;
      return;
    }
    dismissSideQuestion();
  });
}

function card(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  let node = document.getElementById("side-card");
  if (node) return node;
  const strip = document.getElementById("queue-strip");
  const host = strip?.parentElement;
  if (!host || !strip) return null;
  node = document.createElement("section");
  node.id = "side-card";
  node.className = "side-card";
  node.setAttribute("role", "region");
  node.setAttribute("aria-label", composerT("composer2.sideHead"));
  host.insertBefore(node, strip);
  return node;
}

/** Remove the card (its ✕, Escape inside it, or a session switch). */
export function dismissSideQuestion(): void {
  if (typeof document === "undefined") return;
  document.getElementById("side-card")?.remove();
}

function paint(question: string, answer: string, state: "thinking" | "answer" | "error"): void {
  const node = card();
  if (!node) return;
  node.innerHTML = "";
  node.dataset.state = state;
  const head = document.createElement("div");
  head.className = "side-card-head";
  const title = document.createElement("span");
  title.className = "side-card-title";
  title.textContent = composerT("composer2.sideHead");
  const close = document.createElement("button");
  close.type = "button";
  close.className = "icon-ghost side-card-close";
  close.textContent = "✕";
  close.title = composerT("composer2.sideClose");
  close.setAttribute("aria-label", composerT("composer2.sideClose"));
  close.onclick = () => dismissSideQuestion();
  head.appendChild(title);
  head.appendChild(close);
  const q = document.createElement("div");
  q.className = "side-card-q";
  q.textContent = question;
  const a = document.createElement("div");
  a.className = "side-card-a";
  a.setAttribute("aria-live", "polite");
  a.textContent = state === "thinking" ? composerT("composer2.sideThinking") : answer;
  node.appendChild(head);
  node.appendChild(q);
  node.appendChild(a);
  node.onkeydown = (event: KeyboardEvent) => {
    if (event.key === "Escape") dismissSideQuestion();
  };
}

/** Ask, show the card, and answer in it. False when nothing was asked. */
export async function askSideQuestion(question: string): Promise<boolean> {
  const why = sideQuestionUnavailable();
  if (why) {
    hint(why, true);
    return false;
  }
  if (!question.trim()) {
    hint(composerT("composer2.sideEmpty"), true);
    return false;
  }
  if (inFlight) {
    hint(composerT("composer2.sideBusy"), true);
    return false;
  }
  const frameId = currentId.value as string;
  watchSession();
  inFlight = true;
  paint(question, "", "thinking");
  try {
    const r = (await api(`/frames/${encodeURIComponent(frameId)}/side-question`, {
      method: "POST",
      body: JSON.stringify({ question }),
    })) as { answer?: string };
    // The card belongs to the session it was asked in.
    if (currentId.value !== frameId) return true;
    paint(question, String((r && r.answer) || "") || composerT("composer2.sideNoAnswer"), "answer");
    return true;
  } catch (e) {
    if (currentId.value === frameId) paint(question, composerT("composer2.sideFailed", apiErrorText(e)), "error");
    return true;
  } finally {
    inFlight = false;
  }
}
