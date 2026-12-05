/**
 * Structured plan card + live progress. Port of app.js:5876-6041.
 *
 * `PLAN_SETTLED_STEP_STATUSES` matches `PlanService._SETTLED_STEP_STATUSES`.
 * `skipped` is in the settled set. Dispatch takes the turn ticket BEFORE the
 * POST so a terminal event that beats the 202 cannot be revived by the await.
 */

import "./plan.css";
import { LANG, t, tOptional } from "../../i18n/runtime";
import { turnDone } from "./turn";
import { _openGen, currentId } from "../../stores/session";
import { defaultModelName } from "../../stores/customize";
import {
  planMode,
  planPending,
  planPendingTurn,
  planReady,
  planStatus,
  running,
} from "../../stores/stream";
import { $, el } from "../messages/dom";
import { down } from "../messages/scroll";
import { api, apiErrorText } from "../sessions/api";
import { hint } from "../sessions/chrome";
import { enableComposer } from "../sessions/dom";
import { callLane, setCancelHidden } from "./host";
import { icon, iconEl } from "./icon";
import { notePlanTick, openPlan } from "./planChip";
import {
  commitTurnTicket,
  openTurnTicket,
  ownsTurnTicket,
  resumeWatch,
} from "./ticket";

export function planConfLevel(c: unknown): "high" | "medium" | "low" {
  if (c == null || c === "") return "medium";
  const s = String(c).toLowerCase();
  const n = parseFloat(s);
  if (s.includes("high") || s.includes("高") || (!isNaN(n) && n >= 0.75)) return "high";
  if (s.includes("low") || s.includes("低") || (!isNaN(n) && n > 0 && n < 0.4)) return "low";
  return "medium";
}

export const PLAN_SETTLED_STEP_STATUSES = ["completed", "failed", "skipped"];

export function planStepSettled(status: unknown): boolean {
  return PLAN_SETTLED_STEP_STATUSES.includes(String(status));
}

export function planStepIcon(status: unknown): string {
  if (status === "completed") return "check";
  if (status === "in_progress") return "circle-dot";
  if (status === "failed") return "x";
  if (status === "skipped") return "circle";
  return "circle";
}

/**
 * Plan-card copy the generated F-07 dictionaries do not carry. Kept here so
 * `i18n/en.ts` / `zh.ts` stay byte-for-byte extracts.
 */
const PLAN_COPY: Record<"zh" | "en", Record<string, string>> = {
  zh: {
    "plan.eyebrow.unconfirmed": "计划已结束，有步骤未确认完成",
    "plan.status.unconfirmed": "执行已结束（{0}/{1}），{2} 个步骤开始后未确认完成",
    "plan.status.unmarked": "执行已结束（{0}/{1}），{2} 个步骤没有标记为完成",
    "plan.step.unconfirmed": "已开始，未确认完成",
    "plan.scope.title": "范围与风险",
    "plan.scope.only": "范围",
    "plan.risks.title": "风险",
    "plan.decisions.title": "需要你决定的事",
    "plan.parallel": "并行运行 · {0} 个智能体",
    "plan.conf.high": "高置信度",
    "plan.conf.medium": "中等置信度",
    "plan.conf.low": "低置信度",
  },
  en: {
    "plan.eyebrow.unconfirmed": "PLAN ENDED — STEPS NOT CONFIRMED",
    "plan.status.unconfirmed": "Execution ended ({0}/{1}); {2} started step(s) not confirmed",
    "plan.status.unmarked": "Execution ended ({0}/{1}); {2} step(s) not marked done",
    "plan.step.unconfirmed": "Started, not confirmed",
    "plan.scope.title": "Scope and risks",
    "plan.scope.only": "Scope",
    "plan.risks.title": "Risks",
    "plan.decisions.title": "Decisions for you",
    "plan.parallel": "Runs in parallel · {0} agents",
    "plan.conf.high": "high confidence",
    "plan.conf.medium": "medium confidence",
    "plan.conf.low": "low confidence",
  },
};

export function planT(key: string, ...args: unknown[]): string {
  const fromDict = tOptional(key);
  const s = fromDict != null ? fromDict : PLAN_COPY[LANG]?.[key] || PLAN_COPY.en[key] || key;
  return args.length
    ? String(s).replace(/\{(\d+)\}/g, (m, i) => (args[+i] != null ? String(args[+i]) : m))
    : s;
}

