import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { icon } from "./icon";
import { buildStepCard, stepBody } from "./step";

/** The fake's text view of markup: what lies outside its tags. */
function outsideTags(html: string): string {
  let text = "";
  let at = 0;
  for (let open = html.indexOf("<"); open !== -1; open = html.indexOf("<", at)) {
    const close = html.indexOf(">", open);
    if (close === -1) break;
    text += html.slice(at, open);
    at = close + 1;
  }
  return text + html.slice(at);
}

/** Just enough DOM for a step card (no jsdom here; as restarted.r1.test.ts). */
class El {
  tagName: string;
  classes = new Set<string>();
  children: El[] = [];
  parent: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty: () => {} };
  title = "";
  onclick: (() => unknown) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  get parentElement(): El | null {
    return this.parent;
  }
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.classes.add(n)),
    remove: (...names: string[]) => names.forEach((n) => this.classes.delete(n)),
    contains: (name: string) => this.classes.has(name),
    toggle: (name: string, on?: boolean) => {
      const next = on === undefined ? !this.classes.has(name) : on;
      if (next) this.classes.add(name);
      else this.classes.delete(name);
      return next;
    },
  };
  set className(value: string) {
    this.classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get className(): string {
    return [...this.classes].join(" ");
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join(" ") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.html = String(value);
    this.text = outsideTags(String(value));
  }
  html = "";
  get firstChild(): El | null {
    return this.children[0] ?? null;
  }
  get isConnected(): boolean {
    let node: El = this;
    while (node.parent) node = node.parent;
    return node.tagName === "BODY";
  }
  appendChild(child: El): El {
    child.remove();
    child.parent = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: El, ref: El | null): El {
    if (!ref) return this.appendChild(child);
    child.remove();
    child.parent = this;
    this.children.splice(this.children.indexOf(ref), 0, child);
    return child;
  }
  remove(): void {
    if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  replaceWith(node: El): void {
    const parent = this.parent;
    if (!parent) return;
    node.remove();
    parent.children.splice(parent.children.indexOf(this), 1, node);
    node.parent = parent;
    this.parent = null;
  }
  contains(node: El | null): boolean {
    for (let cur = node; cur; cur = cur.parent) if (cur === this) return true;
    return false;
  }
  setAttribute(): void {}
  removeAttribute(): void {}
  querySelector(sel: string): El | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): El[] {
    const out: El[] = [];
    const want = sel.startsWith(".") ? sel.slice(1).split(".") : null;
    const walk = (node: El): void => {
      for (const child of node.children) {
        if (want ? want.every((c) => child.classes.has(c)) : child.tagName === sel.toUpperCase()) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  const body = new El("body");
  const messages = body.appendChild(new El("div"));
  const byId: Record<string, El> = { messages };
  vi.stubGlobal("requestAnimationFrame", () => 1);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    createTextNode: (text: string) => {
      const node = new El("#text");
      node.textContent = text;
      return node;
    },
    getElementById: (id: string) => byId[id] ?? null,
    querySelector: (sel: string) => (sel.startsWith("#") ? (byId[sel.slice(1)] ?? null) : null),
    querySelectorAll: () => [],
  });
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

/**
 * What the daemon stores when the user's Stop ends a question's wait
 * (`openai4s/host/questions.py` `stopped_step_end`, R1-RUN-7), in the
 * session's language, which need not be the page's.
 */
const STOP_TEXT = {
  en: "The turn was stopped before this question was answered.",
  zh: "这个问题得到回答之前，本轮已被停止。",
};
const STOP_SUMMARY = { en: "Not answered: the turn was stopped", zh: "未回答：本轮已停止" };

function stoppedQuestion(session: "en" | "zh", answers?: unknown[]) {
  const output: Record<string, unknown> = { error: STOP_TEXT[session], reason: "turn_stopped", status: "cancelled" };
  if (answers) output.answers = answers;
  return {
    step_id: "q-stop",
    kind: "question",
    title: "Asking you 1 question",
    status: "cancelled",
    summary: STOP_SUMMARY[session],
    input: {
      questions: [
        { id: "q1", header: "Test choice", question: "Which test should I report?", options: [{ label: "Welch t-test" }, { label: "Mann-Whitney U" }] },
      ],
    },
    output,
  };
}

function card(step: Record<string, unknown>): El {
  return buildStepCard(step as never).card as unknown as El;
}

function body(step: Record<string, unknown>): El {
  return stepBody(step as never) as unknown as El;
}

describe("R1-UIA-13: a question the user's Stop ended", () => {
  it("reads not answered: the turn was stopped, in the page's language, over an English session", async () => {
    await setLang("zh");
    const c = card(stoppedQuestion("en"));
    expect(c.querySelector(".s-meta")!.textContent).toBe("未回答：本轮已停止");
    const b = body(stoppedQuestion("en"));
    expect(b.textContent).toContain("本轮已被停止");
    expect(b.textContent).toContain("Test choice");
    expect(b.textContent).toContain("未回答");
    expect(b.textContent).not.toContain(STOP_TEXT.en);
    expect(b.textContent).not.toContain("交给智能体决定");
    // Not the stored sentence in an error block.
    expect(b.querySelectorAll(".d-del")).toHaveLength(0);
  });

  it("reads the same in English over a Chinese session, with the stored [] answers too", () => {
    for (const step of [stoppedQuestion("zh"), stoppedQuestion("zh", [])]) {
      expect(card(step).querySelector(".s-meta")!.textContent).toBe("Not answered: the turn was stopped");
      const text = body(step).textContent;
      expect(text).toContain("The turn was stopped before this question was answered");
      expect(text).toContain("Not answered");
      expect(text).not.toContain(STOP_TEXT.zh);
      expect(text).not.toContain("Left to the agent");
    }
  });

  it("is neither red nor amber, and wears Stop's icon", () => {
    const c = card(stoppedQuestion("en"));
    expect(c.classes.has("err")).toBe(false);
    expect(c.classes.has("warn")).toBe(false);
    expect(c.querySelector(".s-ic")!.innerHTML).toBe(icon("stop", 14));
  });

  it("leaves a question that was answered before the Stop as answered", () => {
    const step = stoppedQuestion("en", [{ id: "q1", choice: "Welch t-test", decided_by: "user" }]);
    expect(body(step).textContent).toContain("You chose: Welch t-test");
  });
});
