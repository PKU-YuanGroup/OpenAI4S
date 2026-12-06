/**
 * What the running turn is doing, in place, at the end of the conversation.
 *
 * Waiting on the model was most of a turn's wall time (single calls of a
 * minute or two) and the conversation showed nothing meanwhile: a small
 * "Running…" under the composer, and the cell being drafted only in the
 * Notebook tab. One row after the live turn now says which of five things is
 * going on -- thinking, writing a cell (N lines), running it, waiting for a
 * tool, waiting for the user's approval -- and for how long.
 *
 * The phase is derived, never stored: from `running`, the Notebook's live
 * cell, the open approval card, and the step cards still running inside the
 * live turn. So a missed event cannot leave it stuck on a phase the screen
 * contradicts, and the row is gone the moment the turn is.
 *
 * CHAT-7: "Thinking · 2 min 0 s" said nothing about a two-minute wait, and a
 * reload started it again at 0 beside a turn clock that kept the true time.
 * The model phase now says which of three things it is -- waiting for the
 * model's first words, the model writing, or a request being retried (the
 * server streams a notice for each retry, `completions.llm_retry_notice`) --
 * and counts from the later of the turn's server start and the end of the
 * turn's last cell or tool step, whose recorded times a reopen restores.
 */

import { effect, untracked } from "@preact/signals";
import { isReady } from "../../compat/stub";
import { LANG, onLanguageChange, t } from "../../i18n/runtime";
import { _liveCell } from "../../stores/notebook";
import { S } from "../timeline/s";
import { currentId } from "../../stores/session";
import { running, stepEls, stream as liveStream } from "../../stores/stream";
import { onSessionEvent } from "../ws/connect";
import { approvalPendingFor, pendingApprovalCard, pendingQuestionCard, questionPendingFor } from "./approval";
import { el, messagesHost } from "./dom";
import { isProgressLine } from "./progress";
import { down } from "./scroll";

const COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    thinking: "Waiting for the model",
    reasoning: "The model is thinking",
    generating: "Writing the answer",
    retrying: "Retrying (attempt {0})",
    retryingOf: "Retrying (attempt {0} of {1})",
    reviewing: "Reviewing the answer",
    "reason.connection": "the connection to the model was interrupted",
    "reason.busy": "the model service is busy",
    "reason.rate_limited": "the model service is limiting requests",
    "reason.stream_timeout": "the model sent nothing for too long",
    "reason.header_timeout": "the model service sent no response for too long",
    httpStatus: "{0} (HTTP {1})",
    noReply: "request sent, no reply yet",
    writing: "Writing a cell",
    running: "Running the cell",
    tool: "Waiting for the tool",
    approval: "Waiting for your approval",
    question: "Waiting for your answer",
    reasonShow: "Show reasoning",
    reasonHide: "Hide reasoning",
    line: "{0} line so far",
    lines: "{0} lines so far",
    seconds: "{0} s",
    minutes: "{0} min {1} s",
  },
  zh: {
    thinking: "等待模型响应",
    reasoning: "模型正在思考",
    generating: "正在写回答",
    retrying: "正在重试（第 {0} 次）",
    retryingOf: "正在重试（第 {0} 次，共 {1} 次）",
    reviewing: "正在审阅回答",
    "reason.connection": "与模型服务的连接中断",
    "reason.busy": "模型服务暂时繁忙",
    "reason.rate_limited": "模型服务正在限流",
    "reason.stream_timeout": "模型长时间没有返回数据",
    "reason.header_timeout": "模型服务长时间没有响应",
    httpStatus: "{0}（HTTP {1}）",
    noReply: "请求已发出，尚未收到回复",
    writing: "正在编写单元",
    running: "正在运行单元",
    tool: "等待工具返回",
    approval: "等待你的审批",
    question: "等待你的回答",
    reasonShow: "查看思考过程",
    reasonHide: "收起思考过程",
    line: "已 {0} 行",
    lines: "已 {0} 行",
    seconds: "已 {0} 秒",
    minutes: "已 {0} 分 {1} 秒",
  },
};