/**
 * R1-UIC-20: the confidence badge's words. The server stores the plan's own
 * word (`server/plans.py` asks for `high|medium|low` and turns a number into
 * one of them); those three are worded in the page's language. Any other
 * stored word keeps its own text ("high 置信度" was the stored English word
 * on a Chinese page). A number, or a numeric string, gets its level's words.
 */
export function planConfText(c: unknown): string {
  const word = typeof c === "string" ? c.trim().toLowerCase() : "";
  if (word === "high" || word === "medium" || word === "low") return planT("plan.conf." + word);
  if (typeof c === "string" && isNaN(parseFloat(c))) return t("plan.confidenceSuffix", c);
  return planT("plan.conf." + planConfLevel(c));
}

/**
 * A step row's class and glyph. `in_progress` pulses only while the plan is
 * executing; under any other plan status nothing is running that step, so it
 * is drawn as started-but-not-confirmed instead of as live work.
 */
export function planStepView(
  stepStatus: unknown,
  planStatus: string,
): { cls: string; icon: string; unconfirmed: boolean } {
  const status = stepStatus ? String(stepStatus) : "pending";
  if (status === "in_progress" && planStatus !== "executing") {
    return { cls: "unconfirmed", icon: "circle-dot", unconfirmed: true };
  }
  return { cls: status, icon: planStepIcon(status), unconfirmed: false };
}

/**
 * The card's eyebrow and footer. A `completed` plan with a step still
 * `in_progress` is not shown as complete: the server no longer stores that
 * pair, but rows written before it did still carry it.
 */
export function planCardLabels(
  steps: readonly { status?: string }[],
  st: string,
): { eyebrow: string; status: string; statusCls: string } {
  const done = steps.filter((s) => s.status === "completed").length;
  const total = steps.length;
  const open = steps.filter((s) => s.status === "in_progress").length;
  if (st === "completed" && open > 0) {
    return {
      eyebrow: planT("plan.eyebrow.unconfirmed"),
      status: planT("plan.status.unconfirmed", done, total, open),
      statusCls: "unconfirmed",
    };
  }
  // R1-UIC-11: the server keeps `completed` for an execution turn that ended
  // normally with steps never marked (`pending`: no `host.plan_update` for
  // them). That is a run that ended, not a plan carried out: "PLAN COMPLETE"
  // over "0/2" said both.
  const unmarked = steps.filter((s) => !planStepSettled(s.status)).length;
  if (st === "completed" && unmarked > 0) {
    return {
      eyebrow: planT("plan.eyebrow.unconfirmed"),
      status: planT("plan.status.unmarked", done, total, unmarked),
      statusCls: "unconfirmed",
    };
  }
  const eyebrow =
    st === "draft"
      ? t("plan.eyebrow.draft")
      : st === "executing"
        ? t("plan.eyebrow.executing")
        : st === "completed"
          ? t("plan.eyebrow.completed")
          : st === "failed"
            ? t("plan.eyebrow.failed")
            : st === "paused"
              ? t("plan.eyebrow.paused")
              : t("plan.eyebrow.default");
  const status =
    st === "executing"
      ? t("plan.status.executing", done, total)
      : st === "completed"
        ? t("plan.status.completed", done, total)
        : st === "failed"
          ? t("plan.status.failed", done, total)
          : st === "paused"
            ? t(
                "plan.status.paused",
                done,
                total,
                steps.filter((x) => !planStepSettled(x.status)).length,
              )
            : "";
  return { eyebrow, status, statusCls: st };
}

type PlanStep = {
  id?: string;
  title?: string;
  content?: string;
  detail?: string;
  status?: string;
  deliverables?: unknown[];
  /** G-63: one line on what the step found, shown under it. */
  result?: string;
  /** G-65: steps sharing a group run side by side (a delegation annotation). */
  parallel_group?: string;
};

export type Plan = {
  title?: string;
  confidence?: unknown;
  /** G-66: what the plan covers and what limits its conclusions. */
  scope_and_risks?: unknown;
  /** H-83: one risk per item. */
  risks?: unknown;
  /** H-83: one choice left to the user per item. */
  decisions?: unknown;
  status?: string;
  steps?: PlanStep[];
  [key: string]: unknown;
};

function asPlan(value: unknown): Plan {
  return value && typeof value === "object" ? (value as Plan) : {};
}

