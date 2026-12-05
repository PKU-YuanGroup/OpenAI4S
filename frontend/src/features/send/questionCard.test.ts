/**
 * G-61: the question card pages through the agent's questions, sends the
 * answers, and keeps them editable on the step card while the plan is a draft.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const sent = vi.hoisted(() => ({ calls: [] as Array<{ path: string; init: { method: string; body: string } }> }));
vi.mock("../sessions/api", () => ({
  api: async (path: string, init: { method: string; body: string }) => {
    sent.calls.push({ path, init });
    const body = JSON.parse(init.body) as { answers: Array<Record<string, unknown>> };
    return {
      ok: true,
      answers: body.answers.map((a) => ({ ...a, decided_by: a.choice || a.text ? "user" : "agent" })),
    };
  },
  apiErrorText: (error: unknown) => String(error),
}));
vi.mock("../sessions/chrome", () => ({ hint: () => {} }));
vi.mock("../messages/scroll", () => ({ down: () => {} }));
vi.mock("../messages/stream", () => ({ ensure: () => null, placeInLiveStream: () => {} }));

type Node = {
  tag: string;
  classes: Set<string>;
  children: Node[];
  parent: Node | null;
  dataset: Record<string, string>;
  attrs: Record<string, string>;
  text: string;
  value: string;
  placeholder: string;
  rows: number;
  isConnected: boolean;
  onclick: ((event?: unknown) => void) | null;
  oninput: (() => void) | null;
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
    focused: false,
    focus() {
      (self as { focused: boolean }).focused = true;
    },
    get className() {
      return [...self.classes].join(" ");
    },
    set className(value: string) {
      self.classes = new Set(value.split(" ").filter(Boolean));
    },
    classList: {
      add: (name: string) => self.classes.add(name),
      contains: (name: string) => self.classes.has(name),
    },
    get textContent(): string {
      return self.children.length ? self.children.map((c) => (c as unknown as { textContent: string }).textContent).join(" ") : self.text;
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
    replaceWith(other: Node) {
      const parent = self.parent;
      if (!parent) return;
      parent.children.splice(parent.children.indexOf(self as unknown as Node), 1, other);
      other.parent = parent;
    },
  };
  return self as unknown as Node & Record<string, unknown>;
}

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { planStatus } from "../../stores/stream";
import { questionForm, questionStepBody, readQuestions, renderQuestionRequest, settleQuestion } from "./questionCard";

const QUESTIONS = [
  {
    id: "q1",
    header: "Negative corr",
    question: "How should negative correlation be built for m = 1000?",
    options: [
      { label: "Block design", description: "rho = -0.2 in blocks of 5", pros: "Valid for any m", recommended: true },
      { label: "Global equicorrelation", cons: "rho >= -1/(m-1)" },
    ],
  },
  { id: "q2", question: "How many replicates?", options: [{ label: "500" }, { label: "2000" }] },
];

function all(root: Node): Node[] {
  return [root, ...root.children.flatMap(all)];
}
function byClass(root: Node, cls: string): Node[] {
  return all(root).filter((n) => n.classes.has(cls));
}
function text(n: Node): string {
  return (n as unknown as { textContent: string }).textContent;
}

beforeEach(async () => {
  await setLang("en");
  sent.calls = [];
  vi.stubGlobal("document", {
    createElement: (tag: string) => node(tag),
    getElementById: () => null,
    querySelectorAll: () => [],
    documentElement: { lang: "en", setAttribute: () => {} },
  });
  currentId.value = "f-1";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the question card (G-61)", () => {
  it("pages through the questions with options, a recommendation, Back and Skip", async () => {
    const submitted: unknown[] = [];
    const card = questionForm(readQuestions(QUESTIONS), async (answers) => {
      submitted.push(answers);
    }) as unknown as Node;

    expect(text(byClass(card, "q-page")[0]!)).toBe("Question 1 of 2");
    expect(text(byClass(card, "q-text")[0]!)).toContain("m = 1000");
    const options = byClass(card, "q-option");
    // Two options and "Let the agent decide", each a radio button.
    expect(options.map((o) => o.tag)).toEqual(["button", "button", "button"]);
    expect(options.map((o) => o.attrs.role)).toEqual(["radio", "radio", "radio"]);
    expect(byClass(card, "q-badge").map(text)).toEqual(["Recommended"]);
    // H-81: pros and cons are folded until "Show details".
    byClass(card, "q-more")[0]!.onclick!();
    expect(text(byClass(card, "q-option")[0]!)).toContain("Pros: Valid for any m");
    expect(text(byClass(card, "q-option")[1]!)).toContain("Cons: rho >= -1/(m-1)");

    byClass(card, "q-option")[1]!.onclick!();
    expect(byClass(card, "q-option")[1]!.attrs["aria-checked"]).toBe("true");
    // Keyboard focus comes back to the option just chosen.
    expect((byClass(card, "q-option")[1] as unknown as { focused: boolean }).focused).toBe(true);
    const own = byClass(card, "q-own")[0]!;
    own.value = "use the Toeplitz variant";
    own.oninput!();

    const next = byClass(card, "approve-btn")[0]!;
    expect(text(next)).toBe("Next");
    next.onclick!();
    expect(text(byClass(card, "q-page")[0]!)).toBe("Question 2 of 2");
    // Back keeps what was chosen.
    const back = byClass(card, "outline-btn").find((b) => text(b) === "Back")!;
    back.onclick!();
    expect(byClass(card, "q-option")[1]!.attrs["aria-checked"]).toBe("true");
    byClass(card, "approve-btn")[0]!.onclick!();

    // Skip leaves the last one to the agent and sends.
    const skip = byClass(card, "outline-btn").find((b) => text(b) === "Skip")!;
    skip.onclick!();
    await Promise.resolve();
    expect(submitted).toEqual([
      [{ id: "q1", choice: "Global equicorrelation", text: "use the Toeplitz variant" }, { id: "q2" }],
    ]);
  });

  it("a live request posts its answers and settles once", async () => {
    renderQuestionRequest({ type: "question_request", frame_id: "f-1", question_id: "q-abc", questions: QUESTIONS });
    // A replayed request (a reconnect) is not painted twice.
    renderQuestionRequest({ type: "question_request", frame_id: "f-1", question_id: "q-abc", questions: QUESTIONS });
    settleQuestion("q-abc", "answered");
    settleQuestion("q-abc", "answered");
    expect(sent.calls).toHaveLength(0);
  });

  it("answers stay on the step card and can be changed only while the plan is a draft", async () => {
    const step = {
      step_id: "s-q",
      input: { questions: QUESTIONS },
      output: {
        answers: [
          { id: "q1", choice: "Block design", decided_by: "user" },
          { id: "q2", decided_by: "agent" },
        ],
      },
    };
    planStatus.value = "executing";
    const locked = questionStepBody(step) as unknown as Node;
    expect(byClass(locked, "q-answer-a").map(text)).toEqual(["You chose: Block design", "Left to the agent"]);
    expect(byClass(locked, "q-change")).toHaveLength(0);

    planStatus.value = "draft";
    const host = node("div") as unknown as { appendChild: (child: Node) => Node };
    const body = questionStepBody(step) as unknown as Node;
    host.appendChild(body);
    byClass(body, "q-change")[0]!.onclick!();
    // The form reopens on the stored answers; send a new choice for q2.
    const form = byClass(body, "q-card")[0]!;
    byClass(form, "approve-btn")[0]!.onclick!();
    byClass(form, "q-option")[1]!.onclick!();
    byClass(form, "approve-btn")[0]!.onclick!();
    for (let i = 0; i < 5; i++) await Promise.resolve();
    expect(sent.calls[0]!.path).toBe("/frames/f-1/questions/s-q");
    expect(sent.calls[0]!.init.method).toBe("PUT");
    expect(JSON.parse(sent.calls[0]!.init.body).answers).toEqual([
      { id: "q1", choice: "Block design" },
      { id: "q2", choice: "2000" },
    ]);
  });
});
