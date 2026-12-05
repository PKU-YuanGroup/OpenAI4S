/**
 * G-67/G-68: a delegation card named by its children, one sub-card per child.
 *
 * A fan-out of three was titled by the raw head of its spec ("Sub-agent ·
 * [{"name": "GENERAL", "request": …"), every child read "GENERAL", and the
 * three children's steps were interleaved in one list. The card is now titled
 * by the children's names and how each ended; each child has its own
 * collapsible sub-card holding only that child's steps, with its role
 * (GENERAL, SCOUT, …) as a secondary badge. The raw spec is one click away,
 * pretty-printed.
 *
 * Names come from the server (`host/delegation_view.py`): the begin input's
 * `children`, the end output's per-child views, and each relayed step's
 * `input.delegation.child_title`.
 */

import "./delegation.css";
import { withBase } from "../../base-path";
import { LANG } from "../../i18n/runtime";
import { project } from "../../stores/session";
import { copyFailedText, copyText } from "../chrome/clipboard";
import { el } from "../messages/dom";
import { publicText } from "../scrub/scrub";
import { binds } from "../sessions/binds";
import { framePath } from "../sessions/dom";
import { formatElapsedLong, formatTokens } from "./progress";

type Rec = Record<string, unknown>;

type DelegationStep = { kind?: string; status?: string; input?: Rec; output?: Rec };

const COPY = {
  en: {
    one: "Sub-agent · {0}",
    many: "Sub-agents · {0}",
    unnamed: "Sub-agent {0}",
    running: "running",
    completed: "completed",
    partial: "partial",
    blocked: "blocked",
    failed: "failed",
    stopped: "stopped",
    steps: "{0} steps",
    step: "1 step",
    spec: "Delegation spec",
    hideSpec: "Hide delegation spec",
    role: "Role: {0}",
    showDetails: "Show details",
    hideDetails: "Hide details",
    copyRaw: "Copy raw data",
    copied: "Copied",
    kvStatus: "Status",
    kvConclusion: "Conclusion",
    kvError: "Error",
    kvLimitations: "Limitations",
    kvFiles: "Files",
    kvDuration: "Duration",
    kvTokens: "Tokens",
    kvBackground: "Background cells",
    backgroundStopped: "Ended, and stopped {0} background cell(s) it started",
    tokens: "{0} in · {1} out",
    none: "—",
    usagePill: "{0} tokens",
    usageTitle: "This sub-agent ran for {0} and used {1} tokens ({2} in · {3} out)",
    kvInputs: "Inputs",
    kvDeviations: "Deviations",
    inputUnchanged: "{0} · sha256 {1} · unchanged",
    inputChanged: "{0} · sha256 {1} · changed during the run",
    inputMissing: "{0} · sha256 {1} · missing after the run",
    deviationsNone: "none declared",
    deviationsSilent: "not reported",
    inputsSame: "Inputs: {0} — the same bytes, unchanged, in {1}",
    inputsSameOne: "this sub-agent",
    inputsSameMany: "all {0} sub-agents",
    inputsDiffer: "Inputs: {0} changed or differed in {1} of {2}",
    inputsDeviated: "{0} declared a deviation",
    inputsSilent: "{0} did not say whether it deviated",
    inputsClean: "no deviations declared",
    openChild: "Open this sub-agent's page: its brief, steps and files ({0})",
  },
  zh: {
    one: "子智能体 · {0}",
    many: "子智能体 · {0}",
    unnamed: "子智能体 {0}",
    running: "运行中",
    completed: "已完成",
    partial: "部分完成",
    blocked: "受阻",
    failed: "失败",
    stopped: "已停止",
    steps: "{0} 个步骤",
    step: "1 个步骤",
    spec: "委派规格",
    hideSpec: "收起委派规格",
    role: "角色：{0}",
    showDetails: "显示详情",
    hideDetails: "收起详情",
    copyRaw: "复制原始数据",
    copied: "已复制",
    kvStatus: "状态",
    kvConclusion: "结论",
    kvError: "错误",
    kvLimitations: "限制",
    kvFiles: "文件",
    kvDuration: "用时",
    kvTokens: "Token",
    kvBackground: "后台任务",
    backgroundStopped: "已结束，并停止了它启动的 {0} 个后台任务",
    tokens: "输入 {0} · 输出 {1}",
    none: "—",
    usagePill: "{0} token",
    usageTitle: "这个子智能体运行了 {0}，用了 {1} token（输入 {2} · 输出 {3}）",
    kvInputs: "输入文件",
    kvDeviations: "偏离",
    inputUnchanged: "{0} · sha256 {1} · 未改动",
    inputChanged: "{0} · sha256 {1} · 运行中被改动",
    inputMissing: "{0} · sha256 {1} · 运行后不见了",
    deviationsNone: "申报无偏离",
    deviationsSilent: "未申报",
    inputsSame: "输入文件：{0}——{1}用的是同一份字节，且未改动",
    inputsSameOne: "这个子智能体",
    inputsSameMany: "全部 {0} 个子智能体",
    inputsDiffer: "输入文件：{0} 在 {2} 个中有 {1} 个被改动或不一致",
    inputsDeviated: "{0} 个申报了偏离",
    inputsSilent: "{0} 个没有说明是否偏离",
    inputsClean: "均申报无偏离",
    openChild: "打开这个子智能体的页面：任务书、步骤和文件（{0}）",
  },
} as const;

