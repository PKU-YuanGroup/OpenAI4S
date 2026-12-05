/**
 * G-61: the card the agent's questions are answered on.
 *
 * `ask_user` pauses its turn like an approval and sends `question_request`
 * (up to four questions, two to four options each). The card pages through
 * them one at a time: each option a radio button with its description, pros,
 * cons and a "Recommended" badge, a free-text answer, and "Let the agent
 * decide"; Back, Skip (leave this one to the agent) and Next / Send answers.
 * Sending POSTs `/frames/{id}/questions/{question_id}`; `question_resolved`
 * settles every open copy. The answers then live on the step card the call
 * left (`question` kind, collapsed), and while the session's plan is a draft
 * "Change answers" reopens this card on them (PUT on the step).
 *
 * Plain buttons and a textarea throughout, so every control is reachable by
 * keyboard; nothing in the card is wider than the conversation column.
 *
 * H-81: the card fits a 900-pixel-high window. An option shows its label and
 * one line of its description; the rest of the description, the pros and the
 * cons open for the chosen option, or for every option with "Show details".
 * The question and its options scroll inside the card (`.q-body`), whose
 * height is bounded by the viewport, so Back / Skip / Next stay in view.
 */

import "./question.css";
import { LANG } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { planStatus } from "../../stores/stream";
import { approvalCopy, syncPendingApproval } from "../messages/approval";
import { el } from "../messages/dom";
import { down } from "../messages/scroll";
import { ensure, placeInLiveStream } from "../messages/stream";
import { api, apiErrorText } from "../sessions/api";
import { hint } from "../sessions/chrome";
import { publicText } from "../scrub/scrub";
// R1-UIC-19: a Stop's live receipt in the reopened card's words. restarted.ts
// reads `readQuestions` from here; both sides use the other only in calls.
import { restartedMeta } from "./restarted";

export type QuestionOption = {
  label: string;
  description?: string;
  pros?: string;
  cons?: string;
  recommended?: boolean;
};

export type Question = { id: string; header?: string; question: string; options: QuestionOption[] };

export type Answer = {
  id: string;
  question?: string;
  choice?: string | null;
  text?: string | null;
  decided_by?: string;
};

const COPY = {
  en: {
    title: "The agent has a question before it continues",
    page: "Question {0} of {1}",
    recommended: "Recommended",
    pros: "Pros",
    cons: "Cons",
    own: "Or answer in your own words",
    agent: "Let the agent decide",
    back: "Back",
    skip: "Skip",
    next: "Next",
    send: "Send answers",
    sending: "Sending…",
    sent: "Answers sent",
    settled: "This question was settled",
    failed: "The answers were not sent: {0}",
    youChose: "You chose: {0}",
    youSaid: "You said: {0}",
    leftToAgent: "Left to the agent",
    change: "Change answers",
    saved: "Answers changed: the plan will use them when you approve it",
    review: "Review your answers",
    moreDetails: "Show details",
    lessDetails: "Hide details",
    appAsks: "OpenAI4S asks",
    agentNote: "This question comes from the agent; what you type is sent to it.",
  },
  zh: {
    title: "智能体在继续之前有问题想问你",
    page: "第 {0} 题，共 {1} 题",
    recommended: "推荐",
    pros: "优点",
    cons: "缺点",
    own: "或者用你自己的话回答",
    agent: "让智能体决定",
    back: "上一题",
    skip: "跳过",
    next: "下一题",
    send: "提交回答",
    sending: "正在提交…",
    sent: "已提交回答",
    settled: "这个问题已经结束",
    failed: "回答未能提交：{0}",
    youChose: "你选择了：{0}",
    youSaid: "你说：{0}",
    leftToAgent: "交给智能体决定",
    change: "修改回答",
    saved: "回答已修改：批准计划时会按新的回答执行",
    review: "检查你的回答",
    moreDetails: "显示详情",
    lessDetails: "收起详情",
    appAsks: "由应用询问",
    agentNote: "这个问题来自智能体；你在这里输入的内容会发给它。",
  },
} as const;

