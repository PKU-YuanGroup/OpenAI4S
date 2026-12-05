/**
 * G-46: the small menu beside Send (`#send-menu-btn`).
 *
 * Send itself is unchanged: it sends, or queues while a turn runs. The menu
 * offers the two other ways to send the draft: "Plan first" (this message in
 * plan mode, without switching plan mode on for the next ones), "Ask a
 * side question" (G-47, answered beside the conversation, never in it) and
 * "Continue in a new session" (H-79, `messages/continuationNote.ts`).
 */

import { onLanguageChange } from "../../i18n/runtime";
import { hint, openMenu, type MenuItem } from "../sessions/chrome";
import { grow } from "../sessions/dom";
import { composerT } from "./copy";
import { askSideQuestion, sideQuestionText, sideQuestionUnavailable } from "./sideQuestion";
import { continueMenuItem } from "../messages/continuationNote";

function composer(): HTMLTextAreaElement | null {
  return typeof document === "undefined" ? null : (document.getElementById("composer") as HTMLTextAreaElement | null);
}

/** The menu's entries for the current draft. */
export function sendMenuItems(sendPlan: (text: string) => unknown): MenuItem[] {
  const unavailable = sideQuestionUnavailable();
  return [
    {
      label: composerT("composer2.planFirst"),
      desc: composerT("composer2.planFirstDesc"),
      icon: "grid",
      onClick: () => {
        const draft = composer()?.value || "";
        if (!draft.trim()) {
          hint(composerT("composer2.sendMenuEmpty"), true);
          return;
        }
        void sendPlan(draft);
      },
    },
    {
      label: composerT("composer2.side"),
      // Disabled in all but name when it cannot run: the reason is the line under it.
      desc: unavailable || composerT("composer2.sideDesc"),
      icon: "message-square",
      onClick: () => {
        const box = composer();
        const draft = (box?.value || "").trim();
        const question = sideQuestionText(draft) ?? draft;
        void askSideQuestion(question).then((asked) => {
          if (asked && box && box.value.trim() === draft) {
            box.value = "";
            grow();
          }
        });
      },
    },
    continueMenuItem(),
  ];
}

/** Bound once from `bindComposer`. */
export function bindSendMenu(sendPlan: (text: string) => unknown): void {
  if (typeof document === "undefined") return;
  const button = document.getElementById("send-menu-btn");
  if (!button || button.dataset.menuBound) return;
  button.dataset.menuBound = "1";
  const label = () => {
    const text = composerT("composer2.sendMenu");
    button.title = text;
    button.setAttribute("aria-label", text);
  };
  label();
  onLanguageChange(label);
  button.setAttribute("aria-haspopup", "menu");
  button.onclick = (event) => {
    event.preventDefault();
    openMenu(button, sendMenuItems(sendPlan));
  };
}
