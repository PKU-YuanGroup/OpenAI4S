/**
 * G-62: the approved plan is a document tab in the right panel, reachable
 * from the header chip, while the inline card stays in the conversation.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const dock = vi.hoisted(() => ({
  panes: [] as Array<{ id: string; tab: () => unknown; render: () => void }>,
  active: [] as string[],
}));
vi.mock("../artifacts/ui", () => ({
  registerDockPane: (pane: { id: string; tab: () => unknown; render: () => void }) => dock.panes.push(pane),
  renderDockTabs: () => {},
  setActiveTab: (tab: string) => {
    dock.active.push(tab);
    const pane = dock.panes.find((p) => p.id === tab);
    if (pane) pane.render();
  },
}));

type Node = {
  tag: string;
  className: string;
  text: string;
  children: Node[];
  dataset: Record<string, string>;
  attrs: Record<string, string>;
  innerHTML: string;
  textContent: string;
  appendChild: (child: Node) => Node;
  setAttribute: (name: string, value: string) => void;
};

function node(tag: string): Node {
  const self = {
    tag,
    className: "",
    text: "",
    children: [] as Node[],
    dataset: {} as Record<string, string>,
    attrs: {} as Record<string, string>,
    get innerHTML() {
      return "";
    },
    set innerHTML(_value: string) {
      self.children = [];
    },
    get textContent(): string {
      return self.children.length ? self.children.map((c) => c.textContent).join(" ") : self.text;
    },
    set textContent(value: string) {
      self.children = [];
      self.text = value;
    },
    appendChild(child: Node) {
      self.children.push(child);
      return child;
    },
    setAttribute(name: string, value: string) {
      self.attrs[name] = value;
    },
  };
  return self as unknown as Node;
}

let pane: Node;

import { setLang } from "../../i18n/runtime";
import { planReady, planStatus } from "../../stores/stream";
import { openPlan } from "./planChip";
import { hasPlanDocument, installPlanDoc, planDocTab, PLAN_PANE, renderPlanDocument } from "./planDoc";

function all(root: Node): Node[] {
  return [root, ...root.children.flatMap(all)];
}

const plan = (status: string, extra: Record<string, unknown> = {}) => ({
  plan_id: "plan-1",
  title: "FDR under dependence",
  rationale: "Compare three corrections.",
  status,
  scope_and_risks: "MC SE ~0.002 at 500 replicates.",
  steps: [
    { id: "s1", title: "Simulate", status: "completed", result: "1500 rows" },
    { id: "s2", title: "Correct", status: "in_progress" },
  ],
  ...extra,
});

beforeEach(async () => {
  await setLang("en");
  pane = node("div");
  vi.stubGlobal("document", {
    getElementById: (id: string) => (id === "dock-plan" ? pane : null),
    createElement: (tag: string) => node(tag),
    querySelectorAll: () => [],
    documentElement: { lang: "en", setAttribute: () => {} },
  });
  dock.active = [];
  planReady.value = null;
  planStatus.value = null;
  installPlanDoc();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the plan document tab (G-62)", () => {
  it("is registered on the dock and shows only for an approved plan", () => {
    expect(dock.panes.map((p) => p.id)).toEqual([PLAN_PANE]);
    expect(hasPlanDocument()).toBe(false);
    planReady.value = plan("draft");
    planStatus.value = "draft";
    expect(hasPlanDocument()).toBe(false);
    planStatus.value = "executing";
    expect(hasPlanDocument()).toBe(true);
    const tab = planDocTab() as unknown as Node;
    expect(tab.textContent).toContain("Plan");
    expect(tab.dataset.dockTab).toBe(PLAN_PANE);
    planStatus.value = "discarded";
    expect(hasPlanDocument()).toBe(false);
  });

  it("renders the plan as a document: steps with results, and its scope", () => {
    planReady.value = plan("executing");
    planStatus.value = "executing";
    renderPlanDocument();
    const nodes = all(pane);
    const classes = (cls: string) => nodes.filter((n) => n.className.split(" ").includes(cls));
    expect(classes("plan-doc")).toHaveLength(1);
    expect(classes("pc-title")[0]!.textContent).toBe("FDR under dependence");
    expect(classes("pc-step").map((row) => row.dataset.stepId)).toEqual(["s1", "s2"]);
    expect(classes("pc-step-r")[0]!.textContent).toBe("1500 rows");
    expect(classes("pc-scope-t").map((n) => n.textContent)).toContain("MC SE ~0.002 at 500 replicates.");
  });

  it("opens on approval and from the chip; a draft opens on its card", () => {
    planReady.value = plan("draft");
    planStatus.value = "draft";
    openPlan();
    expect(dock.active).toEqual([]);

    // Approving opens the tab before the status moves.
    openPlan({ approved: true });
    expect(dock.active).toEqual([PLAN_PANE]);
    expect(hasPlanDocument()).toBe(true);
    expect(all(pane).some((n) => n.className === "plan-doc")).toBe(true);

    planStatus.value = "executing";
    openPlan();
    expect(dock.active).toEqual([PLAN_PANE, PLAN_PANE]);
  });

  it("says so when the session has no plan", () => {
    renderPlanDocument();
    expect(pane.textContent).toBe("No plan in this session yet.");
  });
});
