import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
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

/** Just enough DOM for a step card (no jsdom here). */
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
    return this.text;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.text = outsideTags(String(value));
  }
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

/** The daemon's words when it restarted (`settle_after_restart`), per daemon language. */
const REVIEW_TEXT = {
  en: "The check did not finish because the app restarted; nothing was verified.",
  zh: "应用重启了，这次审阅没有完成；没有核实任何内容。",
};
const QUESTION_TEXT = {
  en: "The app restarted before this question was answered; the turn ended without an answer.",
  zh: "应用在这个问题得到回答之前重启了；本轮没有得到回答就结束了。",
};
const QUESTION_SUMMARY = { en: "Not answered: the app restarted", zh: "未回答：应用已重启" };

function restartedReview(daemon: "en" | "zh") {
  return {
    step_id: "r-restart",
    kind: "review",
    title: "Reviewer",
    status: "error",
    summary: "Review unavailable",
    input: { mode: "auto", model: "worker-model" },
    output: { error: REVIEW_TEXT[daemon], verdict: "unavailable", reason: "daemon_restart" },
  };
}

function restartedQuestion(daemon: "en" | "zh") {
  return {
    step_id: "q-restart",
    kind: "question",
    title: "Asking you 1 question",
    status: "cancelled",
    summary: QUESTION_SUMMARY[daemon],
    input: {
      questions: [
        { id: "q1", header: "Dose unit", question: "Which unit should the dose axis use?", options: [{ label: "mg" }, { label: "µg" }] },
      ],
    },
    output: { error: QUESTION_TEXT[daemon], reason: "daemon_restart" },
  };
}

function card(step: Record<string, unknown>): El {
  return buildStepCard(step as never).card as unknown as El;
}

function bodyText(step: Record<string, unknown>): string {
  return (stepBody(step as never) as unknown as El).textContent;
}

describe("R1-UIC-12: a review cut short by a restart", () => {
  it("says the check did not finish and nothing was verified, in the page's language", async () => {
    // An English page over a daemon that restarted in Chinese.
    let c = card(restartedReview("zh"));
    expect(c.querySelector(".s-meta")!.textContent).toBe("Not finished: the app restarted");
    let text = bodyText(restartedReview("zh"));
    expect(text).toContain(REVIEW_TEXT.en);
    expect(text).not.toContain(REVIEW_TEXT.zh);
    expect(text).not.toContain("The review could not finish. The details are below.");

    await setLang("zh");
    c = card(restartedReview("en"));
    expect(c.querySelector(".s-meta")!.textContent).toBe("未完成：应用已重启");
    text = bodyText(restartedReview("en"));
    expect(text).toContain(REVIEW_TEXT.zh);
    expect(text).not.toContain(REVIEW_TEXT.en);
    expect(text).not.toContain("审阅没能完成，详情见下方。");
  });

  it("looks neither like a pass nor like a failed review", () => {
    const c = card(restartedReview("en"));
    expect(c.classes.has("review-pass")).toBe(false);
    expect(c.classes.has("err")).toBe(false);
    expect(c.classes.has("warn")).toBe(true);
  });

  it("leaves a review that failed for another reason as it was", () => {
    const failed = {
      ...restartedReview("en"),
      output: { error: "HTTP 500 from the provider", verdict: "unavailable", reason: "model_error" },
    };
    const c = card(failed);
    expect(c.classes.has("err")).toBe(true);
    const text = bodyText(failed);
    expect(text).toContain("The reviewer model returned an error.");
    expect(text).toContain("HTTP 500 from the provider");
  });
});

describe("R1-UIC-12: a question cut short by a restart", () => {
  it("reads not answered — the app restarted, never left to the agent, in the page's language", async () => {
    let c = card(restartedQuestion("zh"));
    expect(c.querySelector(".s-meta")!.textContent).toBe("Not answered — the app restarted");
    let text = bodyText(restartedQuestion("zh"));
    expect(text).toContain(QUESTION_TEXT.en);
    expect(text).toContain("Dose unit");
    expect(text).toContain("Not answered");
    expect(text).not.toContain("Left to the agent");
    expect(text).not.toContain(QUESTION_TEXT.zh);

    await setLang("zh");
    c = card(restartedQuestion("en"));
    expect(c.querySelector(".s-meta")!.textContent).toBe("未回答——应用已重启");
    text = bodyText(restartedQuestion("en"));
    expect(text).toContain(QUESTION_TEXT.zh);
    expect(text).toContain("未回答");
    expect(text).not.toContain("交给智能体决定");
    expect(text).not.toContain(QUESTION_TEXT.en);
  });

  it("still shows an answered question's answers", () => {
    const answered = {
      ...restartedQuestion("en"),
      status: "done",
      summary: "1 of 1 answered",
      output: { status: "answered", answers: [{ id: "q1", choice: "mg", decided_by: "user" }] },
    };
    const text = bodyText(answered);
    expect(text).toContain("You chose: mg");
    expect(text).not.toContain("the app restarted");
  });
});
