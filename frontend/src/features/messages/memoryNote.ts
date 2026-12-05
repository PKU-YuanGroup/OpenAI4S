/**
 * H-51 (with the conversation halves of H-40 and H-45): one quiet line under
 * an answer when the turn noted or changed a memory.
 *
 * Memory used to change silently: the capture after a turn stored what it
 * read, and the person found dozens of entries in Settings later, many wrong.
 * Now each change has a row under the answer, in the UI language:
 *
 * - the agent's own changes -- `host.remember`, `memory_update`,
 *   `memory_forget` -- are already stored, so their row offers Undo. They
 *   arrive as `memory` steps (`output.memory` is the change record, `undo`
 *   the request that reverses it); a reload draws them from the stored steps
 *   (`list.ts`);
 * - what the automatic capture proposed, and the project facts a completion
 *   names (H-46), is `pending` until a person decides, so its row offers
 *   Keep and Dismiss (`POST /memory/{id}/confirm` / `dismiss`, scoped by the
 *   row's own `project_id`). It arrives as the `memory_proposed` event; a
 *   reload reads `GET /memory/pending`.
 *
 * A turn that noted nothing gets no line. The rows sit in one `.mem-note`
 * that is the turn's own (not a step card), so the turn's process fold never
 * hides it and it stays after the final answer.
 */

import "./memoryNote.css";
import { effect } from "@preact/signals";
import { copyLookup, type CopyTable } from "../../i18n/copy";
import { _openGen, currentId, historyContent, project } from "../../stores/session";
import { stream as liveStream } from "../../stores/stream";
import { api, ApiError, apiErrorText } from "../sessions/api";
import { publicText } from "../scrub/scrub";
import { el, messagesHost } from "./dom";
import { dropTurnGroupIfEmpty } from "./turnGroup";

const COPY: CopyTable = {
  en: {
    "memNote.remember": "Remembered",
    "memNote.update": "Corrected a memory",
    "memNote.forget": "Forgot",
    "memNote.pending": "Noted, needs your OK",
    "memNote.everywhere": "(every project)",
    "memNote.before": "Before: {0}",
    "memNote.undo": "Undo",
    "memNote.keep": "Keep",
    "memNote.dismiss": "Dismiss",
    "memNote.undone": "Undone",
    "memNote.kept": "Kept",
    "memNote.dismissed": "Dismissed",
    "memNote.gone": "This memory no longer exists.",
    "memNote.decided": "Already decided in Settings → Memory.",
    "memNote.title": "Saved memories carry over to later sessions (Settings → Memory).",
    "memNote.pendingFix": "Correction, needs your OK",
    "memNote.fix": "{0} → {1}",
    "memNote.replaced": "Replaced: {0}",
  },
  zh: {
    "memNote.remember": "已记住",
    "memNote.update": "已更正记忆",
    "memNote.forget": "已忘记",
    "memNote.pending": "已记下，待你确认",
    "memNote.everywhere": "（所有项目）",
    "memNote.before": "原来：{0}",
    "memNote.undo": "撤销",
    "memNote.keep": "保留",
    "memNote.dismiss": "不保留",
    "memNote.undone": "已撤销",
    "memNote.kept": "已保留",
    "memNote.dismissed": "未保留",
    "memNote.gone": "这条记忆已不存在。",
    "memNote.decided": "已在 设置 → 记忆 里处理过。",
    "memNote.title": "保存的记忆会带到之后的会话里（设置 → 记忆）。",
    "memNote.pendingFix": "更正，待你确认",
    "memNote.fix": "{0} → {1}",
    "memNote.replaced": "已替换：{0}",
  },
};

export const memoryNoteT = copyLookup(COPY);

type Rec = Record<string, unknown>;

export type MemoryAction = "remember" | "update" | "forget";

export type MemoryUndo = { method: "DELETE" | "PATCH" | "POST"; path: string; body: Rec | null };

/** One change the agent made (`host/memory.py` `change_record`). */
export type MemoryChange = {
  action: MemoryAction;
  memory_id: string;
  project_id: string;
  by: string;
  before: { content: string; block: string } | null;
  after: { content: string; block: string } | null;
  undo: MemoryUndo | null;
};

/**
 * One row the capture proposed and nobody has decided. `replaces` (R1-MEM-12):
 * the memory in effect a correction would replace, or `null`.
 */
export type ProposedMemory = {
  memory_id: string;
  project_id: string;
  block: string;
  content: string;
  replaces: { memory_id: string; content: string } | null;
};