type CopyKey = keyof (typeof COPY)["en"];

export function delegationCopy(key: CopyKey, ...args: string[]): string {
  let text: string = COPY[LANG === "en" ? "en" : "zh"][key];
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(value);
  });
  return text;
}

function rec(value: unknown): Rec {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : {};
}

/**
 * H-74: the frame id on a child's card is a link to that child's own page
 * (read-only: its brief, steps and files; `sessions/subagent.ts`). A plain
 * click opens it in place; a modified click keeps the browser's own handling.
 */
export function frameRefLink(frameId: string, label: string): HTMLElement {
  const link = el("a", "dlg-pill dlg-frame-ref", label) as HTMLAnchorElement;
  const href = withBase(framePath(frameId, project.value));
  link.href = href;
  link.title = delegationCopy("openChild", publicText(frameId, 96));
  link.onclick = (event?: MouseEvent) => {
    if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button === 1)) return;
    event?.preventDefault?.();
    event?.stopPropagation?.();
    void binds.openConversation(frameId, project.value);
  };
  return link;
}

/** The children a delegation step names, outcome first, then the begin input. */
export function delegationChildren(step: DelegationStep): Rec[] {
  const input = rec(step.input);
  const output = rec(step.output);
  const named = Array.isArray(input.children) ? input.children.map(rec) : [];
  let ended: Rec[] = [];
  if (Array.isArray(output.children)) ended = output.children.map(rec);
  else if ("task_status" in output || typeof output.child_id === "string") ended = [output];
  if (!ended.length) return named;
  // An older end view carries no title: the begin input named the child.
  return ended.map((child, index) => ({ ...(named[index] || {}), ...child, title: child.title || named[index]?.title }));
}

/** One child's name: its title, never only its role. */
export function childLabel(child: Rec, index: number): string {
  const title = typeof child.title === "string" ? child.title.trim() : "";
  if (title) return publicText(title, 60);
  const name = typeof child.name === "string" ? child.name.trim() : "";
  if (name && name !== child.role) return publicText(name, 60);
  return delegationCopy("unnamed", String(index + 1));
}

/** completed / partial / blocked / failed / stopped / running for one child. */
export function childOutcome(child: Rec): CopyKey {
  const ts = child.task_status;
  if (ts === "completed" || ts === "partial" || ts === "blocked" || ts === "failed") return ts;
  if (["stopped", "cancelled"].includes(String(child.stop_reason || ""))) return "stopped";
  if (child.status === "failed" || child.error) return "failed";
  return "running";
}

const GLYPH: Record<string, string> = {
  completed: "✓",
  partial: "!",
  blocked: "!",
  stopped: "■",
  failed: "✗",
  running: "…",
};

