/**
 * H-74: a sub-agent's frame opens its own read-only page.
 *
 * The frame id on a delegation card was a dead label, and typing a child
 * frame's address showed an empty "Start a new analysis" screen with a live
 * composer under the child's role ("SCIENTIST"). While the open frame is a
 * delegated child (`GET /frames/{id}/subagent` answers 200), the page shows
 * what that child was asked and did -- the brief its parent wrote, its result,
 * the Cells it ran, the steps relayed for it and the files it produced -- with
 * a way back to the parent session. The composer, Send and the title field
 * are read-only while it is up; any other frame keeps the ordinary view.
 */

import { effect } from "@preact/signals";

import { copyLookup } from "../../i18n/copy";
import { _titleName, currentId, project, sessions, sessionsLoading } from "../../stores/session";
import { running, stepEls } from "../../stores/stream";
import { revealInTranscript } from "../artifacts/locate";
import { applyArtifactDeepLink, dockOpen } from "../artifacts/ui";
import { buildWroteRow } from "../execution/wrote";
import type { NotebookCell } from "../notebook/types";
import { publicText } from "../scrub/scrub";
import {
  childBackgroundStopped,
  childUsagePill,
  delegationChildren,
  delegationCopy,
  roleBadge,
} from "../send/delegationCard";
import { API } from "./api";
import { binds } from "./binds";
import { $, el, enableComposer, setTitle } from "./dom";
import { isChildFrame, knownRoot } from "./frameKind";
import { iconEl } from "./icon";
import "./subagent.css";

export const subagentT = copyLookup({
  en: {
    "subagentPage.banner": "Sub-agent of {0}",
    "subagentPage.parentFallback": "its parent session",
    "subagentPage.body":
      "A read-only page: what this sub-agent was asked and what it did. To continue the work, go back to the parent session.",
    "subagentPage.back": "Back to parent session",
    "subagentPage.brief": "Brief",
    "subagentPage.briefFrom": "Written by the parent for this sub-agent",
    "subagentPage.noBrief": "No brief was recorded for this sub-agent.",
    "subagentPage.result": "Result",
    "subagentPage.noResult": "No result yet.",
    "subagentPage.limitations": "Limitations",
    "subagentPage.steps": "Steps",
    "subagentPage.noSteps": "No steps were recorded.",
    "subagentPage.cell": "Cell {0}",
    "subagentPage.output": "Output",
    "subagentPage.files": "Files",
    "subagentPage.noFiles": "No files are attributed to this sub-agent.",
    "subagentPage.placeholder": "Read-only sub-agent page — go back to the parent session to continue",
  },
  zh: {
    "subagentPage.banner": "{0} 的子智能体",
    "subagentPage.parentFallback": "父会话",
    "subagentPage.body": "只读页面：这个子智能体收到的任务和它做了什么。要继续工作，请回到父会话。",
    "subagentPage.back": "返回父会话",
    "subagentPage.brief": "任务书",
    "subagentPage.briefFrom": "由父代理为这个子智能体写的",
    "subagentPage.noBrief": "没有记录这个子智能体的任务书。",
    "subagentPage.result": "结果",
    "subagentPage.noResult": "还没有结果。",
    "subagentPage.limitations": "限制",
    "subagentPage.steps": "步骤",
    "subagentPage.noSteps": "没有记录到步骤。",
    "subagentPage.cell": "单元 {0}",
    "subagentPage.output": "输出",
    "subagentPage.files": "文件",
    "subagentPage.noFiles": "没有归属于这个子智能体的文件。",
    "subagentPage.placeholder": "只读的子智能体页面——回到父会话才能继续",
  },
});

type Rec = Record<string, unknown>;

/** What `GET /frames/{id}/subagent` answers (openai4s/server/subagent_view.py). */
export type SubagentPage = {
  frame_id: string;
  project_id?: string | null;
  title?: string;
  role?: string | null;
  status?: string | null;
  task_status?: string | null;
  parent?: { frame_id?: string; title?: string; is_session?: boolean };
  brief?: string;
  result?: Rec | null;
  usage?: { input_tokens?: number; output_tokens?: number };
  duration_s?: number | null;
  cells?: Rec[];
  steps?: Rec[];
  artifacts?: Rec[];
};