function rec(value: unknown): Rec | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : null;
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function snapshot(value: unknown): MemoryChange["before"] {
  const r = rec(value);
  if (!r || !str(r.content)) return null;
  return { content: str(r.content), block: str(r.block) || "general" };
}

/**
 * The undo request, or null when it is not one of the three this line may
 * send: delete what was remembered, put the old wording back, restore what
 * was forgotten -- each a `/memory/{id}` path with its scope. The record is
 * the server's, but a stored row is still data: nothing else is sent.
 */
function undoRequest(value: unknown, action: MemoryAction): MemoryUndo | null {
  const r = rec(value);
  if (!r) return null;
  const path = str(r.path);
  const method = str(r.method).toUpperCase();
  const match = /^\/memory\/[A-Za-z0-9_.%-]+(\/restore)?\?project_id=[A-Za-z0-9_.%-]+$/.exec(path);
  if (!match) return null;
  const restore = !!match[1];
  const expected = action === "remember" ? "DELETE" : action === "update" ? "PATCH" : "POST";
  if (method !== expected || restore !== (action === "forget")) return null;
  const body = rec(r.body);
  if (action === "update" && !(body && typeof body.content === "string")) return null;
  return { method: expected, path, body: action === "update" ? body : null };
}

/** The change record a `memory` step carries in `output.memory`, or null. */
export function memoryChange(value: unknown): MemoryChange | null {
  const r = rec(value);
  if (!r) return null;
  const action = r.action;
  if (action !== "remember" && action !== "update" && action !== "forget") return null;
  const memoryId = str(r.memory_id);
  if (!memoryId) return null;
  return {
    action,
    memory_id: memoryId,
    project_id: str(r.project_id),
    by: str(r.by) || "agent",
    before: snapshot(r.before),
    after: snapshot(r.after),
    undo: undoRequest(r.undo, action),
  };
}

/** A stored or live step's change: `kind` "memory" (when given) and `output.memory`. */
export function stepMemoryChange(step: unknown): MemoryChange | null {
  const r = rec(step);
  if (!r) return null;
  if (r.kind != null && r.kind !== "memory") return null;
  return memoryChange(rec(r.output)?.memory);
}

/** Whether a stored step is a memory change (it is drawn here, not as a card). */
export function isMemoryStep(step: unknown): boolean {
  return rec(step)?.kind === "memory";
}

/** The usable rows of a `memory_proposed` event or a `GET /memory/pending` answer. */
export function proposedMemories(raw: unknown): ProposedMemory[] {
  if (!Array.isArray(raw)) return [];
  const out: ProposedMemory[] = [];
  for (const item of raw) {
    const r = rec(item);
    if (!r) continue;
    if (r.status != null && r.status !== "pending") continue;
    const memoryId = str(r.memory_id);
    const content = str(r.content);
    const scope = str(r.project_id);
    if (!memoryId || !content || !scope) continue;
    const old = rec(r.replaces);
    const replaces =
      old && str(old.memory_id) && str(old.content) ? { memory_id: str(old.memory_id), content: str(old.content) } : null;
    out.push({ memory_id: memoryId, project_id: scope, block: str(r.block) || "general", content, replaces });
  }
  return out;
}

// --------------------------------------------------------------------------
// The DOM
// --------------------------------------------------------------------------

const NOTE = "mem-note";
const ROW = "mem-note-row";

/**
 * How a row ended: its state, the word it then shows, and a line beside it.
 * The word and the line are copy keys, said when the row is drawn, so a row
 * redrawn after a language switch speaks the new language (R1-UIA-4).
 */
type Ending = { state: string; what: string | null; note?: string; arg?: string };

/** What a row already settled on this page (kept across a repaint of the transcript). */
const settled = new Map<string, Ending>();
const SETTLED_KEEP = 200;

function remember(key: string, ending: Ending): void {
  settled.delete(key);
  settled.set(key, ending);
  while (settled.size > SETTLED_KEEP) settled.delete(settled.keys().next().value as string);
}

/** Test seam. */
export function resetMemoryNotes(): void {
  settled.clear();
}

function has(node: Element | null | undefined, cls: string): boolean {
  return !!node && !!node.classList && node.classList.contains(cls);
}

function kids(node: Element | null | undefined): HTMLElement[] {
  return node && node.children ? (Array.from(node.children) as HTMLElement[]) : [];
}

function noteOf(wrap: HTMLElement): HTMLElement | null {
  return kids(wrap).find((node) => has(node, NOTE)) || null;
}