/**
 * The card's label: "Sub-agent · <name>" for one child, and for a fan-out
 * every child's name with how it ended ("Sub-agents · Independent ✓ ·
 * Positive corr ✓ · Negative corr ✗"). "" when the step names no children
 * (a row stored before G-67): the caller falls back to its request.
 */
export function delegationTitle(step: DelegationStep): string {
  if (step.kind !== "delegate") return "";
  const children = delegationChildren(step);
  if (!children.length) return "";
  if (children.length === 1) return delegationCopy("one", childLabel(children[0]!, 0));
  const parts = children.map((child, index) => {
    const outcome = childOutcome(child);
    const glyph = step.status === "running" && outcome === "running" ? "" : GLYPH[outcome] || "";
    return childLabel(child, index) + (glyph ? " " + glyph : "");
  });
  return delegationCopy("many", parts.join(" · "));
}

function chip(outcome: CopyKey): HTMLElement {
  const cls =
    outcome === "completed"
      ? "completed"
      : outcome === "failed"
        ? "failed"
        : outcome === "running"
          ? "neutral"
          : "warning";
  return el("span", "dlg-chip " + cls, delegationCopy(outcome));
}

/** The raw spec, pretty-printed, behind a toggle (hidden by default). */
export function delegationSpecDetails(input: Rec): HTMLElement | null {
  const raw =
    typeof input.spec === "string" && input.spec
      ? input.spec
      : typeof input.request === "string" && input.request
        ? input.request
        : "";
  if (!raw) return null;
  const wrap = el("div", "s-out dlg-spec");
  const toggle = el("button", "s-out-tgl", delegationCopy("spec"));
  toggle.setAttribute("type", "button");
  toggle.setAttribute("aria-expanded", "false");
  const body = el("div", "s-json");
  body.textContent = raw;
  body.style.display = "none";
  toggle.onclick = (event?: Event) => {
    event?.stopPropagation?.();
    const show = body.style.display === "none";
    body.style.display = show ? "block" : "none";
    toggle.textContent = delegationCopy(show ? "hideSpec" : "spec");
    toggle.setAttribute("aria-expanded", show ? "true" : "false");
  };
  wrap.appendChild(toggle);
  wrap.appendChild(body);
  return wrap;
}

function strings(value: unknown, limit: number, chars: number): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => (typeof item === "string" ? item : item && typeof item === "object" ? String((item as Rec).filename || (item as Rec).path || "") : ""))
    .map((item) => publicText(item, chars))
    .filter(Boolean)
    .slice(0, limit);
}

/**
 * The files one child's card lists, each once. H-76: what its own kernel
 * wrote (`files_written`) counts too; those become its Artifacts only at the
 * parent Cell's capture, after the child's envelope was built.
 */
export function childFiles(child: Rec): string[] {
  return Array.from(
    new Set([...strings(child.artifacts, 50, 160), ...strings(child.files_written, 50, 160)]),
  ).slice(0, 50);
}

/**
 * R1-UIC-14: when a sub-agent ends, the background cells it left running are
 * stopped and its result lists them (`background_stopped`, job ids). Worded
 * as a turn's Stop words its own ("…stopped N background cell(s)…started").
 */
export function childBackgroundStopped(child: Rec): string {
  const stopped = Array.isArray(child.background_stopped) ? child.background_stopped : [];
  return stopped.length ? delegationCopy("backgroundStopped", String(stopped.length)) : "";
}

/**
 * H-75: one child's details as label/value rows, in reading order. A row is
 * left out when the child carries nothing for it; the internal counters
 * (turn budget, frame id, request ids) are never a row.
 */