function rec(value: unknown): Rec {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : {};
}

function list(value: unknown): Rec[] {
  return Array.isArray(value) ? value.map(rec) : [];
}

type Outcome = "completed" | "partial" | "blocked" | "failed" | "stopped" | "running";
const OUTCOMES = new Set<string>(["completed", "partial", "blocked", "failed", "stopped", "running"]);

function outcome(page: SubagentPage): Outcome | "" {
  const status = String(page.task_status || page.status || "");
  if (status === "done") return "completed";
  if (status === "pending") return "running";
  return OUTCOMES.has(status) ? (status as Outcome) : "";
}

let shownFor: string | null = null;
let shownTitle = "";
let reads = 0;

function section(title: string): HTMLElement {
  const sec = el("section", "subagent-sec");
  sec.appendChild(el("h3", "subagent-sec-title", title));
  return sec;
}

function pre(text: unknown, cls: string): HTMLElement {
  return el("pre", cls, publicText(text, 6000));
}

/**
 * R1-UIC-8: the parent's delegation card that started `childFid`, among the
 * step cards on screen: the delegation step whose children name that frame.
 */
export function delegationCardFor(childFid: string): HTMLElement | null {
  const registry = stepEls.peek() as Record<string, { card?: HTMLElement; step?: Rec } | undefined> | null;
  const messages = $("#messages");
  for (const handle of Object.values(registry || {})) {
    const step = handle?.step;
    const card = handle?.card;
    if (!step || !card || step.kind !== "delegate" || !messages || !messages.contains(card)) continue;
    if (delegationChildren(step).some((child) => child.frame_id === childFid)) return card;
  }
  return null;
}

/** How many frames the parent's transcript is given to paint its cards. */
const PAINT_FRAMES = 60;

function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 16);
  });
}

/**
 * R1-UIC-8: "Back to parent session" landed wherever the parent's open left
 * the transcript (its end), with the delegation card folded in the finished
 * turn's process. Once the parent is open, its card for this child is opened,
 * scrolled to the middle and flashed, as "Show in conversation" does.
 */
export async function backToParent(page: SubagentPage): Promise<boolean> {
  const parent = page.parent?.frame_id;
  if (!parent) return false;
  await binds.openConversation(parent, page.project_id || project.value);
  for (let i = 0; i <= PAINT_FRAMES; i += 1) {
    if (currentId.peek() !== parent) return false;
    const card = delegationCardFor(page.frame_id);
    if (card) {
      // The open's own scroll to its newest message is a frame away; it
      // lands first, then this one.
      await nextFrame();
      if (currentId.peek() !== parent || delegationCardFor(page.frame_id) !== card) return false;
      revealInTranscript(card);
      return true;
    }
    await nextFrame();
  }
  return false;
}

function backButton(page: SubagentPage): HTMLElement {
  const back = el("button", "cl-dismiss subagent-back", subagentT("subagentPage.back"));
  back.setAttribute("type", "button");
  back.onclick = () => {
    void backToParent(page);
  };
  return back;
}

/**
 * R1-UIC-17: the child's execution log entries by `cell_index`, the one key
 * the page's cells share with the log (its entries are keyed by
 * `producing_cell_id`, which the page's cells do not carry).
 */
function logByIndex(log: Rec[]): Map<string, Rec> {
  const out = new Map<string, Rec>();
  for (const entry of log) {
    if (entry.cell_index != null) out.set(String(entry.cell_index), entry);
  }
  return out;
}

/**
 * The page body; pure DOM from the payload, so tests can read it. `log` is
 * the child's `GET /frames/{id}/execution-log` entries (empty when unread).
 */