/** The row with `key` anywhere in the transcript (`.msg > .mem-note > row`). */
function findRow(key: string): HTMLElement | null {
  for (const turn of kids(messagesHost())) {
    const note = noteOf(turn);
    const row = note ? kids(note).find((node) => node.dataset && node.dataset.key === key) : null;
    if (row) return row;
  }
  return null;
}

/**
 * The note keeps to the end of its turn, ahead of the turn's action row and
 * anything after it, so it reads as the line under the answer.
 */
export function placeMemoryNoteLast(wrap: HTMLElement | null | undefined): void {
  if (!wrap) return;
  const note = noteOf(wrap);
  if (!note) return;
  const actions = kids(wrap).find((node) => has(node, "msg-actions"));
  wrap.insertBefore(note, actions || null);
}

function ensureNote(wrap: HTMLElement): HTMLElement {
  let note = noteOf(wrap);
  if (!note) {
    note = el("div", NOTE);
    note.dataset.memoryNote = "1";
    note.title = memoryNoteT("memNote.title");
  }
  wrap.insertBefore(note, kids(wrap).find((node) => has(node, "msg-actions")) || null);
  return note;
}

function settle(row: HTMLElement, ending: Ending): void {
  row.dataset.state = ending.state;
  row.classList.add("settled");
  const label = kids(row).find((node) => has(node, "mem-note-what"));
  if (label && ending.what) label.textContent = memoryNoteT(ending.what);
  kids(row)
    .filter((node) => has(node, "mem-note-btn"))
    .forEach((node) => node.remove());
  say(row, ending.note ? memoryNoteT(ending.note, ending.arg ?? "") : "", false);
  remember(String(row.dataset.key || ""), ending);
}

function say(row: HTMLElement, text: string, error: boolean): void {
  const status = kids(row).find((node) => has(node, "mem-note-status"));
  if (!status) return;
  status.textContent = text;
  status.classList.toggle("err", error);
}

function busy(row: HTMLElement, on: boolean): void {
  kids(row)
    .filter((node) => has(node, "mem-note-btn"))
    .forEach((node) => ((node as HTMLButtonElement).disabled = on));
}

function code(error: unknown): string {
  return error instanceof ApiError ? error.code : "";
}

/**
 * Send one request for a row; `done` is the state it ends in. A memory that
 * is gone (404) or a proposal decided elsewhere (409) ends the row too, with
 * a line saying so, rather than as an error to retry.
 */
async function act(
  row: HTMLElement,
  request: () => Promise<unknown>,
  done: Ending | ((answer: unknown) => Ending),
  already: Ending | null = null,
): Promise<boolean> {
  if (row.dataset.busy === "1") return false;
  row.dataset.busy = "1";
  busy(row, true);
  say(row, "", false);
  try {
    const answer = await request();
    settle(row, typeof done === "function" ? done(answer) : done);
    return true;
  } catch (error) {
    const why = code(error);
    if (why === "memory_not_found") {
      settle(row, { state: "gone", what: null, note: "memNote.gone" });
    } else if (already && (why === "memory_not_pending" || why === "memory_not_forgotten")) {
      settle(row, already);
    } else {
      say(row, apiErrorText(error), true);
      busy(row, false);
    }
    return false;
  } finally {
    delete row.dataset.busy;
  }
}

function button(label: string, onClick: () => void): HTMLElement {
  const b = el("button", "mem-note-btn", label) as HTMLButtonElement;
  b.type = "button";
  b.onclick = onClick;
  return b;
}

function rowShell(key: string, what: string, text: string, title?: string): HTMLElement {
  const row = el("div", ROW);
  row.dataset.key = key;
  row.appendChild(el("span", "mem-note-what", what));
  const body = el("span", "mem-note-text", publicText(text, 200));
  body.title = title ? title : text;
  row.appendChild(body);
  const status = el("span", "mem-note-status");
  status.setAttribute("role", "status");
  row.appendChild(status);
  return row;
}

function changeText(change: MemoryChange): string {
  const shown = change.action === "forget" ? change.before || change.after : change.after || change.before;
  return shown ? shown.content : "";
}

