import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import {
  processDuration,
  processSpan,
  processSummary,
  processSummaryText,
  type ProcessItem,
} from "./turnProcess";

const card = (
  kind = "cell",
  extra: Partial<Extract<ProcessItem, { type: "card" }>> = {},
): ProcessItem => ({ type: "card", kind, status: "done", counted: true, trail: false, keep: false, ...extra });
const prose: ProcessItem = { type: "prose" };
const progress: ProcessItem = { type: "progress" };
const empty: ProcessItem = { type: "empty" };
const chrome: ProcessItem = { type: "chrome" };
const review = card("review", { counted: false, trail: true });

afterEach(async () => {
  await setLang("en");
});

describe("processSpan (G-54 follow-up)", () => {
  it("puts everything before the final answer in the process, prose between the cards included", () => {
    // What a real turn looks like: a short sentence before almost every card.
    const items = [prose, card(), prose, card("read"), progress, card(), prose, card("search"), prose, chrome];
    expect(processSpan(items)).toEqual({ answer: 8, end: 8 });
  });

  it("finds the answer before a trailing review card and the action row", () => {
    expect(processSpan([prose, card(), prose, empty, review, chrome, chrome])).toEqual({ answer: 2, end: 2 });
  });

  it("has no answer when the turn ended on a card or a progress line, and never takes what follows the last card", () => {
    expect(processSpan([prose, card(), chrome])).toEqual({ answer: null, end: 2 });
    expect(processSpan([card(), progress, chrome])).toEqual({ answer: null, end: 1 });
    // The live tail a running turn is writing into is not part of the process.
    expect(processSpan([prose, card(), empty])).toEqual({ answer: null, end: 2 });
  });
});

describe("processSummary (G-54 follow-up)", () => {
  const cards = [
    { kind: "cell", status: "done" as const },
    { kind: "cell", status: "failed" as const },
    { kind: "read", status: "done" as const },
    { kind: "cell", status: "done" as const },
  ];

  it("says how many steps, of what kind, what failed and how long it took", () => {
    expect(processSummaryText(processSummary(cards, { done: true, ms: 13 * 60_000 }))).toBe(
      "Worked through 4 steps: ran 3 cells, looked at 1 file · 1 failed · 13 min",
    );
  });

  it("says the turn is still working while it runs, and gives no time", () => {
    expect(processSummaryText(processSummary(cards.slice(0, 1), { done: false, ms: 5000 }))).toBe(
      "Working · 1 step so far: ran 1 cell",
    );
  });

  it("leaves out a duration it does not know or that is under a second", () => {
    expect(processSummary(cards, { done: true }).time).toBe("");
    expect(processSummary(cards, { done: true, ms: 400 }).time).toBe("");
  });

  it("is in the UI language", async () => {
    await setLang("zh");
    expect(processSummaryText(processSummary(cards, { done: true, ms: 65 * 60_000 }))).toBe(
      "处理过程共 4 步：运行了 3 个单元、查看 1 个文件 · 1 步失败 · 1 小时 5 分钟",
    );
    expect(processDuration(45_000)).toBe("45 秒");
  });

  it("words a duration in seconds, minutes, or hours and minutes", () => {
    expect(processDuration(45_000)).toBe("45 s");
    expect(processDuration(13 * 60_000 + 10_000)).toBe("13 min");
    expect(processDuration(65 * 60_000)).toBe("1 h 5 min");
  });
});
