import { afterEach, describe, expect, it, vi } from "vitest";

// R1-UIC-10: Settings -> Usage named what the tokens were spent on in words
// the rest of the Chinese UI does not use: 代理对话 / 子代理 where the app says
// 智能体 / 子智能体, 复核 where the review is 审阅, 记忆提取 for 自动记忆, 旁路提问
// for 顺带一问, 上下文摘要 for what the context panel calls 压缩. Each label is
// now checked against the word its own feature shows.

vi.mock("../customize/api", () => ({ api: vi.fn(), apiErrorText: String }));

import { purposeLabel } from "../../components/customize/UsageTab";
import { setLang } from "../../i18n/runtime";
import { memoryPageT } from "../customize/memory";
import { composerT } from "../send/copy";
import { delegationCopy } from "../send/delegationCard";
import { reviewT } from "../send/review-copy";
import { stepSummaryText } from "../send/step-title";
import { timelineT } from "../timeline/copy";
import { usageT } from "./copy";

const PURPOSES = [
  "agent",
  "delegation",
  "review",
  "review_recheck",
  "review_followup",
  "memory",
  "title",
  "side_question",
  "compaction",
  "screening",
  "kernel_llm",
  "continuation",
  "reproduction",
  "other",
  "unattributed",
];

afterEach(async () => {
  await setLang("en");
});

describe("Chinese usage purposes use the app's own words (R1-UIC-10)", () => {
  it("names each feature as that feature names itself", async () => {
    await setLang("zh");
    expect(purposeLabel("delegation")).toBe(delegationCopy("unnamed", "").trim());
    expect(purposeLabel("agent")).toContain("智能体");
    expect(reviewT("review.menuLabel")).toContain(purposeLabel("review"));
    expect(purposeLabel("review_recheck")).toContain(purposeLabel("review"));
    expect(purposeLabel("review_recheck")).toContain(stepSummaryText("Re-check: 2 findings closed").split("：")[0]!);
    expect(purposeLabel("review_followup")).toContain(purposeLabel("review"));
    expect(purposeLabel("memory")).toBe(memoryPageT("memory.auto.name"));
    expect(purposeLabel("side_question")).toBe(composerT("composer2.sideHead").split(" · ")[0]);
    expect(purposeLabel("compaction")).toContain(timelineT("context.compaction"));
  });

  it("mixes in none of the other words, in the labels or the lines around them", async () => {
    await setLang("zh");
    const shown = [...PURPOSES.map(purposeLabel), usageT("usage.purposeNote"), usageT("usage.sub")];
    for (const text of shown) {
      for (const word of ["代理", "复核", "旁路", "记忆提取", "摘要", "筛查"]) expect(text).not.toContain(word);
    }
    // Every purpose has a Chinese word of its own.
    for (const purpose of PURPOSES) expect(purposeLabel(purpose)).not.toMatch(/[A-Za-z]{3,}/);
  });
});
