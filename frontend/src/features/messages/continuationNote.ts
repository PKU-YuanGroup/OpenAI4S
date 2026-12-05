/**
 * H-79: "Continue in a new session".
 *
 * The Send menu's item posts the draft to `/frames/{id}/continuation`: the
 * server summarises this session, opens a new one in the same project and
 * sends it the draft. The new session opens with one note row (stored with a
 * `continuation` record) that links back to the session it came from and
 * lists the files it can bring over; the summary it carried is behind a
 * disclosure. Copy is local to this feature, in both languages.
 */

import "./continuationNote.css";
import { withBase } from "../../base-path";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { currentId, project } from "../../stores/session";
import { api, apiErrorText } from "../sessions/api";
import { binds } from "../sessions/binds";
import { hint, type MenuItem } from "../sessions/chrome";
import { framePath } from "../sessions/dom";
import { el } from "./dom";

const COPY: CopyTable = {
  en: {
    "continuation.menu": "Continue in a new session",
    "continuation.menuDesc":
      "Start a new session in this project with this message, a summary of this one and its files",
    "continuation.empty": "Type what the new session should do first",
    "continuation.noSession": "Open a session first",
    "continuation.working": "Summarising this session for the new one…",
    "continuation.notSent": "The new session is open, but the message was not sent: {0}",
    "continuation.failed": "Could not continue in a new session: {0}",
    "continuation.from": "Continued from “{0}”",
    "continuation.untitled": "an earlier session",
    "continuation.open": "Open the original session",
    "continuation.files": "{0} files from it can be brought over",
    "continuation.file": "1 file from it can be brought over",
    "continuation.summary": "What was carried over",
  },
  zh: {
    "continuation.menu": "在新会话里继续",
    "continuation.menuDesc": "用这条消息在本项目里开一个新会话，并带上本会话的摘要和文件",
    "continuation.empty": "请先写下新会话要做的事",
    "continuation.noSession": "请先打开一个会话",
    "continuation.working": "正在为新会话总结本会话……",
    "continuation.notSent": "新会话已打开，但消息没有发出：{0}",
    "continuation.failed": "未能在新会话里继续：{0}",
    "continuation.from": "接续自“{0}”",
    "continuation.untitled": "之前的一个会话",
    "continuation.open": "打开原会话",
    "continuation.files": "可从原会话带入 {0} 个文件",
    "continuation.file": "可从原会话带入 1 个文件",
    "continuation.summary": "带过来的内容",
  },
};

export const continuationT = copyLookup(COPY);

export type ContinuationRecord = {
  from_frame_id: string;
  from_title: string;
  summary: string;
  artifacts: Array<{ filename: string; version_id: string }>;
};

/** The record a stored row carries, or null when it is not a continuation note. */
export function continuationRecord(value: unknown): ContinuationRecord | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  const from = typeof raw.from_frame_id === "string" ? raw.from_frame_id : "";
  if (!from) return null;
  const artifacts = Array.isArray(raw.artifacts)
    ? raw.artifacts
        .filter((a): a is Record<string, unknown> => !!a && typeof a === "object")
        .map((a) => ({ filename: String(a.filename || ""), version_id: String(a.version_id || "") }))
        .filter((a) => a.filename)
    : [];
  return {
    from_frame_id: from,
    from_title: typeof raw.from_title === "string" ? raw.from_title : "",
    summary: typeof raw.summary === "string" ? raw.summary : "",
    artifacts,
  };
}

/** One `.continuation-note` row: where this session came from, and a way back. */
export function continuationNoteRow(record: ContinuationRecord): HTMLElement {
  const row = el("div", "continuation-note");
  row.dataset.fromFrameId = record.from_frame_id;
  const head = el("div", "continuation-head");
  head.appendChild(
    el("span", "lbl", continuationT("continuation.from", record.from_title || continuationT("continuation.untitled"))),
  );
  const link = el("a", "continuation-open", continuationT("continuation.open")) as HTMLAnchorElement;
  link.href = withBase(framePath(record.from_frame_id, project.value));
  link.onclick = (event?: MouseEvent) => {
    if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button === 1)) return;
    event?.preventDefault?.();
    void binds.openConversation(record.from_frame_id, project.value);
  };
  head.appendChild(link);
  row.appendChild(head);
  const count = record.artifacts.length;
  if (count) {
    row.appendChild(
      el(
        "div",
        "continuation-files",
        count === 1 ? continuationT("continuation.file") : continuationT("continuation.files", count),
      ),
    );
  }
  if (record.summary) {
    const details = el("details", "continuation-summary");
    details.appendChild(el("summary", "", continuationT("continuation.summary")));
    details.appendChild(el("pre", "continuation-text", record.summary));
    row.appendChild(details);
  }
  return row;
}

function composer(): HTMLTextAreaElement | null {
  return typeof document === "undefined" ? null : (document.getElementById("composer") as HTMLTextAreaElement | null);
}

let inFlight = false;

/** Post the draft as the first message of a new session that continues this one. */
export async function continueInNewSession(draft: string): Promise<boolean> {
  const origin = currentId.value;
  if (!origin) {
    hint(continuationT("continuation.noSession"), true);
    return false;
  }
  if (!draft.trim()) {
    hint(continuationT("continuation.empty"), true);
    return false;
  }
  if (inFlight) return false;
  inFlight = true;
  hint(continuationT("continuation.working"));
  try {
    const reply = (await api(`/frames/${encodeURIComponent(origin)}/continuation`, {
      method: "POST",
      body: JSON.stringify({ message: draft }),
    })) as { frame_id?: unknown; project_id?: unknown; sent?: unknown; error?: unknown };
    const frameId = typeof reply?.frame_id === "string" ? reply.frame_id : "";
    if (!frameId) throw new Error("no session was returned");
    const sent = reply.sent !== false;
    const box = composer();
    if (sent && box && box.value === draft) box.value = "";
    await binds.openConversation(frameId, typeof reply.project_id === "string" ? reply.project_id : project.value);
    if (!sent) hint(continuationT("continuation.notSent", String(reply.error || "")), true);
    return true;
  } catch (e) {
    hint(continuationT("continuation.failed", apiErrorText(e)), true);
    return false;
  } finally {
    inFlight = false;
  }
}

/** The Send menu's entry (G-46 menu, `sendMenu.ts`). */
export function continueMenuItem(): MenuItem {
  return {
    label: continuationT("continuation.menu"),
    desc: currentId.value ? continuationT("continuation.menuDesc") : continuationT("continuation.noSession"),
    icon: "share",
    onClick: () => void continueInNewSession(composer()?.value || ""),
  };
}
