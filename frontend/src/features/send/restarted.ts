/**
 * R1-UIC-12: a review or a question the app's restart cut short.
 *
 * When the daemon dies while a review runs or a question waits, the next
 * daemon settles the step (`openai4s/server/reviews.py` and
 * `openai4s/host/questions.py` `settle_after_restart`): the review ends
 * `error` with `verdict: "unavailable", reason: "daemon_restart"`, the
 * question `cancelled` with `reason: "daemon_restart"`. Their `error` and
 * `summary` are worded in the daemon's language when it restarted.
 *
 * The review card read like any failed review ("The review could not finish.
 * The details are below.", a red ✗) and the question card showed the
 * daemon's English on a Chinese page in an error block. These say what
 * happened in the page's language, from `reason` alone: the check did not
 * finish and nothing was verified; the question was not answered.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";
import { el } from "../messages/dom";
import { publicText } from "../scrub/scrub";
import { readQuestions } from "./questionCard";

const COPY: CopyTable = {
  en: {
    "restart.review.meta": "Not finished: the app restarted",
    "restart.review.body": "The check did not finish because the app restarted; nothing was verified.",
    "restart.question.meta": "Not answered — the app restarted",
    "restart.question.body": "The app restarted before this question was answered; the turn ended without an answer.",
    "restart.question.row": "Not answered",
  },
  zh: {
    "restart.review.meta": "未完成：应用已重启",
    "restart.review.body": "应用重启了，这次审阅没有完成；没有核实任何内容。",
    "restart.question.meta": "未回答——应用已重启",
    "restart.question.body": "应用在这个问题得到回答之前重启了；本轮没有得到回答就结束了。",
    "restart.question.row": "未回答",
  },
};

const restartT = copyLookup(COPY);

type StepLike = { kind?: string; status?: string; input?: unknown; output?: unknown };

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

/** Which card a restart settled, or null for any other step. */
export function restartedStep(step: StepLike): "review" | "question" | null {
  if (step.status === "running") return null;
  const out = rec(step.output);
  if (out.reason !== "daemon_restart") return null;
  if (step.kind === "review" && out.verdict === "unavailable") return "review";
  if (step.kind === "question" && !Array.isArray(out.answers)) return "question";
  return null;
}

/** The card head's status words. */
export function restartedMeta(kind: "review" | "question"): string {
  return restartT(`restart.${kind}.meta`);
}

/** The card body: what happened and, for a question, what it asked. */
export function restartedBody(step: StepLike, kind: "review" | "question"): HTMLElement {
  if (kind === "review") return el("div", "review-detail", restartT("restart.review.body"));
  const box = el("div", "q-step");
  box.appendChild(el("div", "s-note", restartT("restart.question.body")));
  const questions = readQuestions(rec(step.input).questions);
  if (questions.length) {
    const list = el("div", "q-answers");
    for (const q of questions) {
      const row = el("div", "q-answer");
      row.appendChild(el("div", "q-answer-q", publicText(q.header || q.question, 200)));
      row.appendChild(el("div", "q-answer-a", restartT("restart.question.row")));
      list.appendChild(row);
    }
    box.appendChild(list);
  }
  return box;
}