/**
 * R1-UIC-5: a question that asks for an e-mail address or another contact
 * detail. A model's `ask_user` can copy the app's contact-e-mail card field
 * for field; only the daemon's `asked_by_app` mark tells them apart.
 */
const CONTACT_RE = /e-?mail|邮箱|电子邮件|联系方式|联系电话|电话号码|手机号|contact (?:details?|info|information|address)|phone number/i;

export function asksForContact(q: Question): boolean {
  return CONTACT_RE.test((q.header || "") + "\n" + q.question);
}

type CopyKey = keyof (typeof COPY)["en"];

export function questionCopy(key: CopyKey, ...args: Array<string | number>): string {
  let text: string = COPY[LANG === "en" ? "en" : "zh"][key];
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(String(value));
  });
  return text;
}

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

/** The questions an event or a stored step carries, defensively typed. */
export function readQuestions(value: unknown): Question[] {
  if (!Array.isArray(value)) return [];
  return value
    .map(rec)
    .filter((q) => typeof q.id === "string" && typeof q.question === "string" && Array.isArray(q.options))
    .map((q) => ({
      id: String(q.id),
      header: typeof q.header === "string" ? q.header : "",
      question: String(q.question),
      options: (q.options as unknown[]).map(rec).map((o) => ({
        label: String(o.label || ""),
        description: typeof o.description === "string" ? o.description : undefined,
        pros: typeof o.pros === "string" ? o.pros : undefined,
        cons: typeof o.cons === "string" ? o.cons : undefined,
        recommended: o.recommended === true,
      })),
    }));
}

/** One answer in words: the choice, the user's own text, or "left to the agent". */
export function answerWords(answer: Answer | undefined): string {
  if (!answer || answer.decided_by !== "user") return questionCopy("leftToAgent");
  const choice = answer.choice ? String(answer.choice) : "";
  const text = answer.text ? String(answer.text) : "";
  if (choice && text) return questionCopy("youChose", choice) + " — " + text;
  if (choice) return questionCopy("youChose", choice);
  return questionCopy("youSaid", text);
}

/** A card's state: which page, and what each question has so far. */
type Draft = { page: number; picks: Record<string, { choice: string | null; text: string; agent: boolean }> };

function emptyDraft(questions: Question[], prior: Answer[] = []): Draft {
  const picks: Draft["picks"] = {};
  for (const q of questions) {
    const before = prior.find((a) => a.id === q.id);
    picks[q.id] = {
      choice: before && before.decided_by === "user" && before.choice ? String(before.choice) : null,
      text: before && before.decided_by === "user" && before.text ? String(before.text) : "",
      agent: !!before && before.decided_by !== "user",
    };
  }
  return { page: 0, picks };
}

/** The body a card posts: one entry per question, as the user left it. */
export function draftAnswers(questions: Question[], draft: Draft): Array<{ id: string; choice?: string; text?: string }> {
  return questions.map((q) => {
    const pick = draft.picks[q.id] || { choice: null, text: "", agent: true };
    if (pick.agent) return { id: q.id };
    const out: { id: string; choice?: string; text?: string } = { id: q.id };
    if (pick.choice) out.choice = pick.choice;
    if (pick.text.trim()) out.text = pick.text.trim();
    return out;
  });
}

type Submit = (answers: ReturnType<typeof draftAnswers>) => Promise<void>;

let noteSeq = 0;

/**
 * The paging form for `questions`. `submit` sends the answers; the card turns
 * into a one-line receipt when it resolves.
 */
