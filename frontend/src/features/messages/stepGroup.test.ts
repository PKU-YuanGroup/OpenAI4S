import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { MIN_GROUP, groupSpans, groupSummary, groupSummaryText, type TurnItem } from "./stepGroup";

const card = (
  kind = "cell",
  status: "running" | "failed" | "declined" | "done" = "done",
): Extract<TurnItem, { type: "card" }> => ({
  type: "card",
  kind,
  status,
});
const empty: TurnItem = { type: "empty" };
const progress: TurnItem = { type: "progress" };
const other: TurnItem = { type: "other" };

afterEach(async () => {
  await setLang("en");
});

describe("groupSpans (G-54)", () => {
  it("groups three or more cards in a row, across empty and progress-only prose", () => {
    expect(MIN_GROUP).toBe(3);
    expect(groupSpans([card(), empty, card(), progress, card()])).toEqual([{ start: 0, end: 4, cards: [0, 2, 4] }]);
  });

  it("leaves two cards in a row alone, and the model's words end a run", () => {
    expect(groupSpans([card(), empty, card()])).toEqual([]);
    expect(groupSpans([card(), card(), other, card(), card()])).toEqual([]);
    expect(groupSpans([card(), card(), card(), other, card(), card(), card(), card()])).toEqual([
      { start: 0, end: 2, cards: [0, 1, 2] },
      { start: 4, end: 7, cards: [4, 5, 6, 7] },
    ]);
  });

  it("takes the first card's own narration before it, never what comes after the last card", () => {
    expect(groupSpans([other, progress, empty, card(), progress, card(), progress, card(), progress, empty])).toEqual([
      { start: 1, end: 7, cards: [3, 5, 7] },
    ]);
    // The model's words before the first card are not taken.
    expect(groupSpans([other, card(), card(), card()])).toEqual([{ start: 1, end: 3, cards: [1, 2, 3] }]);
  });
});

describe("groupSummary (G-54)", () => {
  it("counts by kind, most first, and calls out what failed and what was declined", () => {
    const summary = groupSummary([
      card("cell"),
      card("cell", "failed"),
      card("search"),
      card("cell"),
      card("read", "declined"),
      card("files"),
    ]);
    expect(groupSummaryText(summary)).toBe("Ran 3 cells, looked at 2 files, searched once · 6 steps · 1 failed · 1 declined");
    expect(summary.failed).toBe("1 failed");
  });

  it("names three kinds at most and counts the rest as other steps", () => {
    const text = groupSummaryText(
      groupSummary([card("cell"), card("search"), card("fetch"), card("write"), card("env"), card("fold")]),
    );
    expect(text).toBe("Ran 1 cell, searched once, read 1 source, 3 other steps · 6 steps");
  });

  it("is in the UI language", async () => {
    await setLang("zh");
    expect(groupSummaryText(groupSummary([card("cell"), card("cell"), card("skill"), card("cell", "failed")]))).toBe(
      "运行了 3 个单元、加载 1 个技能 · 共 4 步 · 1 步失败",
    );
  });
});
