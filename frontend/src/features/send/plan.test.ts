/**
 * The terminal plan card. It read "PLAN COMPLETE" and "Plan execution complete
 * (1/2)" next to a step still drawn with the pulsing in-progress glyph: the row
 * said status completed with s2 in_progress, and the card rendered both halves
 * as stored. The server no longer writes that pair, but rows written before it
 * did still carry it, so the card must not pair a completion claim with live
 * work that nothing is running.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type FakeNode = {
  tag: string;
  className: string;
  textContent: string;
  title: string;
  innerHTML: string;
  dataset: Record<string, string>;
  children: FakeNode[];
  appendChild: (child: FakeNode) => FakeNode;
  remove: () => void;
  firstChild: FakeNode | null;
};

const fake = vi.hoisted(() => {
  const make = (tag: string, className?: string | null, text?: string | null) => {
    const node: Record<string, unknown> = {
      tag,
      className: className || "",
      textContent: text != null ? text : "",
      title: "",
      innerHTML: "",
      dataset: {},
      children: [] as unknown[],
      firstChild: null,
      remove() {},
      querySelectorAll: () => [],
    };
    node.appendChild = (child: unknown) => {
      (node.children as unknown[]).push(child);
      return child;
    };
    return node;
  };
  return { make, host: make("div", "messages"), live: { card: null as { remove: () => void } | null } };
});

vi.mock("../messages/dom", () => ({
  el: fake.make,
  $: (selector: string) =>
    selector === "#messages" ? fake.host : selector === "#plan-card-live" ? fake.live.card : null,
  messagesHost: () => fake.host,
}));
vi.mock("../messages/scroll", () => ({ down: () => {} }));

import { t } from "../../i18n/runtime";
import { _openGen, currentId } from "../../stores/session";
import { planPending, planPendingTurn, planReady, planStatus, running } from "../../stores/stream";
import { discardPlan, renderPlanCard, updatePlanProgress } from "./plan";
import { noteForStop, takeStopCarry, turnDone } from "./turn";

function walk(node: FakeNode, found: FakeNode[] = []): FakeNode[] {
  found.push(node);
  for (const child of node.children || []) walk(child, found);
  return found;
}

function lastCard(): FakeNode {
  const host = fake.host as unknown as FakeNode;
  const card = host.children[host.children.length - 1];
  if (!card) throw new Error("renderPlanCard appended no card");
  return card;
}

function byClass(card: FakeNode, cls: string): FakeNode[] {
  return walk(card).filter((node) => node.className.split(" ").includes(cls));
}

function one(card: FakeNode, cls: string): FakeNode {
  const [node] = byClass(card, cls);
  if (!node) throw new Error(`no .${cls} on the card`);
  return node;
}

function plan(statuses: string[]) {
  return {
    title: "Mean and standard deviation",
    steps: statuses.map((status, index) => ({
      id: `s${index + 1}`,
      title: `step ${index + 1}`,
      status,
    })),
  };
}

describe("terminal plan card", () => {
  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    currentId.value = "f-plan";
  });

  it("does not show a completed plan with a step in progress as complete", () => {
    renderPlanCard(plan(["completed", "in_progress"]), "completed");
    const card = lastCard();

    const eyebrow = one(card, "pc-eyebrow");
    expect(eyebrow.textContent).not.toBe(t("plan.eyebrow.completed"));
    const status = one(card, "pc-status");
    expect(status.textContent).not.toBe(t("plan.status.completed", 1, 2));
    expect(status.className).not.toContain("completed");
    expect(status.textContent).toContain("1/2");

    const rows = byClass(card, "pc-step");
    expect(rows.map((row) => row.className)).toEqual([
      "pc-step completed",
      "pc-step unconfirmed",
    ]);
    expect(rows[1]?.title).not.toBe("");
  });

  it("keeps the live glyph while the plan is executing", () => {
    renderPlanCard(plan(["completed", "in_progress"]), "executing");
    const rows = byClass(lastCard(), "pc-step");
    expect(rows.map((row) => row.className)).toEqual([
      "pc-step completed",
      "pc-step in_progress",
    ]);
  });

  it("still reads complete when every step settled", () => {
    renderPlanCard(plan(["completed", "completed"]), "completed");
    const card = lastCard();
    expect(one(card, "pc-eyebrow").textContent).toBe(t("plan.eyebrow.completed"));
    expect(one(card, "pc-status").textContent).toBe(t("plan.status.completed", 2, 2));
  });
});

describe("revising a draft plan", () => {
  type ReviseBox = FakeNode & { value: string; onkeydown: (e: Record<string, unknown>) => void };

  function enter(box: ReviseBox): void {
    box.onkeydown({ key: "Enter", shiftKey: false, isComposing: false, keyCode: 13, preventDefault() {} });
  }

  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    currentId.value = "f-plan";
    running.value = false;
  });

  it("keeps the change request when the revision is not dispatched", async () => {
    renderPlanCard(plan(["pending"]), "draft");
    const box = one(lastCard(), "pc-revise-input") as ReviseBox;
    // Another turn is running: dispatchPlanTurn refuses without a request.
    running.value = true;
    box.value = "use a log scale";
    enter(box);
    for (let i = 0; i < 10; i++) await Promise.resolve();
    expect(box.value).toBe("use a log scale");
  });
});

describe("discarding a plan", () => {
  afterEach(() => {
    fake.live.card = null;
    vi.unstubAllGlobals();
  });

  it("an answer that lands after the user opened another session leaves that session's plan alone", async () => {
    let answer: () => void = () => {};
    vi.stubGlobal(
      "fetch",
      () =>
        new Promise((resolve) => {
          answer = () => resolve({ ok: true, status: 200, text: () => Promise.resolve("{}") });
        }),
    );
    currentId.value = "f-a";
    const discarding = discardPlan();
    // Session B opens with its own live plan card.
    currentId.value = "f-b";
    _openGen.value += 1;
    const planOfB = plan(["pending"]);
    planReady.value = planOfB;
    planStatus.value = "draft";
    let removed = false;
    fake.live.card = { remove: () => void (removed = true) };
    answer();
    await discarding;
    expect(removed).toBe(false);
    expect(planReady.value).toBe(planOfB);
    expect(planStatus.value).toBe("draft");
  });

  it("still clears the plan it discarded", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve("{}") }),
    );
    currentId.value = "f-a";
    planReady.value = plan(["pending"]);
    planStatus.value = "draft";
    let removed = false;
    fake.live.card = { remove: () => void (removed = true) };
    await discardPlan();
    expect(removed).toBe(true);
    expect(planReady.value).toBeNull();
    expect(planStatus.value).toBe("discarded");
  });
});

describe("the approval card after a plan-mode turn without a structured plan", () => {
  function approvalCards(): FakeNode[] {
    return (fake.host as unknown as FakeNode).children.filter((node) => node.className === "plan-card");
  }

  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    // No session: turnDone's artifact and execution-log reloads stay idle.
    currentId.value = null;
    planReady.value = null;
  });

  it.each(["cancelled", "blocked_by_guardian", "failed"])(
    "a %s plan turn offers nothing to approve and leaves nothing for the next turn",
    (status) => {
      planPending.value = true;
      turnDone(status);
      expect(approvalCards()).toHaveLength(0);
      expect(planPending.value).toBe(false);
      // The next, ordinary turn finishes.
      turnDone("completed");
      expect(approvalCards()).toHaveLength(0);
    },
  );

  it("a plan turn that finished offers it", () => {
    planPending.value = true;
    turnDone("completed");
    expect(approvalCards()).toHaveLength(1);
    expect(planPending.value).toBe(false);
  });

  it("a plan send queued behind a running turn waits for its own turn's end", () => {
    planPending.value = true;
    planPendingTurn.value = { queued: true, executionId: "exec-plan" };
    turnDone("completed", { execution_id: "exec-ahead" });
    expect(approvalCards()).toHaveLength(0);
    expect(planPending.value).toBe(true);
    turnDone("completed", { execution_id: "exec-plan" });
    expect(approvalCards()).toHaveLength(1);
    expect(planPending.value).toBe(false);
    expect(planPendingTurn.value).toBeNull();
  });

  it("a queued plan send the server has not named yet is not ended by the turn ahead", () => {
    planPending.value = true;
    planPendingTurn.value = { queued: true, executionId: null };
    turnDone("completed", { execution_id: "exec-ahead" });
    expect(approvalCards()).toHaveLength(0);
    expect(planPending.value).toBe(true);
  });

  it("a named plan turn is not ended by an end that names no execution (a REPL cell)", () => {
    planPending.value = true;
    planPendingTurn.value = { queued: false, executionId: "exec-plan" };
    turnDone("completed", {});
    expect(approvalCards()).toHaveLength(0);
    expect(planPending.value).toBe(true);
  });
});

describe("what a Stop said outlives the turn's teardown", () => {
  it("keeps the stop note through turnDone and carries the background part to the next queued turn", async () => {
    const chrome = await import("../sessions/chrome");
    const spy = vi.spyOn(chrome, "hint").mockImplementation(() => {});
    const full = "已停止，并停止了本回合启动的 1 个后台任务；排队的 1 条消息会接着运行";
    const carry = "已停止，并停止了本回合启动的 1 个后台任务";
    try {
      running.value = true;
      noteForStop(full, carry);
      turnDone("cancelled", { execution_id: "exec-stopped" });
      expect(spy).toHaveBeenCalledWith(full, false);
      expect(takeStopCarry()).toBe(carry);
      expect(takeStopCarry()).toBe("");
      // A turn that ended before the Stop's answer arrived carries it at once.
      running.value = false;
      noteForStop(full, carry);
      expect(takeStopCarry()).toBe(carry);
      // An ordinary end says nothing it was not told.
      running.value = true;
      turnDone("completed", { execution_id: "exec-next" });
      expect(spy).toHaveBeenLastCalledWith("", false);
    } finally {
      spy.mockRestore();
    }
  });
});

describe("a step's one-line result (G-63)", () => {
  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    currentId.value = "f-plan";
  });

  it("is shown under the step it belongs to", () => {
    const p = plan(["completed", "in_progress"]);
    (p.steps[0] as Record<string, unknown>).result = "Rejection sets match statsmodels; r = 0.0001/0.4999";
    renderPlanCard(p, "executing");
    const lines = byClass(lastCard(), "pc-step-r");
    expect(lines.map((line) => line.textContent)).toEqual([
      "Rejection sets match statsmodels; r = 0.0001/0.4999",
    ]);
  });

  it("a live progress event records the result on the plan", () => {
    renderPlanCard(plan(["in_progress", "pending"]), "executing");
    updatePlanProgress({ step_id: "s1", status: "completed", result: "FDR 0.049" });
    const ready = planReady.value as { steps: Array<{ status?: string; result?: string }> };
    expect(ready.steps[0]).toMatchObject({ status: "completed", result: "FDR 0.049" });
  });
});

describe("the plan's scope and risks (G-66)", () => {
  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    currentId.value = "f-plan";
  });

  it("is a section under the steps, and absent when the plan has none", () => {
    const p = { ...plan(["pending", "pending"]), scope_and_risks: "MC SE ~0.002 at 500 replicates." };
    renderPlanCard(p, "draft");
    const section = one(lastCard(), "pc-scope");
    expect(one(section, "pc-scope-h").textContent).toBe("Scope and risks");
    expect(one(section, "pc-scope-t").textContent).toBe("MC SE ~0.002 at 500 replicates.");
    const card = lastCard();
    const order = card.children.map((child) => child.className.split(" ")[0]);
    expect(order.indexOf("pc-scope")).toBe(order.indexOf("pc-steps") + 1);

    renderPlanCard(plan(["pending"]), "draft");
    expect(byClass(lastCard(), "pc-scope")).toHaveLength(0);
  });
});

describe("steps that run in parallel (G-65)", () => {
  beforeEach(() => {
    (fake.host as unknown as FakeNode).children = [];
    currentId.value = "f-plan";
  });

  it("sit side by side in a box that says how many agents run them", () => {
    const p = plan(["completed", "in_progress", "in_progress", "pending", "pending"]);
    const groups = [undefined, "g1", "g1", "g1", undefined];
    p.steps.forEach((step, index) => {
      if (groups[index]) (step as Record<string, unknown>).parallel_group = groups[index];
    });
    renderPlanCard(p, "executing");
    const card = lastCard();
    const boxes = byClass(card, "pc-par");
    expect(boxes).toHaveLength(1);
    expect(one(boxes[0]!, "pc-par-h").textContent).toBe("Runs in parallel · 3 agents");
    expect(byClass(boxes[0]!, "pc-step").map((row) => row.dataset.stepId)).toEqual(["s2", "s3", "s4"]);
    // Every step is still a row, in plan order.
    expect(byClass(card, "pc-step").map((row) => row.dataset.stepId)).toEqual(["s1", "s2", "s3", "s4", "s5"]);
  });
});
