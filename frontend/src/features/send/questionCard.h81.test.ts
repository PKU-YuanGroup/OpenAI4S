/**
 * H-81: at 1440x900 the question card was taller than the window and "Next"
 * had to be scrolled to. An option's details are now folded (one line of
 * description; pros and cons open for the chosen option or with "Show
 * details"), the question and its options scroll inside a body whose height
 * the viewport bounds, and the Back / Skip / Next row sits outside it.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../sessions/api", () => ({ api: async () => ({}), apiErrorText: (e: unknown) => String(e) }));
vi.mock("../sessions/chrome", () => ({ hint: () => {} }));
vi.mock("../messages/scroll", () => ({ down: () => {} }));
vi.mock("../messages/stream", () => ({ ensure: () => null, placeInLiveStream: () => {} }));

import { setLang } from "../../i18n/runtime";
import { approvalCopy } from "../messages/approval";
import { questionForm, readQuestions } from "./questionCard";

type Node = {
  tag: string;
  classes: Set<string>;
  children: Node[];
  attrs: Record<string, string>;
  text: string;
  scrollTop: number;
  onclick: (() => void) | null;
  textContent: string;
};

function node(tag: string): Node {
  const self = {
    tag,
    classes: new Set<string>(),
    children: [] as Node[],
    attrs: {} as Record<string, string>,
    text: "",
    scrollTop: 0,
    value: "",
    placeholder: "",
    rows: 0,
    onclick: null,
    oninput: null,
    focus() {},
    set className(value: string) {
      self.classes = new Set(value.split(" ").filter(Boolean));
    },
    get textContent(): string {
      return self.children.length ? self.children.map((c) => c.textContent).join(" ") : self.text;
    },
    set textContent(value: string) {
      self.children = [];
      self.text = value;
    },
    set innerHTML(_v: string) {
      self.children = [];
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

const all = (root: Node): Node[] => [root, ...root.children.flatMap(all)];
const byClass = (root: Node, cls: string): Node[] => all(root).filter((n) => n.classes.has(cls));
const one = (root: Node, cls: string): Node => byClass(root, cls)[0]!;

const QUESTIONS = readQuestions([
  {
    id: "q1",
    question: "How should negative correlation be built for m = 1000?",
    options: [
      { label: "Block design", description: "rho = -0.2 in blocks of 5, valid for any m", pros: "Valid for any m", cons: "Ad hoc block size", recommended: true },
      { label: "Toeplitz", description: "AR(1) with negative rho", pros: "Smooth decay", cons: "Weak at long range" },
      { label: "Global equicorrelation", description: "One rho for all pairs", cons: "rho >= -1/(m-1)" },
    ],
  },
  { id: "q2", question: "How many replicates?", options: [{ label: "500" }, { label: "2000" }] },
]);

beforeEach(async () => {
  await setLang("en");
  vi.stubGlobal("document", { createElement: (tag: string) => node(tag), querySelectorAll: () => [] });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the question card fits the window (H-81)", () => {
  it("folds each option's details until it is chosen or the details are shown", () => {
    const card = questionForm(QUESTIONS, async () => {}) as unknown as Node;
    // Folded: a label and one clamped line of description, no pros or cons.
    expect(byClass(card, "q-option-pc")).toHaveLength(0);
    expect(byClass(card, "q-option-d").every((d) => d.classes.has("clamp"))).toBe(true);
    const more = one(card, "q-more");
    expect(more.tag).toBe("button");
    expect(more.textContent).toBe("Show details");
    expect(more.attrs["aria-expanded"]).toBe("false");

    // Choosing an option opens only that option.
    byClass(card, "q-option")[1]!.onclick!();
    const options = byClass(card, "q-option");
    expect(byClass(options[1]!, "q-option-pc").map((n) => n.textContent)).toEqual([
      "Pros: Smooth decay",
      "Cons: Weak at long range",
    ]);
    expect(byClass(options[0]!, "q-option-pc")).toHaveLength(0);
    expect(one(options[0]!, "q-option-d").classes.has("clamp")).toBe(true);

    // "Show details" opens every option, and says how to fold them again.
    one(card, "q-more").onclick!();
    expect(byClass(card, "q-option-pc")).toHaveLength(5);
    expect(byClass(card, "q-option-d").some((d) => d.classes.has("clamp"))).toBe(false);
    expect(one(card, "q-more").textContent).toBe("Hide details");
    expect(one(card, "q-more").attrs["aria-expanded"]).toBe("true");

    // A question whose options carry no details has no toggle.
    one(card, "approve-btn").onclick!();
    expect(byClass(card, "q-more")).toHaveLength(0);
  });

  it("scrolls the question inside the card and keeps the buttons outside the scroll", () => {
    const card = questionForm(QUESTIONS, async () => {}) as unknown as Node;
    expect(card.children.map((c) => [...c.classes][0])).toEqual(["q-head", "q-body", "q-nav"]);
    const body = one(card, "q-body");
    expect(byClass(body, "q-options")).toHaveLength(1);
    expect(byClass(body, "q-own")).toHaveLength(1);
    expect(byClass(body, "approve-btn")).toHaveLength(0);
    expect(one(card, "q-nav").children.map((b) => b.textContent)).toEqual(["Skip", "Next"]);

    // Choosing an option repaints the card without losing the scroll position.
    body.scrollTop = 140;
    byClass(card, "q-option")[2]!.onclick!();
    expect(one(card, "q-body").scrollTop).toBe(140);
    // A new page starts at its top.
    one(card, "q-body").scrollTop = 90;
    one(card, "approve-btn").onclick!();
    expect(one(card, "q-body").scrollTop).toBe(0);

    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "question.css"), "utf8");
    const rule = (selector: string): string => {
      const at = css.lastIndexOf("\n" + selector + "{");
      return at < 0 ? "" : css.slice(at, css.indexOf("}", at));
    };
    // The viewport bounds the card's height, leaving room for the top bar,
    // the status line and the composer (560 px in a 900 px window).
    const bound = /max-height:clamp\((\d+)px,calc\(100vh - (\d+)px\),(\d+)px\)/.exec(rule(".q-card"));
    expect(bound).not.toBeNull();
    const [, low, reserve, high] = bound!.map(Number);
    expect(Math.min(Math.max(low!, 900 - reserve!), high!)).toBeLessThanOrEqual(600);
    expect(rule(".q-body")).toContain("overflow-y:auto");
    expect(rule(".q-body")).toContain("min-height:0");
    expect(rule(".q-head,.q-nav")).toContain("flex:none");
    expect(rule(".q-option-d.clamp")).toContain("-webkit-line-clamp:1");
  });

  it("keeps the waiting composer placeholder to one line of the composer", async () => {
    // At 1440 px the one-line composer shows about 95 characters; the H-80
    // text was 103 and lost its end.
    expect(approvalCopy("question.placeholder").length).toBeLessThanOrEqual(90);
    await setLang("zh");
    expect(approvalCopy("question.placeholder").length).toBeLessThanOrEqual(40);
  });
});
