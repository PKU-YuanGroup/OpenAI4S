import { afterEach, describe, expect, it, vi } from "vitest";

import { isSkillSuggestion, setSkillSaver, showSkillSuggestion, skillSuggestionChip } from "./skillSuggestion";

type Fake = {
  tagName: string;
  className: string;
  textContent: string;
  title: string;
  dataset: Record<string, string>;
  attrs: Record<string, string>;
  children: Fake[];
  onclick: (() => void) | null;
  appendChild(node: Fake): Fake;
  setAttribute(name: string, value: string): void;
  querySelector(selector: string): Fake | null;
};

function fake(tag: string): Fake {
  const self: Fake = {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    title: "",
    dataset: {},
    attrs: {},
    children: [],
    onclick: null,
    appendChild(node) {
      self.children.push(node);
      return node;
    },
    setAttribute(name, value) {
      self.attrs[name] = value;
    },
    querySelector(selector) {
      const cls = selector.replace(/^\./, "");
      const walk = (n: Fake): Fake | null =>
        n.className.split(" ").includes(cls) ? n : n.children.map(walk).find(Boolean) || null;
      return self.children.map(walk).find(Boolean) || null;
    },
  };
  return self;
}

afterEach(() => {
  vi.unstubAllGlobals();
  setSkillSaver(null);
});

describe("G-107 Save as a skill suggestion", () => {
  it("only a server suggestion makes a chip", () => {
    expect(isSkillSuggestion({ reason: "model" })).toBe(true);
    expect(isSkillSuggestion({ reason: "repeatable", cells: 4 })).toBe(true);
    expect(isSkillSuggestion({ reason: "anything" })).toBe(false);
    expect(isSkillSuggestion(null)).toBe(false);
  });

  it("the chip opens the Save as skill flow and saves nothing itself", () => {
    vi.stubGlobal("document", { createElement: (tag: string) => fake(tag) });
    const opened = vi.fn();
    setSkillSaver(opened);
    const chip = skillSuggestionChip({ reason: "model" }) as unknown as Fake;
    const button = chip.children[1]!;
    expect(button.tagName).toBe("BUTTON");
    expect(button.attrs.type).toBe("button");
    expect(button.dataset.action).toBe("save-as-skill-suggestion");
    expect(opened).not.toHaveBeenCalled();
    button.onclick!();
    expect(opened).toHaveBeenCalledTimes(1);
  });

  it("live, it goes under the newest answer once", () => {
    vi.stubGlobal("document", { createElement: (tag: string) => fake(tag) });
    const older = fake("div");
    const newest = fake("div");
    const host = { querySelectorAll: () => [older, newest] as unknown as ArrayLike<Element> };
    expect(showSkillSuggestion({ reason: "repeatable" }, host)).toBe(true);
    expect(newest.querySelector(".skill-suggestion")).not.toBeNull();
    expect(older.children).toHaveLength(0);
    expect(showSkillSuggestion({ reason: "repeatable" }, host)).toBe(false);
    expect(newest.children).toHaveLength(1);
  });
});
