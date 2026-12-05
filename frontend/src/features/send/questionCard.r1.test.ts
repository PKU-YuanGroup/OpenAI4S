/**
 * R1-UIC-4: once "Send answers" is pressed the card shows "Sending…", but
 * Skip (and Send again after any repaint, such as picking another option)
 * still sent a second answer. For a live question the daemon answers the
 * second with 404 `question_not_waiting`, so a send that worked was followed
 * by "Could not send the answers"; for "Change answers" on a draft plan the
 * second PUT overwrote the first, while the card went on showing the first.
 * One send at a time now; a failed send gives the buttons back.
 */

import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

const hints = vi.hoisted(() => ({ lines: [] as string[] }));
vi.mock("../sessions/api", () => ({ api: async () => ({}), apiErrorText: (error: unknown) => String(error) }));
vi.mock("../sessions/chrome", () => ({ hint: (line: string) => hints.lines.push(line) }));
vi.mock("../messages/scroll", () => ({ down: () => {} }));
vi.mock("../messages/stream", () => ({ ensure: () => null, placeInLiveStream: () => {} }));

type Node = {
  classes: Set<string>;
  children: Node[];
  attrs: Record<string, string>;
  text: string;
  value: string;
  onclick: ((event?: unknown) => void) | null;
  textContent: string;
};

function node(): Node {
  const self = {
    classes: new Set<string>(),
    children: [] as Node[],
    attrs: {} as Record<string, string>,
    text: "",
    value: "",
    placeholder: "",
    rows: 0,
    dataset: {},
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

import { setLang } from "../../i18n/runtime";
import { questionForm, readQuestions } from "./questionCard";

const QUESTIONS = readQuestions([{ id: "q1", question: "Which test?", options: [{ label: "t-test" }, { label: "Wilcoxon" }] }]);

function all(root: Node): Node[] {
  return [root, ...root.children.flatMap(all)];
}
const byClass = (root: Node, cls: string) => all(root).filter((n) => n.classes.has(cls));
const button = (root: Node, label: string) => byClass(root, "outline-btn").find((b) => b.textContent === label)!;

beforeEach(async () => {
  await setLang("en");
  hints.lines = [];
  vi.stubGlobal("document", { createElement: () => node() });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the question card sends once (R1-UIC-4)", () => {
  it("Skip, or Send after a repaint, while the answers are being sent sends nothing more", async () => {
    const sent: unknown[] = [];
    let finish: () => void = () => {};
    const card = questionForm(QUESTIONS, (answers) => {
      sent.push(answers);
      return new Promise<void>((resolve) => {
        finish = resolve;
      });
    }) as unknown as Node;
    byClass(card, "q-option")[0]!.onclick!();
    byClass(card, "approve-btn")[0]!.onclick!();
    expect(byClass(card, "approve-btn")[0]!.textContent).toBe("Sending…");

    button(card, "Skip").onclick!();
    byClass(card, "q-option")[1]!.onclick!();
    // The repainted card still says it is sending and offers no second send.
    expect(byClass(card, "approve-btn")[0]!.textContent).toBe("Sending…");
    expect(byClass(card, "approve-btn")[0]!.attrs.disabled).toBe("true");
    expect(button(card, "Skip").attrs.disabled).toBe("true");
    byClass(card, "approve-btn")[0]!.onclick!();

    finish();
    await Promise.resolve();
    expect(sent).toEqual([[{ id: "q1", choice: "t-test" }]]);
  });

  it("a send that failed can be sent again", async () => {
    const sent: unknown[] = [];
    let fail = true;
    const card = questionForm(QUESTIONS, async (answers) => {
      sent.push(answers);
      if (fail) throw new Error("offline");
    }) as unknown as Node;
    byClass(card, "approve-btn")[0]!.onclick!();
    for (let i = 0; i < 3; i++) await Promise.resolve();
    expect(hints.lines.some((line) => line.includes("offline"))).toBe(true);
    expect(byClass(card, "approve-btn")[0]!.attrs.disabled).toBeUndefined();
    fail = false;
    byClass(card, "approve-btn")[0]!.onclick!();
    await Promise.resolve();
    expect(sent).toHaveLength(2);
  });
});
