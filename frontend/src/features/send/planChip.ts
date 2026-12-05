/**
 * G-64: the session header says where the plan is ("Plan · step 3 of 5") and
 * opens it. The plan was a card in the conversation that scrolled out of view
 * a few steps into execution, and nothing above the conversation said a plan
 * was running at all.
 *
 * The chip is `#plan-chip` in the header (`components/dashboard/Shell.tsx`).
 * It is painted from `planReady` / `planStatus` whenever they change, and by
 * `updatePlanProgress` after it ticks a step in place.
 */

import { effect, signal } from "@preact/signals";
import { LANG, onLanguageChange } from "../../i18n/runtime";
import { planReady, planStatus } from "../../stores/stream";

type ChipStep = { status?: string };

const COPY = {
  en: {
    draft: "Plan · draft",
    step: "Plan · step {0} of {1}",
    done: "Plan · done ({0}/{1})",
    ended: "Plan · ended ({0}/{1})",
    stepShort: "{0}/{1}",
    open: "Open the plan",
  },
  zh: {
    draft: "计划 · 草稿",
    step: "计划 · 第 {0} 步，共 {1} 步",
    done: "计划 · 已完成（{0}/{1}）",
    ended: "计划 · 已结束（{0}/{1}）",
    stepShort: "{0}/{1}",
    open: "打开计划",
  },
} as const;

type CopyKey = keyof (typeof COPY)["en"];

export function planChipCopy(key: CopyKey, ...args: Array<string | number>): string {
  let text: string = COPY[LANG === "en" ? "en" : "zh"][key];
  args.forEach((value, index) => {
    text = text.split("{" + index + "}").join(String(value));
  });
  return text;
}

const SETTLED = ["completed", "failed", "skipped"];

/**
 * The step a plan is on: the first one in progress, else the first not yet
 * settled, else the last. 1-based; 0 for a plan with no steps.
 */
export function currentPlanStep(steps: readonly ChipStep[]): number {
  if (!steps.length) return 0;
  const running = steps.findIndex((s) => s.status === "in_progress");
  if (running >= 0) return running + 1;
  const open = steps.findIndex((s) => !SETTLED.includes(String(s.status || "pending")));
  return open >= 0 ? open + 1 : steps.length;
}

/** The chip's long and short words for a plan, or null when it shows nothing. */
export function planChipLabel(
  plan: unknown,
  status: unknown,
): { long: string; short: string } | null {
  if (!plan || typeof plan !== "object") return null;
  const st = String(status || (plan as { status?: string }).status || "draft");
  if (st === "discarded") return null;
  const steps = (Array.isArray((plan as { steps?: unknown }).steps)
    ? (plan as { steps: ChipStep[] }).steps
    : []) as ChipStep[];
  const total = steps.length;
  if (st === "draft") return { long: planChipCopy("draft"), short: planChipCopy("draft") };
  const done = steps.filter((s) => s.status === "completed").length;
  if (st === "completed") {
    // R1-UIC-11: "done (0/2)" for a run that ended with steps unmarked.
    const ended = steps.some((s) => !SETTLED.includes(String(s.status || "pending")));
    return { long: planChipCopy(ended ? "ended" : "done", done, total), short: planChipCopy("stepShort", done, total) };
  }
  const k = currentPlanStep(steps);
  return { long: planChipCopy("step", k, total), short: planChipCopy("stepShort", k, total) };
}

/**
 * Bumped when a plan step changes in place (`updatePlanProgress`), which the
 * `planReady` signal cannot see; the chip and the plan's document tab both
 * repaint on it.
 */
export const planTick = signal(0);

export function notePlanTick(): void {
  planTick.value += 1;
}

export type PlanOpenOptions = { approved?: boolean };

/** Scroll the inline plan card into view (the default way to open a plan). */
export function scrollToPlanCard(): void {
  if (typeof document === "undefined") return;
  const card = document.getElementById("plan-card-live");
  if (card && typeof card.scrollIntoView === "function") card.scrollIntoView({ block: "start", behavior: "smooth" });
}

let opener: (options: PlanOpenOptions) => void = () => scrollToPlanCard();

/** What opening the plan does (G-62: its document tab in the right panel). */
export function setPlanChipOpener(open: (options: PlanOpenOptions) => void): void {
  opener = open;
}

/** Open the plan: from the header chip, and once a plan is approved. */
export function openPlan(options: PlanOpenOptions = {}): void {
  opener(options);
}

/** Paint `#plan-chip` from the current plan state. */
export function paintPlanChip(): void {
  if (typeof document === "undefined") return;
  const chip = document.getElementById("plan-chip");
  if (!chip) return;
  const label = planChipLabel(planReady.value, planStatus.value);
  chip.classList.toggle("hidden", !label);
  if (!label) {
    chip.textContent = "";
    return;
  }
  chip.textContent = "";
  const long = document.createElement("span");
  long.className = "plan-chip-long";
  long.textContent = label.long;
  const short = document.createElement("span");
  short.className = "plan-chip-short";
  short.textContent = label.short;
  chip.appendChild(long);
  chip.appendChild(short);
  chip.title = planChipCopy("open");
  chip.setAttribute("aria-label", label.long + " — " + planChipCopy("open"));
  chip.dataset.planStatus = String(planStatus.value || "");
  chip.onclick = () => openPlan();
}

let installed = false;

/** Repaint the chip whenever the plan or the UI language changes. */
export function installPlanChip(): void {
  if (installed) return;
  installed = true;
  effect(() => {
    void planReady.value;
    void planStatus.value;
    void planTick.value;
    paintPlanChip();
  });
  onLanguageChange(() => paintPlanChip());
}
