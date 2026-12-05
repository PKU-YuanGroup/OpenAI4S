/**
 * R1-UIC-19: a question the user's Stop ended. Live, the card became "This
 * question was settled"; reopened, the stored step (R1-UIA-13) reads "Not
 * answered: the turn was stopped". The broker resolves such a wait with
 * `outcome: "cancelled"` (openai4s/questions.py); the live receipt now says
 * what the reopened card says. An answered question and any other outcome
 * keep their receipts.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const placed = vi.hoisted(() => ({ wraps: [] as unknown[] }));
vi.mock("../sessions/api", () => ({ api: async () => ({ ok: true }), apiErrorText: (error: unknown) => String(error) }));
vi.mock("../sessions/chrome", () => ({ hint: () => {} }));
vi.mock("../messages/scroll", () => ({ down: () => {} }));
vi.mock("../messages/stream", () => ({
  ensure: () => ({}),
  placeInLiveStream: (wrap: unknown) => placed.wraps.push(wrap),
}));

type Node = {
  tag: string;
  classes: Set<string>;
  children: Node[];
  parent: Node | null;
  dataset: Record<string, string>;
  attrs: Record<string, string>;
  text: string;
  isConnected: boolean;
};

function node(tag: string): Node & Record<string, unknown> {
  const self = {
    tag,
    classes: new Set<string>(),
    children: [] as Node[],
    parent: null as Node | null,
    dataset: {} as Record<string, string>,
    attrs: {} as Record<string, string>,
    text: "",
    value: "",
    placeholder: "",
    rows: 0,
    isConnected: true,
    onclick: null,
    oninput: null,
    focus() {},
    get className() {
      return [...self.classes].join(" ");
    },
    set className(value: string) {
      self.classes = new Set(value.split(" ").filter(Boolean));
    },
    classList: {
      add: (name: string) => self.classes.add(name),
      remove: (name: string) => self.classes.delete(name),
      contains: (name: string) => self.classes.has(name),
      toggle: (name: string, on?: boolean) => ((on ?? !self.classes.has(name)) ? self.classes.add(name) : self.classes.delete(name)),
    },
    get textContent(): string {
      return self.children.length
        ? self.children.map((c) => (c as unknown as { textContent: string }).textContent).join(" ")
        : self.text;
    },
    set textContent(value: string) {
      self.children = [];
      self.text = value;
    },
    get innerHTML() {
      return "";
    },
    set innerHTML(_v: string) {
      self.children = [];
    },
    appendChild(child: Node) {
      child.parent = self as unknown as Node;
      self.children.push(child);
      return child;
    },
    setAttribute(name: string, value: string) {
      self.attrs[name] = value;
    },
    removeAttribute(name: string) {
      delete self.attrs[name];
    },
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  return self as unknown as Node & Record<string, unknown>;
}

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { renderQuestionRequest, settleQuestion } from "./questionCard";
import { restartedMeta, restartedStep } from "./restarted";

const QUESTIONS = [{ id: "q1", question: "Which test?", options: [{ label: "Welch" }, { label: "Mann-Whitney" }] }];

function text(n: Node): string {
  return (n as unknown as { textContent: string }).textContent;
}

function settled(id: string, outcome?: string): string {
  renderQuestionRequest({ type: "question_request", frame_id: "f-1", question_id: id, questions: QUESTIONS });
  const wrap = placed.wraps[placed.wraps.length - 1] as Node;
  expect(wrap.dataset.questionId).toBe(id);
  settleQuestion(id, outcome);
  expect(wrap.classes.has("settled")).toBe(true);
  return text(wrap);
}

beforeEach(async () => {
  placed.wraps = [];
  vi.stubGlobal("document", {
    createElement: (tag: string) => node(tag),
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    documentElement: { lang: "en", setAttribute: () => {} },
  });
  await setLang("en");
  currentId.value = "f-1";
});

afterEach(async () => {
  await setLang("en");
  vi.unstubAllGlobals();
});

describe("the live receipt of a question a Stop ended (R1-UIC-19)", () => {
  it("says what the reopened card says for the same step", () => {
    const stored = { kind: "question", status: "cancelled", output: { reason: "turn_stopped", status: "cancelled" } };
    const kind = restartedStep(stored)!;
    expect(kind).toBe("stopped");
    expect(settled("q-stop", "cancelled")).toBe(restartedMeta(kind));
    expect(settled("q-stop2", "cancelled")).toBe("Not answered: the turn was stopped");
  });

  it("in Chinese too", async () => {
    await setLang("zh");
    expect(settled("q-stop-zh", "cancelled")).toBe("未回答：本轮已停止");
  });

  it("an answered question and any other outcome keep their receipts", () => {
    expect(settled("q-ans", "answered")).toBe("Answers sent");
    expect(settled("q-timeout", "timed_out")).toBe("This question was settled");
    expect(settled("q-none")).toBe("This question was settled");
  });
});
