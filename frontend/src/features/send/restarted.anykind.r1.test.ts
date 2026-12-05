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
 * What the daemon stores for a step it finds running after a restart
 * (`openai4s/server/session_recovery.py`, R1-RUN-8), in the session's
 * language, which need not be the page's.
 */
const STEP_TEXT = {
  en: "The app restarted while this was running; it did not finish.",
  zh: "运行期间应用重启了；这一步没有完成。",
};
const STEP_SUMMARY = { en: "Not finished: the app restarted", zh: "未完成：应用已重启" };

function restartedStep(kind: string, session: "en" | "zh", input: Record<string, unknown> = {}) {
  return {
    step_id: "s-" + kind,
    kind,
    title: kind === "bash" ? "Running echo" : "Working",
    status: "cancelled",
    summary: STEP_SUMMARY[session],
    input,
    output: { error: STEP_TEXT[session], reason: "daemon_restart" },
  };
}

const KINDS: Array<[string, Record<string, unknown>]> = [
  ["bash", { command: "echo hi; exit 3" }],
  ["code", {}],
  ["fetch", { url: "https://example.org/data.csv" }],
  ["search", { query: "single-cell atlas" }],
  ["delegate", { request: "Count GC content." }],
  ["files", { pattern: "*.csv" }],
  ["plan", {}],
];

function card(step: Record<string, unknown>): El {
  return buildStepCard(step as never).card as unknown as El;
}

function body(step: Record<string, unknown>): El {
  return stepBody(step as never) as unknown as El;
}

describe("R1-UIA-14: any step a restart closed", () => {
  it.each(KINDS)("%s reads stopped: the app restarted, in Chinese over an English session", async (kind, input) => {
    await setLang("zh");
    const step = restartedStep(kind, "en", input);
    const c = card(step);
    expect(c.querySelector(".s-meta")!.textContent).toBe("已停止：运行期间应用重启了");
    const b = body(step);
    expect(b.textContent).toContain("这一步运行期间应用重启了，所以没有完成。");
    expect(b.textContent).not.toContain(STEP_TEXT.en);
    expect(b.querySelectorAll(".d-del")).toHaveLength(0);
  });

  it.each(KINDS)("%s reads the same in English over a Chinese session, amber not red", (kind, input) => {
    const step = restartedStep(kind, "zh", input);
    const c = card(step);
    expect(c.querySelector(".s-meta")!.textContent).toBe("Stopped: the app restarted while this was running");
    expect(c.classes.has("warn")).toBe(true);
    expect(c.classes.has("err")).toBe(false);
    expect(c.querySelector(".s-ic")!.innerHTML).toBe(icon("alert-triangle", 14));
    expect(body(step).textContent).not.toContain(STEP_TEXT.zh);
  });

  it("still says what was being run, fetched or searched", () => {
    expect(body(restartedStep("bash", "en", { command: "echo hi; exit 3" })).textContent).toContain("echo hi; exit 3");
    expect(body(restartedStep("fetch", "en", { url: "https://example.org/data.csv" })).textContent).toContain("https://example.org/data.csv");
    expect(body(restartedStep("search", "en", { query: "single-cell atlas" })).textContent).toContain("single-cell atlas");
  });

  it("leaves a step that failed for another reason red, with its own error", () => {
    const failed = { ...restartedStep("bash", "en", { command: "false" }), status: "error", output: { error: "exit status 1" } };
    const c = card(failed);
    expect(c.classes.has("err")).toBe(true);
    expect(body(failed).textContent).toContain("exit status 1");
  });
});
