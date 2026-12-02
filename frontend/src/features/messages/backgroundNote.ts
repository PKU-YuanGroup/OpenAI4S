/**
 * H-86: one line in the conversation when a background job the agent started
 * has ended -- completed, failed, or stopped (a turn's Stop also stops the jobs
 * that turn started) -- with how long it ran and the last line it printed.
 *
 * The server stores the row with a `background_exec` record and streams the
 * same record as `background_exec_finished`; both render here, in the UI
 * language. The row's stored text is the model's English note, so Copy and
 * exports keep a readable sentence.
 */

import { LANG } from "../../i18n/runtime";
import { stream as liveStream } from "../../stores/stream";
import { el, keepStripsLast, messagesHost } from "./dom";
import { placeInLiveStream, type LiveStream } from "./stream";

export type BackgroundExecRecord = {
  exec_id: string;
  state: "completed" | "failed" | "stopped";
  stopped_by?: "user" | "agent";
  duration_ms?: number;
  last_line?: string;
};

const COPY: Record<"en" | "zh", Record<string, string>> = {
  en: {
    completed: "Background job completed",
    failed: "Background job failed",
    stoppedUser: "Background job stopped by you",
    stoppedAgent: "Background job interrupted",
    after: "after {0}",
    last: "Last output: {0}",
    h: "{0} h {1} min",
    m: "{0} min {1} s",
    s: "{0} s",
  },
  zh: {
    completed: "后台任务已完成",
    failed: "后台任务失败",
    stoppedUser: "后台任务已被你停止",
    stoppedAgent: "后台任务已被中断",
    after: "运行了 {0}",
    last: "最后一行输出：{0}",
    h: "{0} 小时 {1} 分",
    m: "{0} 分 {1} 秒",
    s: "{0} 秒",
  },
};

function t(key: string, ...args: Array<string | number>): string {
  let text = (COPY[LANG === "zh" ? "zh" : "en"] || COPY.en)[key] || COPY.en[key] || key;
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(String(value));
  });
  return text;
}

/** The record from a stored row or a live event, or null when it is not one. */
export function backgroundExecRecord(value: unknown): BackgroundExecRecord | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  const state = raw.state;
  if (state !== "completed" && state !== "failed" && state !== "stopped") return null;
  const record: BackgroundExecRecord = { exec_id: String(raw.exec_id || ""), state };
  if (raw.stopped_by === "user" || raw.stopped_by === "agent") record.stopped_by = raw.stopped_by;
  if (typeof raw.duration_ms === "number" && Number.isFinite(raw.duration_ms)) {
    record.duration_ms = raw.duration_ms;
  }
  if (typeof raw.last_line === "string" && raw.last_line) record.last_line = raw.last_line;
  return record;
}

function durationText(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours) return t("h", hours, minutes);
  if (minutes) return t("m", minutes, seconds);
  return t("s", seconds);
}

/** The sentence the note shows. */
export function backgroundNoteText(record: BackgroundExecRecord): string {
  const head =
    record.state === "stopped"
      ? t(record.stopped_by === "user" ? "stoppedUser" : "stoppedAgent")
      : t(record.state);
  return typeof record.duration_ms === "number"
    ? head + " · " + t("after", durationText(record.duration_ms))
    : head;
}

/**
 * One `.bg-exec-note` row. Not a `.msg`: a later message is what retires an
 * earlier turn's Continue button, and this note is not one.
 */
export function backgroundNoteRow(record: BackgroundExecRecord): HTMLElement {
  const row = el("div", "bg-exec-note");
  row.dataset.execId = record.exec_id;
  row.dataset.state = record.state;
  row.appendChild(el("span", "lbl", backgroundNoteText(record)));
  if (record.last_line) row.appendChild(el("span", "bg-exec-last", t("last", record.last_line)));
  return row;
}

/** What a finished turn ends with (`list.ts` `historyTurns` adds these after every stored row of the turn). */
const TURN_END = ["msg-failure-meta", "skill-suggestion", "mem-note", "msg-actions"];

/**
 * R1-UIA-9: where a reopen draws the stored row. While a turn streams, at
 * that point of it, so what the model writes after the job ended reads below
 * the note. After the turn, in that turn above the rows it ended with. After
 * a stopped turn, or a question with no turn yet, a row of its own.
 */
function placeNote(host: HTMLElement, row: HTMLElement): void {
  const st = liveStream.value as LiveStream | null;
  if (st && st.wrap && host.contains(st.wrap)) {
    placeInLiveStream(row, st);
    return;
  }
  const turns = Array.from(host.children).filter((node) => node.classList?.contains("msg"));
  const last = turns[turns.length - 1] as HTMLElement | undefined;
  if (last && last.classList.contains("assistant") && !last.classList.contains("turn-stopped")) {
    const end = Array.from(last.children).find((node) => TURN_END.some((name) => node.classList?.contains(name)));
    last.insertBefore(row, end || null);
    return;
  }
  host.appendChild(row);
  keepStripsLast(host);
}

/** The live `background_exec_finished` event: one note, never two for a job. */
export function appendBackgroundNote(value: unknown): HTMLElement | null {
  const record = backgroundExecRecord(value);
  const host = messagesHost();
  if (!record || !host) return null;
  const seen = Array.from(host.querySelectorAll<HTMLElement>(".bg-exec-note")).some(
    (node) => node.dataset.execId === record.exec_id,
  );
  if (seen) return null;
  const row = backgroundNoteRow(record);
  placeNote(host, row);
  return row;
}
