/**
 * R1-UIC-5: the app's contact-e-mail question and a model's `ask_user` that
 * copies it (id, header, text, options) used to draw identical cards, both
 * headed "The agent has a question before it continues". Only the daemon's
 * `asked_by_app` mark on `question_request` (live and in the reconnect
 * replay) makes the card read "OpenAI4S asks"; a card without it that asks
 * for an e-mail or a contact detail says under the input that what is typed
 * goes to the agent. Nothing blocks the answer.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../sessions/api", () => ({ api: async () => ({}), apiErrorText: (error: unknown) => String(error) }));
vi.mock("../sessions/chrome", () => ({ hint: () => {} }));
vi.mock("../messages/scroll", () => ({ down: () => {} }));
vi.mock("../messages/stream", () => ({ ensure: () => null, placeInLiveStream: () => {} }));
vi.mock("../messages/approval", () => ({ approvalCopy: (k: string) => k, syncPendingApproval: () => {} }));

type Node = {
  classes: Set<string>;
  children: Node[];
  attrs: Record<string, string>;
  dataset: Record<string, string>;
  text: string;
  textContent: string;
  isConnected: boolean;
};

function node(): Node {
  const self = {
    classes: new Set<string>(),
    children: [] as Node[],
    attrs: {} as Record<string, string>,
    dataset: {} as Record<string, string>,
    text: "",
    value: "",
    placeholder: "",
    rows: 0,
    isConnected: true,
    onclick: null,
    oninput: null,
    focus() {},
    set className(value: string) {
      self.classes = new Set(value.split(" ").filter(Boolean));
    },
    get className() {
      return [...self.classes].join(" ");
    },
    classList: { add: (n: string) => self.classes.add(n), contains: (n: string) => self.classes.has(n) },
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
import { asksForContact, readQuestions, renderQuestionRequest } from "./questionCard";

// The app's question as openai4s/host/contact_ask.py `question("en")` builds it.
const CONTACT = {
  id: "contact_email",
  header: "Contact e-mail",
  question:
    "Crossref, OpenAlex, Europe PMC and NCBI ask each caller for a contact e-mail, and this session is about to call them. Type yours below to save it in Settings → Network: it is sent only to those services, never to the model. Or skip: the requests go without it, and you will not be asked again in this session.",
  options: [
    { label: "Skip", description: "Send these requests without an address", recommended: false },
    { label: "Save the address I type", description: "Type it in the box below; it is kept in Settings → Network", recommended: false },
  ],
};

let messages: Node;
function all(root: Node): Node[] {
  return [root, ...root.children.flatMap(all)];
}
const byClass = (root: Node, cls: string) => all(root).filter((n) => n.classes.has(cls));
function lastCard(): Node {
  return messages.children[messages.children.length - 1]!;
}

let seq = 0;
function event(extra: Record<string, unknown> = {}, questions: unknown[] = [CONTACT]) {
  seq += 1;
  return { type: "question_request", frame_id: "f-1", question_id: "q-uic5-" + seq, questions, created_at: 1, ...extra };
}

beforeEach(async () => {
  await setLang("en");
  messages = node();
  vi.stubGlobal("document", {
    createElement: () => node(),
    getElementById: (id: string) => (id === "messages" ? messages : null),
    querySelectorAll: () => [],
    documentElement: { lang: "en", setAttribute: () => {} },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("who is asking (R1-UIC-5)", () => {
  it("the app's question says the app asks, and has no agent note", () => {
    renderQuestionRequest(event({ asked_by_app: true }));
    const card = lastCard();
    expect(byClass(card, "q-app").map((n) => n.textContent)).toEqual(["OpenAI4S asks"]);
    expect(byClass(card, "q-card")[0]!.attrs["aria-label"]).toBe("OpenAI4S asks");
    expect(byClass(card, "q-agent-note")).toHaveLength(0);
  });

  it("a model's question with identical fields is the agent's, and says where a typed answer goes", () => {
    renderQuestionRequest(event());
    const card = lastCard();
    expect(byClass(card, "q-app")).toHaveLength(0);
    expect(byClass(card, "q-eyebrow").map((n) => n.textContent)).toEqual(["The agent has a question before it continues"]);
    const note = byClass(card, "q-agent-note")[0]!;
    expect(note.textContent).toBe("This question comes from the agent; what you type is sent to it.");
    expect(byClass(card, "q-own")[0]!.attrs["aria-describedby"]).toBe(note.attrs.id);
    // A mark that is not exactly `true` is no mark.
    renderQuestionRequest(event({ asked_by_app: "true" }));
    expect(byClass(lastCard(), "q-app")).toHaveLength(0);
    expect(byClass(lastCard(), "q-agent-note")).toHaveLength(1);
  });

  it("the reconnect replay keeps the mark, in Chinese too", async () => {
    await setLang("zh");
    const replayed = event({ asked_by_app: true });
    renderQuestionRequest(replayed);
    // The same payload again (a reconnect) is not painted twice.
    renderQuestionRequest(replayed);
    expect(messages.children).toHaveLength(1);
    expect(byClass(lastCard(), "q-app").map((n) => n.textContent)).toEqual(["由应用询问"]);
    renderQuestionRequest(event({}, [{ ...CONTACT, header: "联系邮箱", question: "请在下方输入你的邮箱。" }]));
    expect(byClass(lastCard(), "q-agent-note").map((n) => n.textContent)).toEqual(["这个问题来自智能体；你在这里输入的内容会发给它。"]);
  });

  it("a model's question about something else has no note", () => {
    renderQuestionRequest(event({}, [{ id: "q1", question: "Which test should I report?", options: [{ label: "Welch" }, { label: "Mann-Whitney" }] }]));
    expect(byClass(lastCard(), "q-agent-note")).toHaveLength(0);
    expect(asksForContact(readQuestions([{ id: "q", header: "Address", question: "Address the batch effect?", options: [] }])[0]!)).toBe(false);
  });
});