function copy(key: string, ...args: Array<string | number>): string {
  let text = (COPY[LANG === "zh" ? "zh" : "en"] || COPY.en)[key] || key;
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(String(value));
  });
  return text;
}

export type TurnPhase = "thinking" | "writing" | "running" | "tool" | "reviewing" | "approval" | "question";

type LiveCell = { draft?: unknown; status?: unknown; source?: unknown; origin?: unknown };
type StepHandle = { card?: Node; step?: { status?: unknown; kind?: unknown } };

/**
 * The step still running inside the live turn (not an older turn's
 * leftover): "reviewing" when it is the Reviewer, which reads the answer
 * rather than waiting on a tool (G-59), else "tool"; null when none runs.
 */
function stepRunning(): "tool" | "reviewing" | null {
  const busy = runningSteps();
  if (!busy.length) return null;
  return busy.some((handle) => handle?.step?.kind === "review") ? "reviewing" : "tool";
}

function liveWrap(): HTMLElement | null {
  return (liveStream.value as { wrap?: HTMLElement } | null)?.wrap || null;
}

/** The steps running inside the live turn. */
function runningSteps(): StepHandle[] {
  const wrap = liveWrap();
  if (!wrap) return [];
  return Object.values((stepEls.value || {}) as Record<string, StepHandle | undefined>).filter(
    (handle): handle is StepHandle =>
      !!handle && !!handle.card && handle.step?.status === "running" && wrap.contains(handle.card),
  );
}