export function questionForm(
  questions: Question[],
  submit: Submit,
  prior: Answer[] = [],
  /** R1-UIC-5: the daemon's `asked_by_app` mark; never read from a question's fields. */
  opts: { askedByApp?: boolean } = {},
): HTMLElement {
  const askedByApp = opts.askedByApp === true;
  const card = el("div", "q-card" + (askedByApp ? " asked-by-app" : ""));
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", questionCopy(askedByApp ? "appAsks" : "title"));
  const noteId = "q-agent-note-" + ++noteSeq;
  const draft = emptyDraft(questions, prior);
  // A repaint rebuilds the controls; keyboard focus returns to the one used.
  let focusKey = "";
  const focusables: Record<string, HTMLElement> = {};
  // H-81: every option's details shown (the "Show details" toggle), and the
  // scrolling body of the last paint, so a repaint on the same page keeps
  // the user's scroll position.
  let showAll = false;
  let body: HTMLElement | null = null;
  let bodyPage = -1;
  // R1-UIC-4: one send at a time. Skip, or Send on a repainted card, sent a
  // second answer the daemon refuses (a live question) or that overwrote the
  // first (Change answers); a failed send gives the buttons back.
  let sending = false;
  const paint = (): void => {
    const keepScroll = body && bodyPage === draft.page ? body.scrollTop || 0 : 0;
    card.innerHTML = "";
    for (const key of Object.keys(focusables)) delete focusables[key];
    const q = questions[draft.page];
    if (!q) return;
    const pick = draft.picks[q.id]!;
    const head = el("div", "q-head");
    // R1-UIC-5: the app's own question says so; a model's never can.
    head.appendChild(
      askedByApp ? el("div", "q-eyebrow q-app", questionCopy("appAsks")) : el("div", "q-eyebrow", questionCopy("title")),
    );
    const meta = el("div", "q-meta");
    if (questions.length > 1) meta.appendChild(el("div", "q-page", questionCopy("page", draft.page + 1, questions.length)));
    if (q.options.some((o) => o.description || o.pros || o.cons)) {
      const more = el("button", "q-more", questionCopy(showAll ? "lessDetails" : "moreDetails"));
      more.setAttribute("type", "button");
      more.setAttribute("aria-expanded", showAll ? "true" : "false");
      focusables.more = more;
      more.onclick = () => {
        showAll = !showAll;
        focusKey = "more";
        paint();
      };
      meta.appendChild(more);
    }
    head.appendChild(meta);
    card.appendChild(head);
    body = el("div", "q-body");
    bodyPage = draft.page;
    card.appendChild(body);
    if (q.header) body.appendChild(el("div", "q-header", publicText(q.header, 40)));
    body.appendChild(el("div", "q-text", publicText(q.question, 500)));
    const group = el("div", "q-options");
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", publicText(q.question, 200));
    q.options.forEach((option, index) => {
      const selected = !pick.agent && pick.choice === option.label;
      const btn = el("button", "q-option" + (selected ? " selected" : ""));
      focusables["opt-" + index] = btn;
      btn.setAttribute("type", "button");
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", selected ? "true" : "false");
      const top = el("div", "q-option-top");
      top.appendChild(el("span", "q-option-label", publicText(option.label, 80)));
      if (option.recommended) top.appendChild(el("span", "q-badge", questionCopy("recommended")));
      btn.appendChild(top);
      // H-81: collapsed, an option is its label and one line of description.
      const open = showAll || selected;
      if (option.description) {
        btn.appendChild(el("div", "q-option-d" + (open ? "" : " clamp"), publicText(option.description, 300)));
      }
      if (open && option.pros) btn.appendChild(el("div", "q-option-pc pro", questionCopy("pros") + ": " + publicText(option.pros, 200)));
      if (open && option.cons) btn.appendChild(el("div", "q-option-pc con", questionCopy("cons") + ": " + publicText(option.cons, 200)));
      btn.onclick = () => {
        pick.choice = pick.choice === option.label && !pick.agent ? null : option.label;
        pick.agent = false;
        focusKey = "opt-" + index;
        paint();
      };
      group.appendChild(btn);
    });
    const agent = el("button", "q-option q-agent" + (pick.agent ? " selected" : ""));
    agent.setAttribute("type", "button");
    agent.setAttribute("role", "radio");
    agent.setAttribute("aria-checked", pick.agent ? "true" : "false");
    agent.appendChild(el("span", "q-option-label", questionCopy("agent")));
    focusables.agent = agent;
    agent.onclick = () => {
      pick.agent = !pick.agent;
      if (pick.agent) {
        pick.choice = null;
        pick.text = "";
      }
      focusKey = "agent";
      paint();
    };
    group.appendChild(agent);
    body.appendChild(group);
    const own = el("textarea", "q-own") as HTMLTextAreaElement;
    own.setAttribute("aria-label", questionCopy("own"));
    own.placeholder = questionCopy("own");
    own.rows = 2;
    own.value = pick.text;
    own.oninput = () => {
      pick.text = own.value;
      if (own.value.trim()) pick.agent = false;
    };
    body.appendChild(own);
    // R1-UIC-5: what is typed into a model's question goes to the model, so
    // one asking for an e-mail or a contact detail says so (the answer is
    // not blocked).
    if (!askedByApp && asksForContact(q)) {
      const note = el("div", "q-agent-note", questionCopy("agentNote"));
      note.setAttribute("id", noteId);
      own.setAttribute("aria-describedby", noteId);
      body.appendChild(note);
    }
    const nav = el("div", "q-nav");
    const disable = (...buttons: HTMLElement[]): void => {
      for (const button of buttons) button.setAttribute("disabled", "true");
    };
    if (draft.page > 0) {
      const back = el("button", "outline-btn small", questionCopy("back"));
      back.setAttribute("type", "button");
      back.onclick = () => {
        if (sending) return;
        draft.page -= 1;
        focusKey = "go";
        paint();
      };
      if (sending) disable(back);
      nav.appendChild(back);
    }
    const skip = el("button", "outline-btn small", questionCopy("skip"));
    skip.setAttribute("type", "button");
    const last = draft.page === questions.length - 1;
    const go = el("button", "approve-btn", questionCopy(sending ? "sending" : last ? "send" : "next"));
    go.setAttribute("type", "button");
    if (sending) disable(skip, go);
    const advance = (): void => {
      if (sending) return;
      if (!last) {
        draft.page += 1;
        focusKey = "opt-0";
        paint();
        return;
      }
      sending = true;
      disable(skip, go);
      go.textContent = questionCopy("sending");
      void submit(draftAnswers(questions, draft)).catch((error: unknown) => {
        sending = false;
        hint(questionCopy("failed", apiErrorText(error)), true);
        paint();
      });
    };
    skip.onclick = () => {
      if (sending) return;
      pick.agent = true;
      pick.choice = null;
      pick.text = "";
      advance();
    };
    go.onclick = advance;
    nav.appendChild(skip);
    nav.appendChild(go);
    focusables.go = go;
    card.appendChild(nav);
    if (keepScroll) body.scrollTop = keepScroll;
    const target = focusKey ? focusables[focusKey] : undefined;
    focusKey = "";
    if (target && typeof target.focus === "function") target.focus();
  };
  paint();
  return card;
}