export function childDetailRows(child: Rec): Array<[CopyKey, string]> {
  const rows: Array<[CopyKey, string]> = [["kvStatus", delegationCopy(childOutcome(child))]];
  const summary = typeof child.summary === "string" ? child.summary.trim() : "";
  rows.push(["kvConclusion", summary ? publicText(summary, 600) : delegationCopy("none")]);
  if (child.error) rows.push(["kvError", publicText(child.error, 400)]);
  const limits = strings(child.limitations, 8, 300);
  if (limits.length) rows.push(["kvLimitations", limits.join("\n")]);
  const files = childFiles(child);
  if (files.length) rows.push(["kvFiles", files.join(", ")]);
  const stopped = childBackgroundStopped(child);
  if (stopped) rows.push(["kvBackground", stopped]);
  const seconds = Number(child.duration_s);
  if (child.duration_s != null && Number.isFinite(seconds) && seconds >= 0) {
    rows.push(["kvDuration", formatElapsedLong(seconds * 1000)]);
  }
  const usage = rec(child.usage);
  if (usage.input_tokens != null || usage.output_tokens != null) {
    rows.push([
      "kvTokens",
      delegationCopy("tokens", formatTokens(Number(usage.input_tokens) || 0), formatTokens(Number(usage.output_tokens) || 0)),
    ]);
  }
  const inputs = Array.isArray(child.inputs) ? child.inputs.map(rec) : [];
  if (inputs.length) {
    rows.push(["kvInputs", inputs.slice(0, 20).map(inputLine).join("\n")]);
    const declared = child.deviations;
    rows.push([
      "kvDeviations",
      Array.isArray(declared)
        ? declared.length
          ? strings(declared, 20, 300).join("\n")
          : delegationCopy("deviationsNone")
        : delegationCopy("deviationsSilent"),
    ]);
  }
  return rows;
}

function shortHash(value: unknown): string {
  return typeof value === "string" ? value.slice(0, 12) : "?";
}

/** H-77: one attached file, its recorded hash, and what the run did to it. */
function inputLine(item: Rec): string {
  const name = publicText(item.path, 120);
  const hash = shortHash(item.sha256);
  if (item.unchanged === true) return delegationCopy("inputUnchanged", name, hash);
  if (item.sha256_after == null) return delegationCopy("inputMissing", name, hash);
  return delegationCopy("inputChanged", name, hash);
}

/**
 * H-77: the call's verdict on its attached inputs, from the comparison the
 * runner stamped on each child ("Inputs: sim.py — the same bytes, unchanged,
 * in all 3 sub-agents · no deviations declared"). Null without inputs.
 */
export function inputsVerdict(out: Rec): HTMLElement | null {
  const children = Array.isArray(out.children) ? out.children.map(rec) : [out];
  const check = children.map((child) => rec(child.inputs_check)).find((item) => Array.isArray(item.files));
  if (!check) return null;
  const files = (check.files as unknown[]).map(rec);
  const names = files.map((file) => publicText(file.path, 80) + (file.sha256 ? ` (sha256 ${shortHash(file.sha256)})` : ""));
  const total = Number(check.children) || children.length;
  const same = check.same_bytes === true;
  const parts: string[] = [];
  if (same) {
    const who = total === 1 ? delegationCopy("inputsSameOne") : delegationCopy("inputsSameMany", String(total));
    parts.push(delegationCopy("inputsSame", names.join(", "), who));
  } else {
    const bad = files.filter((file) => file.same !== true).map((file) => publicText(file.path, 80));
    const worst = Math.max(...files.map((file) => (Number(file.children) || 0) - (Number(file.unchanged) || 0)), 0);
    parts.push(delegationCopy("inputsDiffer", bad.join(", "), String(worst || 1), String(total)));
  }
  const deviated = Number(check.deviations) || 0;
  const silent = Number(check.silent) || 0;
  if (deviated) parts.push(delegationCopy("inputsDeviated", String(deviated)));
  if (silent) parts.push(delegationCopy("inputsSilent", String(silent)));
  if (!deviated && !silent) parts.push(delegationCopy("inputsClean"));
  return el("div", "dlg-inputs " + (same && !deviated ? "same" : "differ"), parts.join(" · "));
}

/**
 * H-78: the child's time and tokens on its row ("1 min 12 s · 43k tokens"),
 * from the envelope's `duration_s` and its frame's token row. Null when the
 * envelope carries neither (a row stored before H-78).
 */