export function buildSubagentPage(page: SubagentPage, log: Rec[] = []): HTMLElement {
  const view = el("div", "subagent-view");
  view.id = "subagent-view";
  const banner = el("div", "compute-lost subagent-banner");
  banner.setAttribute("role", "status");
  banner.appendChild(iconEl("lock", 15));
  const text = el("div", "cl-text");
  const parentName = publicText(page.parent?.title || "", 120) || subagentT("subagentPage.parentFallback");
  text.appendChild(el("strong", null, subagentT("subagentPage.banner", parentName)));
  text.appendChild(el("div", "cl-body", subagentT("subagentPage.body")));
  banner.appendChild(text);
  banner.appendChild(backButton(page));
  view.appendChild(banner);

  const head = el("div", "subagent-head");
  const state = outcome(page);
  if (state) {
    const tone = state === "completed" || state === "failed" ? state : state === "running" ? "neutral" : "warning";
    head.appendChild(el("span", "dlg-chip " + tone, delegationCopy(state)));
  }
  head.appendChild(el("span", "subagent-name", publicText(page.title || page.frame_id, 200)));
  if (page.role) head.appendChild(roleBadge(String(page.role)));
  const usage = childUsagePill({ duration_s: page.duration_s, usage: page.usage });
  if (usage) head.appendChild(usage);
  view.appendChild(head);

  const brief = section(subagentT("subagentPage.brief"));
  if (page.brief) {
    brief.appendChild(el("div", "subagent-meta", subagentT("subagentPage.briefFrom")));
    brief.appendChild(el("div", "subagent-brief", publicText(page.brief, 8000)));
  } else brief.appendChild(el("div", "subagent-empty", subagentT("subagentPage.noBrief")));
  view.appendChild(brief);

  const result = rec(page.result);
  const outcomeSec = section(subagentT("subagentPage.result"));
  const summary = typeof result.summary === "string" ? result.summary.trim() : "";
  if (summary) outcomeSec.appendChild(el("div", "subagent-summary", publicText(summary, 600)));
  if (result.error) outcomeSec.appendChild(el("div", "dlg-error", publicText(result.error, 400)));
  const limits = Array.isArray(result.limitations) ? result.limitations : [];
  if (limits.length) {
    outcomeSec.appendChild(el("div", "subagent-meta", subagentT("subagentPage.limitations")));
    limits.slice(0, 8).forEach((item) => outcomeSec.appendChild(el("div", "dlg-limit", "· " + publicText(item, 300))));
  }
  // R1-UIC-14: the background cells stopped when this sub-agent ended.
  const stopped = childBackgroundStopped(result);
  if (stopped) outcomeSec.appendChild(el("div", "subagent-meta subagent-bg-stopped", stopped));
  if (!summary && !result.error && !limits.length && !stopped) {
    outcomeSec.appendChild(el("div", "subagent-empty", subagentT("subagentPage.noResult")));
  }
  view.appendChild(outcomeSec);

  const steps = section(subagentT("subagentPage.steps"));
  const cells = list(page.cells);
  const relayed = list(page.steps);
  const entries = logByIndex(log);
  cells.forEach((cell, index) => {
    const box = el("details", "subagent-cell" + (cell.error ? " failed" : ""));
    const label = subagentT("subagentPage.cell", cell.cell_index ?? index + 1);
    box.appendChild(el("summary", "subagent-cell-head", label + (cell.status ? " · " + publicText(cell.status, 24) : "")));
    box.appendChild(pre(cell.code, "subagent-code"));
    if (cell.stdout) {
      box.appendChild(el("div", "subagent-meta", subagentT("subagentPage.output")));
      box.appendChild(pre(cell.stdout, "subagent-out"));
    }
    if (cell.error) box.appendChild(pre(cell.error, "subagent-err"));
    steps.appendChild(box);
    // R1-UIC-17: under the cell (outside its fold), the files it wrote, as
    // the execution log says them: a saved file opens its exact version.
    const entry = cell.cell_index != null ? entries.get(String(cell.cell_index)) : undefined;
    const wrote = entry ? buildWroteRow(entry as unknown as NotebookCell) : null;
    if (wrote) steps.appendChild(wrote);
  });
  relayed.forEach((step) => {
    const row = el("div", "subagent-step");
    row.appendChild(el("span", "subagent-step-title", publicText(step.title || step.kind || "", 200)));
    if (step.summary) row.appendChild(el("span", "subagent-meta", " · " + publicText(step.summary, 300)));
    steps.appendChild(row);
  });
  if (!cells.length && !relayed.length) steps.appendChild(el("div", "subagent-empty", subagentT("subagentPage.noSteps")));
  view.appendChild(steps);

  const files = section(subagentT("subagentPage.files"));
  const artifacts = list(page.artifacts);
  artifacts.forEach((item) => {
    const button = el("button", "subagent-file", publicText(item.filename, 200));
    button.setAttribute("type", "button");
    button.onclick = () => {
      if (!item.artifact_id) return;
      dockOpen();
      void Promise.resolve(
        applyArtifactDeepLink({ artifactId: String(item.artifact_id), versionId: item.version_id ? String(item.version_id) : null }),
      ).catch(() => {});
    };
    files.appendChild(button);
  });
  if (!artifacts.length) files.appendChild(el("div", "subagent-empty", subagentT("subagentPage.noFiles")));
  view.appendChild(files);
  return view;
}