export function renderPlanCard(plan: unknown, status?: string | null): void {
  const p = asPlan(plan);
  if (!plan || !currentId.value) return;
  const st = status || p.status || "draft";
  planReady.value = p;
  planStatus.value = st;
  const old = $("#plan-card-live");
  if (old) old.remove();
  if (typeof document !== "undefined") {
    document.querySelectorAll(".plan-card:not(.rich)").forEach((n) => n.remove());
  }
  if (st === "discarded") {
    planReady.value = null;
    return;
  }
  const card = el("div", "plan-card rich");
  card.id = "plan-card-live";
  const labels = planCardLabels(p.steps || [], st);
  card.appendChild(planHead(p, labels.eyebrow));
  card.appendChild(planStepsList(p, st));
  const scope = planScopeSection(p);
  if (scope) card.appendChild(scope);
  appendPlanControls(card, st, labels);
  const host = $("#messages");
  if (host) host.appendChild(card);
  // G-64/G-62: the header chip and the plan's document tab follow the card.
  notePlanTick();
  down();
}

/** The plan's eyebrow, title and confidence badge (card and document tab). */
export function planHead(p: Plan, eyebrow: string): HTMLElement {
  const head = el("div", "pc-head");
  const tt = el("div", "pc-title-wrap");
  tt.appendChild(el("div", "pc-eyebrow", eyebrow));
  tt.appendChild(el("div", "pc-title", p.title || t("plan.title.default")));
  head.appendChild(tt);
  if (p.confidence) {
    const lvl = planConfLevel(p.confidence);
    const badge = el("span", "pc-conf " + lvl);
    badge.appendChild(el("span", null, planConfText(p.confidence)));
    head.appendChild(badge);
  }
  return head;
}

/** The plan's steps, live status and results included (card and document tab). */
export function planStepsList(p: Plan, st: string): HTMLElement {
  const steps = el("div", "pc-steps");
  // G-65: consecutive steps of one parallel group sit side by side in a box
  // that says so; `.pc-step` rows keep their ids for live progress.
  let group: { key: string; row: HTMLElement; head: HTMLElement; n: number } | null = null;
  const place = (row: HTMLElement, key: string): void => {
    if (!key) {
      group = null;
      steps.appendChild(row);
      return;
    }
    if (!group || group.key !== key) {
      const box = el("div", "pc-par");
      box.dataset.parallelGroup = key;
      const head = el("div", "pc-par-h");
      const lane = el("div", "pc-par-row");
      box.appendChild(head);
      box.appendChild(lane);
      steps.appendChild(box);
      group = { key, row: lane, head, n: 0 };
    }
    group.row.appendChild(row);
    group.n += 1;
    group.head.textContent = planT("plan.parallel", group.n);
  };
  (p.steps || []).forEach((s, i) => {
    const sid = s.id || "s" + (i + 1);
    const view = planStepView(s.status, st);
    const row = el("div", "pc-step " + view.cls);
    row.dataset.stepId = sid;
    if (view.unconfirmed) row.title = planT("plan.step.unconfirmed");
    const chk = el("span", "pc-check");
    chk.innerHTML = icon(view.icon, 15);
    row.appendChild(chk);
    const body = el("div", "pc-step-body");
    body.appendChild(
      el("div", "pc-step-t", i + 1 + ". " + (s.title || s.content || t("plan.step.default"))),
    );
    if (s.detail) body.appendChild(el("div", "pc-step-d", s.detail));
    if (typeof s.result === "string" && s.result) body.appendChild(el("div", "pc-step-r", s.result));
    if ((s.deliverables || []).length) {
      const chips = el("div", "pc-chips");
      (s.deliverables || []).forEach((d) => {
        const c = el("span", "pc-chip");
        c.appendChild(iconEl("file-text", 11));
        c.appendChild(el("span", null, String(d)));
        chips.appendChild(c);
      });
      body.appendChild(chips);
    }
    row.appendChild(body);
    place(row, typeof s.parallel_group === "string" ? s.parallel_group : "");
  });
  return steps;
}

