/**
 * H-87: a Running card's second line says what the session is doing now --
 * its current step, or what it waits for -- instead of a fixed "active now".
 */
import { afterEach, describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { currentStepText, runActivityT, runCardActivity } from "./run-activity";

const before = LANG;
afterEach(async () => {
  await setLang(before);
});

describe("a Running card's activity line", () => {
  it("is the running step in the UI language", async () => {
    await setLang("en");
    expect(runCardActivity({ running: true, current_step: { kind: "step", title: "Installing pydeseq2" } })).toBe(
      "Installing pydeseq2",
    );
    await setLang("zh");
    expect(runCardActivity({ running: true, current_step: { kind: "step", title: "Installing pydeseq2" } })).toBe(
      "安装 pydeseq2",
    );
  });

  it("names a running Cell by its own title, or by its number when it has none", async () => {
    await setLang("en");
    expect(currentStepText({ current_step: { kind: "cell", title: "QC of the counts" } })).toBe(
      "Running cell: QC of the counts",
    );
    expect(currentStepText({ current_step: { kind: "cell", title: "Running analysis · cell 3" } })).toBe(
      "Running analysis · cell 3",
    );
    await setLang("zh");
    expect(currentStepText({ current_step: { kind: "cell", title: "Running analysis · cell 3" } })).toBe(
      "正在分析 · 单元 3",
    );
  });

  it("says the model is choosing its next step when nothing is running yet", async () => {
    await setLang("en");
    expect(runCardActivity({ running: true })).toBe(runActivityT("thinking"));
    expect(runCardActivity({ running: true, current_step: null })).toBe(runActivityT("thinking"));
    expect(runCardActivity({ running: true, current_step: { kind: "step", title: "   " } })).toBe(
      runActivityT("thinking"),
    );
  });

  it("says what a waiting session waits for", async () => {
    await setLang("en");
    expect(
      runCardActivity({
        running: true,
        awaiting_approval: true,
        current_step: { kind: "step", title: "Installing pydeseq2" },
      }),
    ).toBe("Waiting for your approval: Installing pydeseq2");
    expect(runCardActivity({ running: true, awaiting_approval: true })).toBe("Waiting for your approval");
    expect(
      runCardActivity({
        running: true,
        awaiting_answer: true,
        current_step: { kind: "step", title: "Asking you 1 question" },
      }),
    ).toBe("Waiting for your answer to its question");
    await setLang("zh");
    expect(runCardActivity({ running: true, awaiting_answer: true })).toBe("等你回答它的问题");
  });

  it("never says the fixed 'active now'", async () => {
    await setLang("en");
    for (const row of [{ running: true }, { running: true, current_step: { kind: "step", title: "Searching the web" } }]) {
      expect(runCardActivity(row).toLowerCase()).not.toContain("active now");
    }
  });
});
