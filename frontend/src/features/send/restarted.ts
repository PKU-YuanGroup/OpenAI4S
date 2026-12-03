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
 *
 * R1-UIA-13: a question the user's Stop ended (R1-RUN-7: `cancelled`,
 * `reason: "turn_stopped"`, no answers) is settled the same way: "Not
 * answered: the turn was stopped", each question "Not answered", in the
 * page's language. Its card read the session's English summary on a Chinese
 * page with the stored sentence in an error block. Neutral (Stop's icon),
 * not amber: nothing went wrong, the person stopped the turn.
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
    "restart.stopped.meta": "Not answered: the turn was stopped",
    "restart.stopped.body": "The turn was stopped before this question was answered; nobody chose an answer.",
    "restart.step.meta": "Stopped: the app restarted while this was running",
    "restart.step.body": "The app restarted while this was running, so it did not finish.",
  },
  zh: {
    "restart.review.meta": "未完成：应用已重启",
    "restart.review.body": "应用重启了，这次审阅没有完成；没有核实任何内容。",
    "restart.question.meta": "未回答——应用已重启",
    "restart.question.body": "应用在这个问题得到回答之前重启了；本轮没有得到回答就结束了。",
    "restart.question.row": "未回答",
    "restart.stopped.meta": "未回答：本轮已停止",
    "restart.stopped.body": "这个问题得到回答之前，本轮已被停止；没有人选择答案。",
    "restart.step.meta": "已停止：运行期间应用重启了",
    "restart.step.body": "这一步运行期间应用重启了，所以没有完成。",
  },
};

const restartT = copyLookup(COPY);

type StepLike = { kind?: string; status?: string; input?: unknown; output?: unknown };

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

export type SettledKind = "review" | "question" | "stopped" | "step";

/**
 * Which card a restart (or a Stop, for a question) settled, or null for any other step.
 *
 * R1-UIA-14: R1-RUN-8 closes every other step a dead daemon left running
 * (`cancelled`, `{error, reason: "daemon_restart"}`), a Cell, a fetch, a
 * search, a delegation, a file read or a plan alike: "step".
 */
export function restartedStep(step: StepLike): SettledKind | null {
  if (step.status === "running") return null;
  const out = rec(step.output);
  const answered = Array.isArray(out.answers) && out.answers.length > 0;
  if (step.kind === "question" && out.reason === "turn_stopped" && !answered) return "stopped";
  if (out.reason !== "daemon_restart") return null;
  if (step.kind === "review") return out.verdict === "unavailable" ? "review" : null;
  if (step.kind === "question") return Array.isArray(out.answers) ? null : "question";
  return "step";
}

/** The card head's status words. */
export function restartedMeta(kind: SettledKind): string {
  return restartT(`restart.${kind}.meta`);
}

/** The card body: what happened and, for a question, what it asked. */
export function restartedBody(step: StepLike, kind: SettledKind): HTMLElement {
  if (kind === "review") return el("div", "review-detail", restartT("restart.review.body"));
  if (kind === "step") return el("div", "s-note", restartT("restart.step.body"));
  const box = el("div", "q-step");
  box.appendChild(el("div", "s-note", restartT(`restart.${kind}.body`)));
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