function appendPlanControls(
  card: HTMLElement,
  st: string,
  labels: { status: string; statusCls: string },
): void {
  if (st === "draft") {
    const rev = el("div", "pc-revise");
    const ta = el("textarea", "pc-revise-input") as HTMLTextAreaElement;
    ta.placeholder = t("plan.revise.placeholder");
    ta.rows = 1;
    ta.onkeydown = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        const v = ta.value.trim();
        if (v) {
          ta.value = "";
          void revisePlan(v).then((sent) => {
            // Not dispatched (a turn is running, or the POST failed): the
            // change request is only here, so it goes back unless the user
            // has started another one.
            if (!sent && !ta.value.trim()) ta.value = v;
          });
        }
      }
    };
    rev.appendChild(ta);
    card.appendChild(rev);
    const pa = el("div", "pa");
    const ok = el("button", "approve-btn");
    ok.appendChild(iconEl("check", 15));
    ok.appendChild(el("span", null, t("plan.approve")));
    ok.onclick = () => void approvePlan();
    const no = el("button", "outline-btn small", t("plan.discard"));
    no.onclick = () => void discardPlan();
    pa.appendChild(ok);
    pa.appendChild(no);
    card.appendChild(pa);
  } else {
    const stEl = el("div", "pc-status " + labels.statusCls);
    stEl.textContent = labels.status;
    card.appendChild(stEl);
    if (st === "paused") {
      const pa = el("div", "pa");
      const go = el("button", "approve-btn");
      go.appendChild(iconEl("check", 15));
      go.appendChild(el("span", null, t("plan.resume")));
      go.onclick = () => void resumePlan();
      const no = el("button", "outline-btn small", t("plan.discard"));
      no.onclick = () => void discardPlan();
      pa.appendChild(go);
      pa.appendChild(no);
      card.appendChild(pa);
    }
  }
}

export function updatePlanProgress(m: Record<string, unknown>): void {
  const ready = planReady.value as Plan | null;
  const result = typeof m.result === "string" && m.result ? m.result : "";
  if (ready) {
    const s = (ready.steps || []).find((x) => x.id === m.step_id);
    if (s) {
      s.status = String(m.status || s.status);
      if (result) s.result = result;
    }
  }
  // G-64/G-62: the header chip and the plan's document tab follow the tick,
  // whether or not the inline card is on screen.
  notePlanTick();
  const card = $("#plan-card-live");
  if (!card) return;
  let row: HTMLElement | null = null;
  card.querySelectorAll(".pc-step").forEach((r) => {
    if ((r as HTMLElement).dataset.stepId === m.step_id) row = r as HTMLElement;
  });
  if (row) {
    (row as HTMLElement).className = "pc-step " + (m.status || "pending");
    const chk = (row as HTMLElement).querySelector(".pc-check");
    if (chk) chk.innerHTML = icon(planStepIcon(m.status), 15);
    if (result) showStepResult(row as HTMLElement, result);
  }
  const foot = card.querySelector(".pc-status.executing");
  if (foot && ready) {
    const done = (ready.steps || []).filter((s) => s.status === "completed").length;
    const total = (ready.steps || []).length;
    foot.textContent = t("plan.status.executing", done, total);
  }
  down();
}