/** A positive time (ms) stamped on a card, else 0. */
function stamped(node: Node | null | undefined, key: "ts" | "startedAt"): number {
  const value = Number((node as HTMLElement | null | undefined)?.dataset?.[key]);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

/**
 * R1-UIA-8: when the wait on screen began, by its own record, or 0: the open
 * question's time (its event's `created_at`), the open approval's (a reopen
 * draws it from the stored request), the running cell's start, the running
 * step's (a reopen draws it from the stored step). A reload draws these
 * again, so the row counts on instead of starting at "1 s".
 */
function recordedPhaseStart(phase: TurnPhase): number {
  if (phase === "approval") return stamped(pendingApprovalCard(), "ts");
  if (phase === "question") return stamped(pendingQuestionCard(), "ts");
  let times: number[] = [];
  if (phase === "tool" || phase === "reviewing") times = runningSteps().map((handle) => stamped(handle.card, "ts"));
  else if (phase === "running") {
    const wrap = liveWrap();
    const cards = wrap && typeof wrap.querySelectorAll === "function" ? Array.from(wrap.querySelectorAll(".activity")) : [];
    times = (cards as HTMLElement[])
      .filter((card) => card.dataset && card.dataset.state === "running")
      .map((card) => stamped(card, "startedAt"));
  }
  times = times.filter(Boolean);
  // The steps: the first still running; the cells: the latest one started.
  return !times.length ? 0 : phase === "running" ? Math.max(...times) : Math.min(...times);
}

/** When the phase began: its recorded start, when earlier than when this page first saw it. */
function phaseSince(phase: TurnPhase, now: number): number {
  const recorded = recordedPhaseStart(phase);
  return recorded > 0 && recorded <= now ? Math.min(since, recorded) : since;
}

/** The phase the screen's own state implies, and the cell lines drafted so far. */
export function turnPhase(): { phase: TurnPhase; lines: number } | null {
  if (!running.value) return null;
  const cell = (_liveCell.value as LiveCell | null) || null;
  const lines = cell && cell.draft && typeof cell.source === "string" && cell.source ? cell.source.split("\n").length : 0;
  if (approvalPendingFor.value && approvalPendingFor.value === currentId.value) return { phase: "approval", lines: 0 };
  // H-80: `ask_user` blocks on the person, not on a tool.
  if (questionPendingFor.value && questionPendingFor.value === currentId.value) return { phase: "question", lines: 0 };
  const step = stepRunning();
  if (step) return { phase: step, lines: 0 };
  if (cell && !cell.draft && cell.status === "running" && cell.origin !== "notebook") return { phase: "running", lines: 0 };
  if (cell && cell.draft) return { phase: "writing", lines };
  return { phase: "thinking", lines: 0 };
}

function elapsedText(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(total / 60);
  return minutes ? copy("minutes", minutes, total % 60) : copy("seconds", total);
}

let row: HTMLElement | null = null;
let label: HTMLElement | null = null;
let detail: HTMLElement | null = null;
let note: HTMLElement | null = null;
let shownNote = "";
let summary: HTMLElement | null = null;
let shownSummary = "";
/** H-32: the button that shows the reasoning line, and whether the reader opened it. */
let reasonToggle: HTMLElement | null = null;
let shownToggle = "";
let reasonOpen = false;
let shown: TurnPhase | null = null;
let shownWords = "";
let since = 0;
let timer: ReturnType<typeof setInterval> | null = null;

/** When the running turn began on this page (the server's start is preferred). */
let localTurnStart = 0;
/** The latest end of a cell or tool step of the open session, in ms. */
let lastActivityEnd = 0;
/** Event order: the model's own text, and everything else the turn did. */
let order = 0;
let textOrder = 0;
let activityOrder = 0;
/** The latest retry: its attempt, and from a `model_wait` event how many in all and why. */
type Retry = { attempt: number; order: number; of?: number; reason?: string; status?: number };
let retry: Retry | null = null;
/** G-59: the latest line of the model's streamed reasoning, from a `model_wait` "thinking" event. */
let thought: { summary: string; order: number } | null = null;
/** The longest reasoning line the row shows (the server already truncates). */
const THOUGHT_CHARS = 200;

/** After this long waiting for a model with no retry, the row says the request is out (G-59). */
export const LONG_WAIT_MS = 30_000;

/** `completions.llm_retry_notice`, in either language: the attempt about to be made. */
const RETRY_NOTICE = /\(attempt (\d+)\)…_|（第 (\d+) 次）…_/;

/**
 * A chunk of the turn's prose arrived (`stream.ts` `feed`). The model's own
 * words mean it is writing; a retry notice that a request is being sent
 * again; a server progress line is the turn acting, not the model writing.
 */
export function noteModelText(chunk: string): void {
  const text = String(chunk || "");
  if (!text.trim()) return;
  order += 1;
  const notice = RETRY_NOTICE.exec(text);
  if (notice) {
    const attempt = Number(notice[1] || notice[2]) || 2;
    // The notice follows its `model_wait` event: keep what that said.
    retry = { ...(retry && retry.attempt === attempt ? retry : {}), attempt, order };
  }
  else if (isProgressLine(text)) activityOrder = order;
  else textOrder = order;
  if (shown) syncTurnStatus();
}

/**
 * G-59: a `model_wait` event of the open session. The server sends one per
 * transport retry with the attempt, how many attempts the call may make and a
 * fixed reason word, so the row can say "attempt 2 of 3" and why in the UI
 * language. The prose notice that follows it keeps these details.
 */
export function noteModelWait(event: Record<string, unknown> | null | undefined): void {
  if (!event) return;
  if (event.state === "thinking") {
    // G-59: what the model is thinking while it has no reply yet. The model's
    // own words, in its language; shown, never stored.
    const summary = typeof event.summary === "string" ? event.summary.replace(/\s+/g, " ").trim() : "";
    if (!summary) return;
    order += 1;
    thought = { summary: summary.length > THOUGHT_CHARS ? summary.slice(0, THOUGHT_CHARS - 1) + "…" : summary, order };
    if (shown) syncTurnStatus();
    return;
  }
  if (event.state !== "retrying") return;
  const attempt = Number(event.attempt);
  if (!Number.isFinite(attempt) || attempt < 2) return;
  const of = Number(event.attempts);
  const status = Number(event.status);
  order += 1;
  retry = {
    attempt,
    order,
    ...(Number.isFinite(of) && of >= attempt ? { of } : {}),
    ...(typeof event.reason === "string" ? { reason: event.reason } : {}),
    ...(Number.isInteger(status) && status > 0 ? { status } : {}),
  };
  if (shown) syncTurnStatus();
}

/**
 * A cell or tool step ended at `at` (ms): the model is asked again from
 * then on. A recorded card passes its recorded time, so a reopened running
 * session counts from when that really happened, not from the reload.
 */
export function noteTurnActivity(at: number = Date.now()): void {
  activityOrder = ++order;
  if (Number.isFinite(at) && at > lastActivityEnd) lastActivityEnd = at;
  if (shown) syncTurnStatus();
}

/** The running agent execution's own start, when the queue snapshot names it (`send/progress.ts`). */
function executionStart(): number | null {
  const owner = ((S.executionQueue || {}) as { owner?: { owner?: { kind?: unknown }; started_at?: unknown } }).owner;
  const startedAt = owner && owner.owner && owner.owner.kind === "agent" ? Number(owner.started_at) : NaN;
  return Number.isFinite(startedAt) && startedAt > 0 ? startedAt * 1000 : null;
}

/** When the model phase began: after the turn started and after its last cell or step ended. */
function modelPhaseSince(now: number): number {
  const turn = executionStart() ?? (localTurnStart || now);
  return Math.min(now, Math.max(turn, lastActivityEnd));
}

/** The retry the model phase is in: the latest thing the turn did was to send a request again. */
function currentRetry(): Retry | null {
  return retry && retry.order > Math.max(textOrder, activityOrder, thought ? thought.order : 0) ? retry : null;
}

/**
 * The reasoning line the model phase is in: the latest thing the turn did was
 * the model thinking (no reply text, cell, step or retry since).
 */
function currentThought(): string {
  const latest = Math.max(textOrder, activityOrder, retry ? retry.order : 0);
  return thought && thought.order > latest ? thought.summary : "";
}

/** What the model phase is: waiting, thinking, writing, or retrying a request. */
function modelPhaseWords(): string {
  const again = currentRetry();
  if (again) return again.of ? copy("retryingOf", again.attempt, again.of) : copy("retrying", again.attempt);
  if (currentThought()) return copy("reasoning");
  return textOrder > activityOrder ? copy("generating") : copy("thinking");
}

/**
 * The model phase's explanation (G-59): why a request is being sent again,
 * or, after a long wait with no retry, that the request is out and simply
 * has no reply yet. Empty otherwise.
 */
function modelPhaseNote(waited: number): string {
  const again = currentRetry();
  if (again && again.reason) {
    const words = (COPY[LANG === "zh" ? "zh" : "en"] || COPY.en)["reason." + again.reason];
    if (!words) return "";
    return again.status ? copy("httpStatus", words, again.status) : words;
  }
  if (again || textOrder > activityOrder || currentThought()) return "";
  return waited >= LONG_WAIT_MS ? copy("noReply") : "";
}

/** A status-line text that describes a moment, not the turn: replaced once the turn moves on. */
let passing: { text: string; at: number } | null = null;
/** A passing line that nothing replaced is stale after this long. */
const PASSING_MS = 8000;

function hintText(): string {
  if (typeof document === "undefined") return "";
  return document.getElementById("composer-hint")?.textContent || "";
}

/** `sessions/chrome` `hint`, by its window name (`sessions/dom` imports `scroll.ts`). */
function setHint(text: string): void {
  const fn = (globalThis as { hint?: unknown }).hint;
  if (isReady(fn)) (fn as (m: string, e?: boolean, s?: boolean) => void)(text, false, true);
}

/**
 * Call right after painting a status line that only describes a moment
 * ("resuming…", "now running your queued message"): it stayed for minutes.
 */
export function notePassingHint(): void {
  const text = hintText();
  passing = text ? { text, at: Date.now() } : null;
}

/**
 * "Still running in the background, resuming…" is true until the stream is
 * back, and that is the first event of the open session that arrives: it
 * stayed for the whole turn while the step cards were visibly updating
 * (SYNC-3). Without any event (a long model wait) the passing-line timer
 * still retires it.
 */
let resuming = "";

/** Call right after painting the resume line (messages/open.ts). */
export function noteResumingHint(): void {
  notePassingHint();
  resuming = passing ? passing.text : "";
}

/** A live event of the open session arrived (ws/connect.ts): the resume line has done its job. */
export function noteSessionEvent(): void {
  if (!resuming) return;
  const text = resuming;
  resuming = "";
  if (!running.value || hintText() !== text) return;
  if (passing && passing.text === text) passing = null;
  setHint(t("toast.running"));
}

/** Put "Running…" back if the moment's line is still the one on screen. */
function retirePassingHint(): void {
  const stale = passing;
  passing = null;
  if (stale && running.value && hintText() === stale.text) setHint(t("toast.running"));
}

function build(): void {
  row = el("div", "turn-status");
  // Announced when the phase changes; the counters beside it are not.
  row.setAttribute("role", "status");
  row.setAttribute("aria-live", "polite");
  const dot = el("span", "ts-dot");
  dot.setAttribute("aria-hidden", "true");
  label = el("span", "ts-label");
  detail = el("span", "ts-detail");
  detail.setAttribute("aria-hidden", "true");
  // Why the wait is long (G-59): rewritten only when it changes, so the
  // polite region reads it once.
  note = el("span", "ts-note");
  // G-59: the model's latest reasoning line. It changes every second or so,
  // so it is kept out of the polite region's announcements. H-32: it is
  // behind a button, closed by default: streamed into the row it read as
  // fragments of the model's English reasoning in a Chinese session.
  summary = el("span", "ts-summary");
  summary.id = "turn-status-reasoning";
  summary.setAttribute("aria-live", "off");
  summary.hidden = true;
  reasonToggle = el("button", "ts-reason");
  reasonToggle.setAttribute("type", "button");
  reasonToggle.setAttribute("aria-controls", summary.id);
  reasonToggle.setAttribute("aria-expanded", "false");
  reasonToggle.hidden = true;
  reasonToggle.onclick = () => {
    reasonOpen = !reasonOpen;
    syncTurnStatus();
  };
  row.appendChild(dot);
  row.appendChild(label);
  row.appendChild(detail);
  row.appendChild(note);
  row.appendChild(reasonToggle);
  row.appendChild(summary);
}

/** After the live turn, or at the end while its first event is still to come. */
function place(): void {
  const host = messagesHost();
  if (!host || !row) return;
  const wrap = (liveStream.value as { wrap?: HTMLElement } | null)?.wrap;
  const after = wrap && wrap.parentNode === host ? wrap.nextSibling : null;
  if (wrap && wrap.parentNode === host) {
    if (after !== row) host.insertBefore(row, after);
  } else if (row.parentNode !== host || row.nextSibling) host.appendChild(row);
}

function stop(): void {
  if (timer) clearInterval(timer);
  timer = null;
  row?.remove();
  // H-33: the row is reused by the next turn, and its parts are written only
  // when their text changes. Forgetting what was written without clearing it
  // left "request sent, no reply yet" beside the next turn's streaming answer.
  for (const part of [label, detail, note, summary]) {
    if (part) part.textContent = "";
  }
  if (summary) {
    summary.title = "";
    summary.hidden = true;
  }
  if (reasonToggle) {
    reasonToggle.textContent = "";
    reasonToggle.hidden = true;
    reasonToggle.setAttribute("aria-expanded", "false");
  }
  shownToggle = "";
  reasonOpen = false;
  shown = null;
  shownWords = "";
  shownNote = "";
  shownSummary = "";
  passing = null;
  resuming = "";
  localTurnStart = 0;
  // The next turn's model phase starts from its own events: the answer this
  // one streamed made the next row open on "Writing the answer".
  textOrder = activityOrder = 0;
  retry = null;
  thought = null;
}

/** Another session opened: what this one's cards ended at says nothing about it. */
function forgetSessionActivity(): void {
  lastActivityEnd = 0;
  textOrder = activityOrder = 0;
  retry = null;
  thought = null;
}

/** Bring the row in line with the turn. Cheap; called on every relevant event. */
export function syncTurnStatus(now: number = Date.now()): void {
  const state = turnPhase();
  if (!state || typeof document === "undefined" || !messagesHost()) {
    stop();
    return;
  }
  if (!row) build();
  const appeared = !row?.isConnected;
  if (!localTurnStart) localTurnStart = now;
  if (state.phase !== shown) {
    // The first phase is the turn starting; any later one is the turn moving on.
    if (shown) {
      retirePassingHint();
      activityOrder = ++order;
    }
    shown = state.phase;
    since = now;
  } else if (passing && now - passing.at >= PASSING_MS) retirePassingHint();
  const model = state.phase === "thinking";
  const words = model ? modelPhaseWords() : copy(state.phase);
  // Rewritten only when it changes: the row is a polite live region.
  if (label && words !== shownWords) {
    label.textContent = words;
    shownWords = words;
  }
  if (detail) {
    const lines = state.lines === 1 ? "line" : "lines";
    const from = model ? modelPhaseSince(now) : phaseSince(state.phase, now);
    const parts = [state.lines ? copy(lines, state.lines) : "", elapsedText(now - from)];
    detail.textContent = parts.filter(Boolean).join(" · ");
  }
  if (note) {
    const why = model ? modelPhaseNote(now - modelPhaseSince(now)) : "";
    if (why !== shownNote) {
      note.textContent = why;
      shownNote = why;
    }
  }
  if (summary) {
    const line = model ? currentThought() : "";
    if (line !== shownSummary) {
      summary.textContent = line;
      summary.title = line;
      shownSummary = line;
    }
    // H-32: the status word and the time are the row; the reasoning line is
    // there only for a reader who asks for it.
    summary.hidden = !(line && reasonOpen);
    if (reasonToggle) {
      reasonToggle.hidden = !line;
      const words = line ? copy(reasonOpen ? "reasonHide" : "reasonShow") : "";
      if (words !== shownToggle) {
        reasonToggle.textContent = words;
        shownToggle = words;
      }
      reasonToggle.setAttribute("aria-expanded", reasonOpen && line ? "true" : "false");
    }
  }
  place();
  if (appeared) down();
  if (!timer) timer = setInterval(() => syncTurnStatus(), 1000);
}

let bound: Array<() => void> | null = null;

/** Bound once after the Shell has rendered (send.ts `bindComposer`). */
export function bindTurnStatus(): void {
  if (bound) return;
  onSessionEvent(noteSessionEvent);
  let openId: unknown = currentId.peek();
  bound = [
    effect(() => {
      const id = currentId.value;
      untracked(() => {
        if (id !== openId) {
          openId = id;
          forgetSessionActivity();
          // The row's counts restart for the session now on screen.
          shown = null;
          localTurnStart = 0;
        }
      });
    }),
    effect(() => {
      void running.value;
      void _liveCell.value;
      void approvalPendingFor.value;
      void questionPendingFor.value;
      void currentId.value;
      void liveStream.value;
      untracked(() => syncTurnStatus());
    }),
    // I18N-1: its words in the language just applied, at once.
    onLanguageChange(() => {
      if (shown) syncTurnStatus();
    }),
  ];
}

/** Test seam, and the page's teardown: no timer or effect outlives it. */
export function resetTurnStatus(): void {
  stop();
  forgetSessionActivity();
  onSessionEvent(null);
  bound?.forEach((dispose) => dispose());
  bound = null;
  row = null;
  label = null;
  detail = null;
  note = null;
  summary = null;
  reasonToggle = null;
  shownToggle = "";
  reasonOpen = false;
}
