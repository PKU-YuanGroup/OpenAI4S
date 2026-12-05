/**
 * R1-UIC-11: the seeded plan session ran its approved plan; the execution
 * turn ended normally without the agent marking either step, and the server
 * keeps such a plan `completed` (`PlanService._status_after_turn` maps only
 * an `in_progress` step to `paused`). The card read "PLAN COMPLETE" over
 * "Plan execution complete (0/2)" and the header chip "Plan · done (0/2)".
 * It now says the run ended with steps not marked done; a plan whose steps
 * are all settled still reads complete.
 */
import { afterEach, describe, expect, it } from "vitest";

import { t } from "../../i18n";
import { setLang } from "../../i18n/runtime";
import { planCardLabels, planT } from "./plan";
import { planChipLabel } from "./planChip";

const steps = (...statuses: string[]) => statuses.map((status, i) => ({ id: `s${i + 1}`, status }));

afterEach(async () => {
  await setLang("en");
});

describe("a completed plan with steps never marked (R1-UIC-11)", () => {
  it("is not shown as complete on the card", async () => {
    await setLang("en");
    const labels = planCardLabels(steps("pending", "pending"), "completed");
    expect(labels.eyebrow).toBe(planT("plan.eyebrow.unconfirmed"));
    expect(labels.eyebrow).not.toBe(t("plan.eyebrow.completed"));
    expect(labels.status).toBe("Execution ended (0/2); 2 step(s) not marked done");
    expect(labels.statusCls).toBe("unconfirmed");
    const some = planCardLabels(steps("completed", "pending", "skipped"), "completed");
    expect(some.status).toBe("Execution ended (1/3); 1 step(s) not marked done");
    await setLang("zh");
    expect(planCardLabels(steps("pending", "pending"), "completed").status).toBe(
      "执行已结束（0/2），2 个步骤没有标记为完成",
    );
  });

  it("is not called done in the header chip", async () => {
    await setLang("en");
    expect(planChipLabel({ steps: steps("pending", "pending") }, "completed")?.long).toBe("Plan · ended (0/2)");
    await setLang("zh");
    expect(planChipLabel({ steps: steps("pending", "pending") }, "completed")?.long).toBe("计划 · 已结束（0/2）");
  });

  it("a plan with every step settled still reads complete", async () => {
    await setLang("en");
    const labels = planCardLabels(steps("completed", "skipped"), "completed");
    expect(labels.eyebrow).toBe(t("plan.eyebrow.completed"));
    expect(labels.status).toBe(t("plan.status.completed", 1, 2));
    expect(planChipLabel({ steps: steps("completed", "failed") }, "completed")?.long).toBe("Plan · done (1/2)");
  });
});