export function childUsagePill(child: Rec): HTMLElement | null {
  const parts: string[] = [];
  const seconds = Number(child.duration_s);
  const timed = child.duration_s != null && Number.isFinite(seconds) && seconds >= 0;
  if (timed) parts.push(formatElapsedLong(seconds * 1000));
  const usage = rec(child.usage);
  const input = Number(usage.input_tokens) || 0;
  const output = Number(usage.output_tokens) || 0;
  const metered = usage.input_tokens != null || usage.output_tokens != null;
  if (metered) parts.push(delegationCopy("usagePill", formatTokens(input + output)));
  if (!parts.length) return null;
  const pill = el("span", "dlg-pill dlg-usage", parts.join(" · "));
  if (timed && metered) {
    pill.title = delegationCopy(
      "usageTitle",
      formatElapsedLong(seconds * 1000),
      formatTokens(input + output),
      formatTokens(input),
      formatTokens(output),
    );
  }
  return pill;
}

function detailTable(child: Rec, index: number, many: boolean): HTMLElement {
  const block = el("div", "dlg-kv");
  if (many) block.appendChild(el("div", "dlg-kv-head", childLabel(child, index)));
  const list = el("dl", "dlg-kv-list");
  for (const [key, value] of childDetailRows(child)) {
    list.appendChild(el("dt", "dlg-kv-k", delegationCopy(key)));
    list.appendChild(el("dd", "dlg-kv-v", value));
  }
  block.appendChild(list);
  return block;
}

/**
 * H-75: "Show details" opens a label/value table per child (conclusion,
 * limitations, files, duration, tokens). The bounded raw envelope is no
 * longer printed: "Copy raw data" puts it on the clipboard.
 */
export function delegationDetails(out: Rec): HTMLElement {
  const children = Array.isArray(out.children) ? out.children.map(rec) : [out];
  const wrap = el("div", "s-out dlg-details");
  const toggle = el("button", "s-out-tgl", delegationCopy("showDetails"));
  toggle.setAttribute("type", "button");
  toggle.setAttribute("aria-expanded", "false");
  const body = el("div", "dlg-details-body");
  body.style.display = "none";
  children.forEach((child, index) => body.appendChild(detailTable(child, index, children.length > 1)));
  const raw = typeof out.raw === "string" && out.raw ? out.raw : JSON.stringify(out, null, 2);
  const copy = el("button", "dlg-copy-raw", delegationCopy("copyRaw"));
  copy.setAttribute("type", "button");
  copy.onclick = (event?: Event) => {
    event?.stopPropagation?.();
    void copyText(raw).then((ok) => {
      copy.textContent = ok ? delegationCopy("copied") : copyFailedText();
      setTimeout(() => (copy.textContent = delegationCopy("copyRaw")), 1600);
    });
  };
  body.appendChild(copy);
  toggle.onclick = (event?: Event) => {
    event?.stopPropagation?.();
    const show = body.style.display === "none";
    body.style.display = show ? "block" : "none";
    toggle.textContent = delegationCopy(show ? "hideDetails" : "showDetails");
    toggle.setAttribute("aria-expanded", show ? "true" : "false");
  };
  wrap.appendChild(toggle);
  wrap.appendChild(body);
  return wrap;
}

/** While the delegation runs: who was started, each with its role badge. */
export function delegationRoster(step: DelegationStep): HTMLElement | null {
  const children = delegationChildren(step);
  if (!children.length) return null;
  const list = el("div", "dlg-roster");
  children.forEach((child, index) => {
    const row = el("div", "dlg-roster-row");
    row.appendChild(chip(childOutcome(child)));
    row.appendChild(el("span", "dlg-name", childLabel(child, index)));
    if (typeof child.role === "string" && child.role) row.appendChild(roleBadge(child.role));
    list.appendChild(row);
  });
  return list;
}

export function roleBadge(role: string): HTMLElement {
  const badge = el("span", "dlg-pill dlg-role", publicText(role, 40));
  badge.title = delegationCopy("role", publicText(role, 40));
  return badge;
}

function ownChild(node: HTMLElement, cls: string): HTMLElement | undefined {
  return (Array.from(node.children) as HTMLElement[]).find((kid) => kid.classList.contains(cls));
}

