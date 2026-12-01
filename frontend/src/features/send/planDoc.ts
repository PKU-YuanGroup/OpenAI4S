/**
 * G-62: the approved plan as a document tab in the right panel.
 *
 * The plan was only a card in the conversation, gone from view a few steps
 * into execution. Approving a plan now opens it as the dock's "Plan" tab,
 * which follows its progress (status, step results, parallel groups, scope
 * and risks) and stays reachable from the header chip; the inline card stays
 * in the transcript. A draft is still reviewed on its card, so opening a
 * draft scrolls there instead.
 *
 * Registered onto the dock (`artifacts/ui.registerDockPane`) and onto the
 * chip (`planChip.setPlanChipOpener`) by `installPlanDoc`.
 */

import { effect } from "@preact/signals";
import { LANG, onLanguageChange } from "../../i18n/runtime";
import { planReady, planStatus } from "../../stores/stream";
import { activeTab } from "../../stores/ui";
import { registerDockPane, renderDockTabs, setActiveTab } from "../artifacts/ui";
import { el } from "../messages/dom";
import { icon } from "./icon";
import { planCardLabels, planHead, planScopeSection, planStepsList, type Plan } from "./plan";
import { planTick, scrollToPlanCard, setPlanChipOpener, type PlanOpenOptions } from "./planChip";

const COPY = {
  en: { tab: "Plan", empty: "No plan in this session yet.", rationale: "Rationale" },
  zh: { tab: "计划", empty: "这个会话还没有计划。", rationale: "理由" },
} as const;

function copy(key: keyof (typeof COPY)["en"]): string {
  return COPY[LANG === "en" ? "en" : "zh"][key];
}

export const PLAN_PANE = "plan";

/** The plan approved in this page, by id: its tab shows before its status moves. */
let openedFor: unknown = null;

function planKey(plan: Plan): unknown {
  return (plan as { plan_id?: unknown }).plan_id ?? plan;
}

function currentPlan(): { plan: Plan; status: string } | null {
  const plan = planReady.value;
  if (!plan || typeof plan !== "object") return null;
  const status = String(planStatus.value || (plan as Plan).status || "draft");
  if (status === "discarded") return null;
  return { plan: plan as Plan, status };
}

/** Whether the dock shows the Plan tab: an approved plan, or one just approved. */
export function hasPlanDocument(): boolean {
  const current = currentPlan();
  return !!current && (current.status !== "draft" || openedFor === planKey(current.plan));
}

/** The Plan tab button, or null while there is no plan to show. */
export function planDocTab(): HTMLElement | null {
  if (!hasPlanDocument()) return null;
  const tab = el("button", "dock-tab");
  tab.setAttribute("type", "button");
  if (tab.dataset) tab.dataset.dockTab = PLAN_PANE;
  const ic = el("span", "ic");
  ic.innerHTML = icon("list-check", 14);
  tab.appendChild(ic);
  tab.appendChild(el("span", "t-name", copy("tab")));
  return tab;
}

/** The plan as a document: head, rationale, steps with results, scope and risks. */
export function planDocument(plan: Plan, status: string): HTMLElement {
  const doc = el("article", "plan-doc");
  const labels = planCardLabels(plan.steps || [], status);
  doc.appendChild(planHead(plan, labels.eyebrow));
  if (labels.status) doc.appendChild(el("div", "pc-status " + labels.statusCls, labels.status));
  const rationale = typeof plan.rationale === "string" ? plan.rationale.trim() : "";
  if (rationale) {
    const box = el("div", "plan-doc-rationale");
    box.appendChild(el("div", "pc-scope-h", copy("rationale")));
    box.appendChild(el("div", "pc-scope-t", rationale));
    doc.appendChild(box);
  }
  doc.appendChild(planStepsList(plan, status));
  const scope = planScopeSection(plan);
  if (scope) doc.appendChild(scope);
  return doc;
}

/** Paint `#dock-plan` from the current plan. */
export function renderPlanDocument(): void {
  if (typeof document === "undefined") return;
  const pane = document.getElementById("dock-" + PLAN_PANE);
  if (!pane) return;
  pane.innerHTML = "";
  const current = currentPlan();
  if (!current) {
    pane.appendChild(el("div", "plan-doc-empty", copy("empty")));
    return;
  }
  pane.appendChild(planDocument(current.plan, current.status));
}

/** Open the plan: its document tab once approved, its card while a draft. */
export function openPlanDocument(options: PlanOpenOptions = {}): void {
  const current = currentPlan();
  if (!current) return;
  if (current.status === "draft" && !options.approved) {
    scrollToPlanCard();
    return;
  }
  openedFor = planKey(current.plan);
  setActiveTab(PLAN_PANE);
}

let installed = false;

export function installPlanDoc(): void {
  if (installed) return;
  installed = true;
  registerDockPane({ id: PLAN_PANE, tab: planDocTab, render: renderPlanDocument });
  setPlanChipOpener(openPlanDocument);
  effect(() => {
    void planReady.value;
    void planStatus.value;
    void planTick.value;
    if (typeof document === "undefined") return;
    renderDockTabs();
    if (activeTab.peek() === PLAN_PANE) renderPlanDocument();
  });
  onLanguageChange(() => {
    if (activeTab.peek() === PLAN_PANE) renderPlanDocument();
  });
}
