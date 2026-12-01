/**
 * G-64: the session header names the plan's current step and opens the plan.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { planReady, planStatus } from "../../stores/stream";
import {
  currentPlanStep,
  installPlanChip,
  paintPlanChip,
  planChipLabel,
  setPlanChipOpener,
} from "./planChip";

type Node = {
  className: string;
  textContent: string;
  title: string;
  dataset: Record<string, string>;
  attrs: Record<string, string>;
  children: Node[];
  hidden: () => boolean;
  classList: { toggle: (name: string, on?: boolean) => void };
  appendChild: (child: Node) => Node;
  setAttribute: (name: string, value: string) => void;
  onclick: (() => void) | null;
};

function node(className = ""): Node {
  const classes = new Set(className.split(" ").filter(Boolean));
  let text = "";
  const self: Node = {
    get className() {
      return [...classes].join(" ");
    },
    set className(value: string) {
      classes.clear();
      value.split(" ").filter(Boolean).forEach((c) => classes.add(c));
    },
    get textContent() {
      return self.children.length ? self.children.map((c) => c.textContent).join("") : text;
    },
    set textContent(value: string) {
      // As the DOM does: setting the text drops the children.
      self.children = [];
      text = value;
    },
    title: "",
    dataset: {},
    attrs: {},
    children: [],
    hidden: () => classes.has("hidden"),
    classList: {
      toggle: (name: string, on?: boolean) => {
        if (on ?? !classes.has(name)) classes.add(name);
        else classes.delete(name);
      },
    },
    appendChild(child: Node) {
      self.children.push(child);
      return child;
    },
    setAttribute(name: string, value: string) {
      self.attrs[name] = value;
    },
    onclick: null,
  } as Node;
  return self;
}

let chip: Node;

beforeEach(async () => {
  await setLang("en");
  chip = node("plan-chip hidden");
  vi.stubGlobal("document", {
    getElementById: (id: string) => (id === "plan-chip" ? chip : null),
    createElement: () => node(),
    querySelectorAll: () => [],
    documentElement: { lang: "en", setAttribute: () => {} },
  });
  planReady.value = null;
  planStatus.value = null;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const plan = (statuses: string[]) => ({
  title: "FDR simulation",
  steps: statuses.map((status, index) => ({ id: `s${index + 1}`, title: `step ${index + 1}`, status })),
});

describe("the plan chip (G-64)", () => {
  it("names the step in progress", () => {
    expect(currentPlanStep(plan(["completed", "completed", "in_progress", "pending"]).steps)).toBe(3);
    expect(currentPlanStep(plan(["completed", "pending"]).steps)).toBe(2);
    expect(currentPlanStep(plan(["completed", "completed"]).steps)).toBe(2);
    expect(planChipLabel(plan(["completed", "in_progress", "pending"]), "executing")).toEqual({
      long: "Plan · step 2 of 3",
      short: "2/3",
    });
    expect(planChipLabel(plan(["pending"]), "draft")?.long).toBe("Plan · draft");
    expect(planChipLabel(plan(["completed", "completed"]), "completed")?.long).toBe("Plan · done (2/2)");
    expect(planChipLabel(plan(["pending"]), "discarded")).toBeNull();
    expect(planChipLabel(null, "executing")).toBeNull();
  });

  it("is painted from the plan state, follows it, and opens the plan", () => {
    installPlanChip();
    expect(chip.hidden()).toBe(true);

    planReady.value = plan(["completed", "in_progress", "pending", "pending"]);
    planStatus.value = "executing";
    expect(chip.hidden()).toBe(false);
    expect(chip.children.map((c) => c.textContent)).toEqual(["Plan · step 2 of 4", "2/4"]);
    expect(chip.attrs["aria-label"]).toContain("Plan · step 2 of 4");

    // `updatePlanProgress` ticks steps in place, then repaints.
    (planReady.value as ReturnType<typeof plan>).steps[1]!.status = "completed";
    paintPlanChip();
    expect(chip.children[0]!.textContent).toBe("Plan · step 3 of 4");

    const opened = vi.fn();
    setPlanChipOpener(opened);
    chip.onclick!();
    expect(opened).toHaveBeenCalledOnce();

    planStatus.value = "discarded";
    expect(chip.hidden()).toBe(true);
  });

  it("speaks the UI language", async () => {
    await setLang("zh");
    expect(planChipLabel(plan(["in_progress", "pending"]), "executing")?.long).toBe("计划 · 第 1 步，共 2 步");
    await setLang("en");
  });
});