function countSteps(node: HTMLElement): number {
  let n = 0;
  for (const kid of Array.from(node.children) as HTMLElement[]) {
    if (kid.classList.contains("step")) n += 1;
  }
  return n;
}

/** The child of the delegation that a relayed step belongs to, by id. */
function childFor(step: DelegationStep, childId: string): Rec | null {
  for (const child of delegationChildren(step)) if (child.child_id === childId) return child;
  return null;
}

/** Repaint one sub-card's head: name, role, how it is going, step count. */
function paintSubagentHead(sub: HTMLElement, parent: DelegationStep): void {
  const head = ownChild(sub, "sa-head");
  const body = ownChild(sub, "sa-body");
  if (!head || !body) return;
  const childId = sub.dataset.childId || "";
  const ended = childFor(parent, childId);
  const outcome = ended ? childOutcome(ended) : parent.status && parent.status !== "running" ? "stopped" : "running";
  const title = (ended && typeof ended.title === "string" && ended.title) || sub.dataset.title || "";
  const role = (ended && typeof ended.role === "string" && ended.role) || sub.dataset.role || "";
  head.textContent = "";
  const chev = el("span", "sa-chev", sub.classList.contains("open") ? "▾" : "▸");
  chev.setAttribute("aria-hidden", "true");
  head.appendChild(chev);
  head.appendChild(el("span", "sa-title", title ? publicText(title, 60) : delegationCopy("unnamed", "")));
  if (role) head.appendChild(roleBadge(role));
  head.appendChild(chip(outcome));
  const n = countSteps(body);
  head.appendChild(el("span", "sa-count", n === 1 ? delegationCopy("step") : delegationCopy("steps", String(n))));
}

/**
 * Put one relayed step into its child's sub-card inside the delegation
 * card's `.s-children` box, creating the sub-card on the child's first step.
 * A step that names no child keeps the flat placement.
 */
export function nestInSubagent(box: HTMLElement, parent: DelegationStep, card: HTMLElement, decoration: Rec): void {
  const childId = typeof decoration.delegation_child_id === "string" ? decoration.delegation_child_id : "";
  if (!childId) {
    box.appendChild(card);
    return;
  }
  let sub = (Array.from(box.children) as HTMLElement[]).find(
    (kid) => kid.classList.contains("s-subagent") && kid.dataset.childId === childId,
  );
  if (!sub) {
    sub = el("div", "s-subagent");
    sub.dataset.childId = childId;
    const title = decoration.child_title || decoration.child_name;
    if (typeof title === "string") sub.dataset.title = title;
    if (typeof decoration.child_role === "string") sub.dataset.role = decoration.child_role;
    const head = el("button", "sa-head");
    head.setAttribute("type", "button");
    head.setAttribute("aria-expanded", "false");
    const body = el("div", "sa-body");
    body.style.display = "none";
    const subCard = sub;
    head.onclick = (event?: Event) => {
      event?.stopPropagation?.();
      const open = subCard.classList.toggle("open");
      body.style.display = open ? "" : "none";
      head.setAttribute("aria-expanded", open ? "true" : "false");
      paintSubagentHead(subCard, parent);
    };
    sub.appendChild(head);
    sub.appendChild(body);
    box.appendChild(sub);
  }
  ownChild(sub, "sa-body")!.appendChild(card);
  paintSubagentHead(sub, parent);
}

/** Every sub-card head of one delegation card, after its step changed. */
export function repaintSubagents(card: HTMLElement, parent: DelegationStep): void {
  const box = ownChild(card, "s-children");
  if (!box) return;
  for (const kid of Array.from(box.children) as HTMLElement[]) {
    if (kid.classList.contains("s-subagent")) paintSubagentHead(kid, parent);
  }
}

/** Steps inside a delegation card, across its sub-cards. */
export function delegatedStepCount(box: HTMLElement): number {
  let n = 0;
  for (const kid of Array.from(box.children) as HTMLElement[]) {
    if (kid.classList.contains("step")) n += 1;
    else if (kid.classList.contains("s-subagent")) {
      const body = ownChild(kid, "sa-body");
      if (body) n += countSteps(body);
    }
  }
  return n;
}
