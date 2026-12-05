/**
 * R1-UIC-20: the plan card's confidence badge took the stored word as it was,
 * so a Chinese page read "high 置信度". The server stores `high|medium|low`
 * (`server/plans.py` asks for them and turns a number into one); those are
 * now worded in the page's language. Any other stored word keeps its text.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { planHead } from "./plan";

type FakeNode = {
  tag: string;
  className: string;
  textContent: string;
  children: FakeNode[];
  appendChild: (c: FakeNode) => FakeNode;
};

function fake(tag: string): FakeNode {
  const node: FakeNode = {
    tag,
    className: "",
    textContent: "",
    children: [],
    appendChild(child) {
      node.children.push(child);
      return child;
    },
  };
  return node;
}

async function badge(lang: "en" | "zh", confidence: unknown): Promise<{ cls: string; text: string } | null> {
  await setLang(lang);
  vi.stubGlobal("document", { createElement: (tag: string) => fake(tag), querySelectorAll: () => [] });
  const head = planHead({ title: "Plan", confidence }, "PLAN") as unknown as FakeNode;
  const conf = head.children.find((c) => c.className.split(/\s+/).includes("pc-conf"));
  return conf ? { cls: conf.className, text: conf.children.map((c) => c.textContent).join("") } : null;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the plan card's confidence badge (R1-UIC-20)", () => {
  it("words the stored levels in Chinese on a Chinese page", async () => {
    expect(await badge("zh", "high")).toEqual({ cls: "pc-conf high", text: "高置信度" });
    expect(await badge("zh", "medium")).toEqual({ cls: "pc-conf medium", text: "中等置信度" });
    expect(await badge("zh", "low")).toEqual({ cls: "pc-conf low", text: "低置信度" });
    // The model's own spelling of a known level is still that level.
    expect((await badge("zh", " High "))?.text).toBe("高置信度");
    // A number (or a number stored as text) gets its level's words.
    expect((await badge("zh", 0.9))?.text).toBe("高置信度");
    expect((await badge("zh", "0.2"))?.text).toBe("低置信度");
  });

  it("keeps the English badge as it read before", async () => {
    expect(await badge("en", "high")).toEqual({ cls: "pc-conf high", text: "high confidence" });
    expect((await badge("en", "low"))?.text).toBe("low confidence");
    expect((await badge("en", 0.5))?.text).toBe("medium confidence");
  });

  it("keeps an unknown stored word as it is, and draws no badge without one", async () => {
    expect((await badge("zh", "moderate"))?.text).toBe("moderate 置信度");
    expect((await badge("en", "moderate"))?.text).toBe("moderate confidence");
    expect(await badge("zh", "")).toBeNull();
    expect(await badge("zh", undefined)).toBeNull();
  });
});