let composerGuard: MutationObserver | null = null;

/**
 * R1-UIC-1: the composer row's other controls act on the open frame too --
 * attach (uploads into it), session options (PATCHes its settings), voice
 * input, the send menu and the model picker (re-pins its model). None of
 * them is used on a child's page; nothing else disables them.
 */
const FRAME_CONTROLS = ["#attach-btn", "#session-options-btn", "#mic-btn", "#send-menu-btn", "#model-select"];

/** True while `fid`'s read-only sub-agent page is the one shown. */
export function subagentPageShown(fid: string | null | undefined): boolean {
  return !!fid && fid === shownFor && fid === currentId.peek();
}

let dropGuard = false;

/** A file dropped on the composer uploads into the open frame at once: not into a child. */
function guardDrops(): void {
  if (dropGuard || typeof document === "undefined" || typeof document.addEventListener !== "function") return;
  dropGuard = true;
  const block = (event: Event): void => {
    if (!subagentPageShown(shownFor)) return;
    const target = event.target as Element | null;
    if (!target || typeof target.closest !== "function" || !target.closest(".composer-wrap")) return;
    event.preventDefault();
    event.stopPropagation();
  };
  document.addEventListener("dragover", block, true);
  document.addEventListener("drop", block, true);
}

function lockComposer(on: boolean): void {
  composerGuard?.disconnect();
  composerGuard = null;
  const composer = $("#composer") as HTMLTextAreaElement | null;
  if (composer) {
    composer.disabled = on;
    if (on) composer.placeholder = subagentT("subagentPage.placeholder");
  }
  const send = $("#send-btn") as HTMLButtonElement | null;
  if (send) send.disabled = on;
  const title = $("#conv-title") as HTMLInputElement | null;
  if (title) title.readOnly = on;
  const controls = FRAME_CONTROLS.map((selector) => $(selector) as HTMLButtonElement | null).filter(
    (node): node is HTMLButtonElement => !!node,
  );
  for (const control of controls) control.disabled = on;
  if (on) guardDrops();
  // The session open usually finishes after this page is up, and it
  // re-enables the composer (messages/open.ts) without changing `running`.
  // While the page is shown, put the lock back whenever that happens.
  if (!on || typeof MutationObserver === "undefined") return;
  const targets = [composer, send, ...controls].filter(
    (node): node is HTMLTextAreaElement | HTMLButtonElement => !!node,
  );
  if (!targets.length) return;
  composerGuard = new MutationObserver(() => {
    if (!shownFor || shownFor !== currentId.peek()) return;
    const placeholder = subagentT("subagentPage.placeholder");
    if (composer && !composer.disabled) composer.disabled = true;
    if (composer && composer.placeholder !== placeholder) composer.placeholder = placeholder;
    if (send && !send.disabled) send.disabled = true;
    for (const control of controls) if (!control.disabled) control.disabled = true;
  });
  for (const node of targets) composerGuard.observe(node, { attributes: true, attributeFilter: ["disabled", "placeholder"] });
}