function changeRow(key: string, change: MemoryChange): HTMLElement {
  const what = memoryNoteT("memNote." + change.action);
  const text = changeText(change) + (change.project_id === "global" ? " " + memoryNoteT("memNote.everywhere") : "");
  const title =
    change.action === "update" && change.before
      ? changeText(change) + "\n" + memoryNoteT("memNote.before", change.before.content)
      : undefined;
  const row = rowShell(key, what, text, title);
  row.dataset.action = change.action;
  row.dataset.memoryId = change.memory_id;
  const prior = settled.get(key);
  if (prior) {
    settle(row, prior);
    return row;
  }
  const undo = change.undo;
  if (undo) {
    const undone: Ending = { state: "undone", what: "memNote.undone" };
    row.insertBefore(
      button(memoryNoteT("memNote.undo"), () => {
        void act(
          row,
          () =>
            api(undo.path, {
              method: undo.method,
              ...(undo.body ? { body: JSON.stringify(undo.body) } : {}),
            }),
          undone,
          // Restoring what is no longer forgotten: it is already back.
          change.action === "forget" ? undone : null,
        );
      }),
      kids(row).find((node) => has(node, "mem-note-status")) || null,
    );
  }
  return row;
}

function decide(memory: ProposedMemory, verb: "confirm" | "dismiss"): Promise<unknown> {
  const path =
    `/memory/${encodeURIComponent(memory.memory_id)}/${verb}` +
    `?project_id=${encodeURIComponent(memory.project_id)}`;
  return api(path, { method: "POST" });
}

function proposalText(memory: ProposedMemory): string {
  const shown = memory.replaces
    ? memoryNoteT("memNote.fix", memory.replaces.content, memory.content)
    : memory.content;
  return shown + (memory.project_id === "global" ? " " + memoryNoteT("memNote.everywhere") : "");
}

/** Kept: a correction's answer names the memory it took out of effect (`replaced`). */
function keptEnding(answer: unknown): Ending {
  const old = str(rec(rec(answer)?.replaced)?.content);
  return old
    ? { state: "kept", what: "memNote.kept", note: "memNote.replaced", arg: publicText(old, 120) }
    : { state: "kept", what: "memNote.kept" };
}

/**
 * A proposal already on the page takes the wording a later event brings: a
 * later turn's capture may refine a proposal nobody has decided (H-41), and
 * the row has to say what Keep would keep. A row that was decided, or whose
 * request is in flight, is left as it is.
 */
function refreshProposal(row: HTMLElement, memory: ProposedMemory): void {
  if (row.dataset.state !== "pending" || row.dataset.busy === "1") return;
  const body = kids(row).find((node) => has(node, "mem-note-text"));
  if (!body) return;
  const text = proposalText(memory);
  if (body.title === text) return;
  body.textContent = publicText(text, 200);
  body.title = text;
  const label = kids(row).find((node) => has(node, "mem-note-what"));
  if (label) label.textContent = memoryNoteT(memory.replaces ? "memNote.pendingFix" : "memNote.pending");
}

function proposedRow(key: string, memory: ProposedMemory): HTMLElement {
  const row = rowShell(key, memoryNoteT(memory.replaces ? "memNote.pendingFix" : "memNote.pending"), proposalText(memory));
  row.dataset.action = "pending";
  row.dataset.memoryId = memory.memory_id;
  row.dataset.state = "pending";
  const prior = settled.get(key);
  if (prior) {
    settle(row, prior);
    return row;
  }
  const decided: Ending = { state: "decided", what: null, note: "memNote.decided" };
  const status = kids(row).find((node) => has(node, "mem-note-status")) || null;
  row.insertBefore(
    button(memoryNoteT("memNote.keep"), () => {
      void act(row, () => decide(memory, "confirm"), keptEnding, decided);
    }),
    status,
  );
  row.insertBefore(
    button(memoryNoteT("memNote.dismiss"), () => {
      void act(
        row,
        () => decide(memory, "dismiss"),
        { state: "dismissed", what: "memNote.dismissed" },
        decided,
      );
    }),
    status,
  );
  return row;
}

/**
 * Put a live row in `wrap`'s note, or move the one already on screen there:
 * a reopened running session drew it in its stored turn, and the replay
 * takes it into the live one, as it takes the cards.
 */
function place(wrap: HTMLElement, key: string, make: () => HTMLElement): HTMLElement {
  const existing = findRow(key);
  if (existing) {
    const from = existing.parentNode as HTMLElement | null;
    const fromTurn = from ? (from.parentNode as HTMLElement | null) : null;
    if (from && fromTurn === wrap) return existing;
    ensureNote(wrap).appendChild(existing);
    if (from && !kids(from).length) {
      from.remove();
      dropTurnGroupIfEmpty(fromTurn);
    }
    return existing;
  }
  const row = make();
  ensureNote(wrap).appendChild(row);
  return row;
}