/** The settled receipt: each question and what came of it. */
export function answeredSummary(questions: Question[], answers: Answer[]): HTMLElement {
  const box = el("div", "q-answers");
  for (const q of questions) {
    const row = el("div", "q-answer");
    row.appendChild(el("div", "q-answer-q", publicText(q.header || q.question, 200)));
    row.appendChild(el("div", "q-answer-a", publicText(answerWords(answers.find((a) => a.id === q.id)), 400)));
    box.appendChild(row);
  }
  return box;
}

/** Live cards by question id, so a replayed request is not painted twice. */
const liveCards = new Map<string, HTMLElement>();

export function renderQuestionRequest(m: Record<string, unknown>): void {
  const questionId = typeof m.question_id === "string" ? m.question_id : "";
  const frameId = typeof m.frame_id === "string" ? m.frame_id : currentId.value;
  const questions = readQuestions(m.questions);
  if (!questionId || !questions.length || !frameId) return;
  const existing = liveCards.get(questionId);
  if (existing && existing.isConnected) return;
  const wrap = el("div", "q-wrap");
  wrap.dataset.questionId = questionId;
  // R1-UIA-8: when it was asked (a reconnect replays the same event), so the status row counts from then.
  if (Number(m.created_at) > 0) wrap.dataset.ts = String(Number(m.created_at));
  wrap.appendChild(
    questionForm(
      questions,
      async (answers) => {
        await api(`/frames/${frameId}/questions/${questionId}`, {
          method: "POST",
          body: JSON.stringify({ answers }),
        });
        settleQuestion(questionId, "answered");
      },
      [],
      // R1-UIC-5: the daemon's mark (live and in the reconnect replay).
      { askedByApp: m.asked_by_app === true },
    ),
  );
  liveCards.set(questionId, wrap);
  const st = ensure();
  if (st) placeInLiveStream(wrap, st);
  else if (typeof document !== "undefined") document.getElementById("messages")?.appendChild(wrap);
  down();
  // H-80: the session now waits on the person; every surface says so.
  syncPendingApproval({ reveal: true });
}