/** Show the page for `fid`, or take it down (`page` null) and restore the session view. */
export function renderSubagentPage(fid: string, page: SubagentPage | null, log: Rec[] = []): void {
  // Called from effects: read signals untracked.
  $("#subagent-view")?.remove();
  const messages = $("#messages");
  if (!page || !fid || fid !== currentId.peek()) {
    if (shownFor !== null) {
      shownFor = null;
      shownTitle = "";
      messages?.classList.remove("subagent-hidden");
      lockComposer(false);
      enableComposer(!running.peek());
    }
    return;
  }
  if (!messages || !messages.parentNode) return;
  messages.parentNode.insertBefore(buildSubagentPage(page, log), messages);
  // The ordinary empty-session view ("Start a new analysis") stays hidden.
  messages.classList.add("subagent-hidden");
  shownFor = fid;
  shownTitle = publicText(page.title || "", 200);
  if (shownTitle) {
    _titleName.value = shownTitle;
    setTitle(shownTitle);
  }
  lockComposer(true);
}

async function readPage(fid: string): Promise<SubagentPage | null> {
  try {
    const response = await fetch(`${API}/frames/${encodeURIComponent(fid)}/subagent`);
    return response.ok ? ((await response.json()) as SubagentPage) : null;
  } catch {
    return null;
  }
}

/** R1-UIC-17: the child's execution log entries; none when it cannot be read. */
async function readExecutionLog(fid: string): Promise<Rec[]> {
  try {
    const response = await fetch(`${API}/frames/${encodeURIComponent(fid)}/execution-log`);
    return response.ok ? list(rec(await response.json()).entries) : [];
  } catch {
    return [];
  }
}

/** One read of the open frame's sub-agent page, and of its execution log beside it. */
export async function checkSubagentPage(fid: string): Promise<void> {
  const mine = ++reads;
  const [page, log] = await Promise.all([readPage(fid), readExecutionLog(fid)]);
  if (mine !== reads || fid !== currentId.value) return;
  renderSubagentPage(fid, page, log);
}

export { knownRoot };

/** Follow the open frame; keep the child page's title and read-only composer. */
export function watchSubagentPage(): () => void {
  // R1-UIC-6: every opened session was asked `GET /frames/{id}/subagent`,
  // and a root answers 404, logged as a console error on each open. A frame
  // the session list shows as a root is not asked; while the list is being
  // read the question waits for it (a deep link); any other frame is read
  // (`GET /frames/{id}`) and asked only when it has a parent, once per open.
  // The question is put a microtask later, so a list read started right
  // after the open is seen first.
  let watched: string | null = null;
  let asked = false;
  const ask = (fid: string): void => {
    if (fid !== watched || asked || fid === shownFor) return;
    if (knownRoot(fid, sessions.peek()) || sessionsLoading.peek()) return;
    asked = true;
    // A frame the list does not show (a child, a session too new or too old
    // for the list) is read first: only one with a parent has a page.
    void (async () => {
      // R1-UIC-13: the same read the workbench waits on (frameKind.ts).
      if (await isChildFrame(fid)) await checkSubagentPage(fid);
    })();
  };
  const stopOpen = effect(() => {
    const fid = currentId.value;
    void sessions.value;
    void sessionsLoading.value;
    if (fid !== watched) {
      watched = fid;
      asked = false;
    }
    if (fid && fid === shownFor) return;
    // Another frame: the child page comes down at once, then the new frame is read.
    if (shownFor !== null) renderSubagentPage("", null);
    if (fid) queueMicrotask(() => ask(fid));
  });
  // The session open names the frame after its row ("SCIENTIST"); and a turn
  // ending re-enables the composer. Neither applies to a child's page.
  const stopTitle = effect(() => {
    const name = _titleName.value;
    if (shownFor && shownFor === currentId.value && shownTitle && name !== shownTitle) {
      _titleName.value = shownTitle;
      setTitle(shownTitle);
    }
  });
  const stopRunning = effect(() => {
    void running.value;
    if (shownFor && shownFor === currentId.value) lockComposer(true);
  });
  return () => {
    stopOpen();
    stopTitle();
    stopRunning();
  };
}