function changeKey(stepId: string, change: MemoryChange): string {
  return "step:" + (stepId || change.memory_id + ":" + change.action);
}

/**
 * A stored `memory` step under the turn a reload is assembling (`list.ts`).
 * The turn may not be in the document yet, so nothing on screen is looked
 * at. False when the step carries no change record: nothing is drawn.
 */
export function noteStoredMemoryStep(wrap: HTMLElement, step: unknown): boolean {
  const change = stepMemoryChange(step);
  if (!change) return false;
  const key = changeKey(str(rec(step)?.step_id), change);
  const note = ensureNote(wrap);
  if (!kids(note).some((row) => row.dataset && row.dataset.key === key)) note.appendChild(changeRow(key, change));
  return true;
}

/** One live agent change under `wrap`. */
export function noteMemoryChange(wrap: HTMLElement, stepId: string, change: MemoryChange): HTMLElement {
  const key = changeKey(stepId, change);
  return place(wrap, key, () => changeRow(key, change));
}

/** The capture's proposals under `wrap`. */
export function noteProposedMemories(wrap: HTMLElement, memories: ProposedMemory[]): number {
  let added = 0;
  for (const memory of memories) {
    const key = "pending:" + memory.memory_id;
    const shown = findRow(key);
    if (shown) {
      refreshProposal(shown, memory);
      continue;
    }
    place(wrap, key, () => proposedRow(key, memory));
    added += 1;
  }
  return added;
}

function assistantTurns(): HTMLElement[] {
  return kids(messagesHost()).filter((node) => has(node, "msg") && has(node, "assistant"));
}

/** The turn a live change belongs to: the one streaming, else the newest. */
function liveTurn(): HTMLElement | null {
  const st = liveStream.value as { wrap?: HTMLElement } | null;
  if (st && st.wrap && st.wrap.isConnected !== false) return st.wrap;
  const turns = assistantTurns();
  return turns[turns.length - 1] || null;
}

/**
 * A live `step_update` that carries a memory change: drawn here; true when it
 * was one (the generic step card is then not drawn).
 */
export function noteLiveMemoryStep(m: Rec): boolean {
  const change = memoryChange(rec(m.output)?.memory);
  if (!change) return false;
  const wrap = liveTurn();
  if (wrap) noteMemoryChange(wrap, str(m.step_id), change);
  return true;
}

/** The live `memory_proposed` event: the turn that just finished gets the rows. */
export function noteLiveProposedMemories(m: Rec): number {
  const wrap = liveTurn();
  return wrap ? noteProposedMemories(wrap, proposedMemories(m.memories)) : 0;
}

/**
 * On a (re)opened transcript: what this session proposed that is still
 * pending, under its newest answered turn. Proposals are kept per session,
 * not per turn, so they gather under the newest answer, where the person is.
 */
export async function loadProposedMemories(fid: string, stillCurrent: () => boolean): Promise<number> {
  const scope = project.value || "default";
  let body: Rec | null;
  try {
    body = rec(
      await api(`/memory/pending?project_id=${encodeURIComponent(scope)}&frame_id=${encodeURIComponent(fid)}`),
    );
  } catch {
    return 0;
  }
  if (!stillCurrent()) return 0;
  const memories = proposedMemories(body && body.pending);
  if (!memories.length) return 0;
  const answered = assistantTurns().filter((turn) => kids(turn).some((node) => has(node, "msg-actions")));
  const wrap = answered[answered.length - 1];
  return wrap ? noteProposedMemories(wrap, memories) : 0;
}

let unbindProposed: (() => void) | null = null;

/**
 * Read the session's open proposals after every committed read of its
 * transcript (open, recovery, a language repaint): each one paints the turns
 * afresh. Installed once by `installMessages`; returns the unbinding.
 */
export function bindProposedMemories(): () => void {
  if (unbindProposed) return unbindProposed;
  const stop = effect(() => {
    const content = historyContent.value;
    const fid = content ? content.fid : "";
    if (!fid) return;
    // Outside the effect, so the reads below do not subscribe it.
    void Promise.resolve().then(() => {
      const gen = _openGen.value;
      if (currentId.value !== fid) return;
      void loadProposedMemories(fid, () => currentId.value === fid && _openGen.value === gen);
    });
  });
  unbindProposed = () => {
    stop();
    unbindProposed = null;
  };
  return unbindProposed;
}