/** H-80: the one reminder before the agent decides by itself. */
export function remindQuestion(m: Record<string, unknown>): void {
  const questionId = typeof m.question_id === "string" ? m.question_id : "";
  const wrap = questionId ? liveCards.get(questionId) : undefined;
  if (!wrap || !wrap.isConnected) return;
  const left = typeof m.seconds_left === "number" ? m.seconds_left : 120;
  hint(approvalCopy("question.reminder", Math.max(1, Math.round(left / 60))));
  wrap.classList.add("reminded");
}

/**
 * `question_resolved` (or our own send): the card becomes a one-line receipt.
 * R1-UIC-19: `cancelled` is the broker's outcome when the turn's Stop ended
 * the wait (`openai4s/questions.py`); the step is then stored as
 * `reason: "turn_stopped"`, and the receipt says what the reopened card says.
 */
export function settleQuestion(questionId: string, outcome?: string): void {
  const wrap = liveCards.get(questionId);
  if (!wrap) return;
  liveCards.delete(questionId);
  wrap.innerHTML = "";
  wrap.classList.add("settled");
  const words =
    outcome === "answered"
      ? questionCopy("sent")
      : outcome === "cancelled"
        ? restartedMeta("stopped")
        : questionCopy("settled");
  wrap.appendChild(el("div", "q-settled", words));
  syncPendingApproval();
}

/**
 * A stored `question` step's body: the answers, and while the plan is a
 * draft a "Change answers" button that reopens the form on them.
 */
export function questionStepBody(step: { step_id?: string; input?: unknown; output?: unknown }): HTMLElement {
  const box = el("div", "q-step");
  const questions = readQuestions(rec(step.input).questions);
  const answers = (Array.isArray(rec(step.output).answers) ? rec(step.output).answers : []) as Answer[];
  box.appendChild(answeredSummary(questions, answers));
  if (planStatus.value === "draft" && step.step_id && questions.length) {
    const change = el("button", "outline-btn small q-change", questionCopy("change"));
    change.setAttribute("type", "button");
    change.onclick = (event?: Event) => {
      event?.stopPropagation?.();
      const fid = currentId.value;
      if (!fid) return;
      const form = questionForm(
        questions,
        async (next) => {
          const saved = rec(
            await api(`/frames/${fid}/questions/${step.step_id}`, {
              method: "PUT",
              body: JSON.stringify({ answers: next }),
            }),
          );
          const updated = (Array.isArray(saved.answers) ? saved.answers : []) as Answer[];
          step.output = { ...rec(step.output), answers: updated };
          box.replaceWith(questionStepBody(step));
          hint(questionCopy("saved"));
        },
        answers,
      );
      box.innerHTML = "";
      box.appendChild(form);
    };
    box.appendChild(change);
  }
  return box;
}