// R1-UIC-3: "1." is a marker, "0.5" is a number.
const POINT_BULLET = /^\s*(?:[-*•·]|\(?\d{1,2}(?:[)、]|\.(?!\d))|[①-⑩])\s*/;
// R1-UIC-3: a period after an abbreviation or an initial ("et al. (2020)",
// "e.g. HeLa", "Fig. S2", "U.S. Census") ends no sentence; a numbered marker
// still starts a point.
const POINT_SPLIT =
  /(?<=[。；;])\s*|(?<=\.)\s+(?=\d{1,2}[).、]\s)|(?<=\.)(?<!\b(?:e\.g|i\.e|et al|cf|vs|approx|ca|[Ff]igs?|[Ee]qs?|[Rr]efs?|[Ss]uppl|[Ss]ec|Dr|Prof|St|[A-Z])\.)\s+(?=[A-Z(])/;

/**
 * H-83: short points from a list, or from text written one per line -- and
 * a one-paragraph text cut after each sentence, so five caveats run
 * together read as five lines.
 */
export function planPoints(value: unknown): string[] {
  let parts: string[] = [];
  if (Array.isArray(value)) parts = value.map((item) => String(item ?? ""));
  else if (typeof value === "string" && value.trim()) {
    const lines = value.split(/\n+/).filter((line) => line.trim());
    parts = lines.length > 1 ? lines : value.split(POINT_SPLIT);
  }
  return parts.map((part) => part.replace(POINT_BULLET, "").trim()).filter(Boolean);
}

/**
 * G-66: the plan's scope and risks, under its steps; null when it has none.
 * H-83: one line per point, and the risks apart from the decisions the
 * plan leaves to the user, each under its own heading.
 */
export function planScopeSection(plan: {
  scope_and_risks?: unknown;
  risks?: unknown;
  decisions?: unknown;
}): HTMLElement | null {
  const scope = planPoints(plan.scope_and_risks);
  const risks = planPoints(plan.risks);
  const decisions = planPoints(plan.decisions);
  if (!scope.length && !risks.length && !decisions.length) return null;
  const box = el("div", "pc-scope");
  const group = (title: string, points: string[], kind: string): void => {
    if (!points.length) return;
    box.appendChild(el("div", "pc-scope-h", title));
    if (points.length === 1 && kind === "scope") {
      box.appendChild(el("div", "pc-scope-t", points[0]!));
      return;
    }
    const list = el("ul", "pc-scope-l " + kind);
    for (const point of points) list.appendChild(el("li", "pc-scope-i", point));
    box.appendChild(list);
  };
  // With its own lists beside it, the scope text is the scope only.
  const split = risks.length > 0 || decisions.length > 0;
  group(planT(split ? "plan.scope.only" : "plan.scope.title"), scope, "scope");
  group(planT("plan.risks.title"), risks, "risks");
  group(planT("plan.decisions.title"), decisions, "decisions");
  return box;
}

/** G-63: the step's one-line result under its title and detail, live. */
function showStepResult(row: HTMLElement, result: string): void {
  const body = row.querySelector(".pc-step-body");
  if (!body) return;
  let line = body.querySelector(".pc-step-r") as HTMLElement | null;
  if (!line) {
    line = el("div", "pc-step-r");
    const chips = body.querySelector(".pc-chips");
    if (chips) body.insertBefore(line, chips);
    else body.appendChild(line);
  }
  line.textContent = result;
}

async function dispatchPlanTurn(
  path: string,
  body: Record<string, unknown>,
  runningHint: string,
  failedKey: string,
): Promise<boolean> {
  if (!currentId.value || running.value) return false;
  const token = openTurnTicket();
  running.value = true;
  enableComposer(false);
  setCancelHidden(false);
  hint(runningHint, false, true);
  try {
    const accepted = (await api(`/frames/${currentId.value}${path}`, {
      method: "POST",
      body: JSON.stringify(body),
    })) as { request_id?: unknown; execution_id?: unknown } | null;
    if (!ownsTurnTicket(token)) return true;
    commitTurnTicket(token, accepted || {});
    resumeWatch(currentId.value, _openGen.value);
    return true;
  } catch (e) {
    hint(t(failedKey, apiErrorText(e)), true);
    if (ownsTurnTicket(token)) turnDone("failed");
    return false;
  }
}

export async function approvePlan(): Promise<void> {
  if (
    await dispatchPlanTurn(
      "/plan/approve",
      { model: defaultModelName.value },
      t("plan.autoExecuting"),
      "plan.approveFailed",
    )
  ) {
    planMode.value = false;
    const pt = $("#plan-toggle");
    if (pt) pt.classList.remove("on");
    // G-62: the approved plan opens as a document in the right panel and
    // stays there while it runs; the card stays in the conversation.
    openPlan({ approved: true });
  }
}

export async function resumePlan(): Promise<void> {
  await dispatchPlanTurn(
    "/plan/resume",
    { model: defaultModelName.value },
    t("plan.resuming"),
    "plan.resumeFailed",
  );
}

export async function discardPlan(): Promise<void> {
  const fid = currentId.value;
  if (!fid) return;
  const gen = _openGen.value;
  try {
    await api(`/frames/${fid}/plan/discard`, { method: "POST", body: "{}" });
  } catch {
    /* discard is best-effort */
  }
  // The live plan card and plan state below belong to whichever session is
  // on screen now; if that is no longer the one discarded, leave them be.
  if (currentId.value !== fid || _openGen.value !== gen) return;
  const card = $("#plan-card-live");
  if (card) card.remove();
  planReady.value = null;
  planStatus.value = "discarded";
  planPending.value = false;
  planPendingTurn.value = null;
  hint(t("toast.planDiscarded"));
}

/** True when the revision turn was dispatched. */
export async function revisePlan(changes: string): Promise<boolean> {
  return dispatchPlanTurn(
    "/plan/revise",
    { changes, model: defaultModelName.value },
    t("toast.planRevising"),
    "toast.reviseFailed",
  );
}

export function showPlanApproval(): void {
  if ($("#plan-card-live")) return;
  const card = el("div", "plan-card");
  card.appendChild(el("div", null, t("plan.legacy.intro")));
  const pa = el("div", "pa");
  const ok = el("button", "approve-btn");
  ok.appendChild(iconEl("check", 15));
  ok.appendChild(el("span", null, t("plan.approve")));
  ok.onclick = () => {
    card.remove();
    void callLane("send", t("plan.legacy.approvedPrompt"), { execute: true });
  };
  const no = el("button", "outline-btn small", t("common.cancel"));
  no.onclick = () => card.remove();
  pa.appendChild(ok);
  pa.appendChild(no);
  card.appendChild(pa);
  const host = $("#messages");
  if (host) host.appendChild(card);
  down();
}
