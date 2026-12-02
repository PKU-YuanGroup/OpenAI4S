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
import { LANG } from "../../i18n/runtime";
import { el } from "../messages/dom";
import { publicText } from "../scrub/scrub";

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
