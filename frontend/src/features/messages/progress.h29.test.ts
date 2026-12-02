/**
 * H-29: a failed cell's row states the fact only. A row stored before the
 * server stopped promising a retry is said again without the promise.
 */
import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { isProgressLine, PROGRESS_COPY, resayProgress } from "./progress";

const ERROR = "`ZeroDivisionError: division by zero`";
const PROMISE = /try again|correct it|retry|重试|修正/;

afterEach(async () => {
  await setLang("en");
});

describe("a failed cell's row (H-29)", () => {
  it("promises nothing in either language", () => {
    expect(PROGRESS_COPY.en.failed).toBe("This cell failed: `{0}`.");
    expect(PROGRESS_COPY.zh.failed).toBe("这个单元运行出错：`{0}`。");
    expect(PROGRESS_COPY.en.failed).not.toMatch(PROMISE);
    expect(PROGRESS_COPY.zh.failed).not.toMatch(PROMISE);
  });

  it("says a row stored with the old promise again without it, in the UI language", async () => {
    const oldEn = `This cell failed: ${ERROR}. The agent will correct it from this error and try again.`;
    const oldZh = `这个单元运行出错：${ERROR}。智能体会根据这条报错修正后重试。`;
    expect(isProgressLine(oldEn)).toBe(true);
    expect(resayProgress(oldEn, "en")).toBe(`This cell failed: ${ERROR}.`);
    expect(resayProgress(oldZh, "en")).toBe(`This cell failed: ${ERROR}.`);
    await setLang("zh");
    expect(resayProgress(oldEn)).toBe(`这个单元运行出错：${ERROR}。`);
  });

  it("recognises the new row and keeps the error text", () => {
    const row = `This cell failed: ${ERROR}.`;
    expect(isProgressLine(row)).toBe(true);
    expect(resayProgress(row, "zh")).toBe(`这个单元运行出错：${ERROR}。`);
  });
});
