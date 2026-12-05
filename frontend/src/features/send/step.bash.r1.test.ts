import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { stepBody } from "./step";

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

/** A stream as `openai4s/host/bash.py` `record_result` stores it. */
function stream(preview: string, seen = preview.length, retained = seen) {
  return {
    chars: retained,
    sha256: "0".repeat(64),
    preview,
    seen_chars: seen,
    retained_chars: retained,
    dropped_chars: seen - retained,
    truncated: seen > retained,
  };
}

function shellStep(output: Record<string, unknown>) {
  return {
    step_id: "s-bash",
    kind: "bash",
    title: "Running echo",
    status: "error",
    summary: "exit 3 · 0 file changes",
    input: { command: "echo hi; echo oops >&2; exit 3" },
    output: { status: "completed", exit_code: 3, duration_ms: 13, workspace_diff: { created: [], modified: [], deleted: [], truncated: false }, ...output },
  };
}

function body(step: Record<string, unknown>): El {
  return stepBody(step as never) as unknown as El;
}

describe("R1-UIA-15: a shell step's stored output", () => {
  it("shows stdout and stderr as text with the exit code, never [object Object]", () => {
    const b = body(shellStep({ stdout: stream("hi\n"), stderr: stream("oops\n") }));
    expect(b.textContent).not.toContain("[object Object]");
    const pre = b.querySelector(".oc-out")!;
    expect(pre.textContent).toBe("hi\n\noops");
    expect(b.textContent).toContain("Exit code 3");
    expect(b.textContent).not.toContain("showing");
  });

  it("says how much of a long stream it is not showing, in the page's language", async () => {
    const big = shellStep({ stdout: stream("1\n".repeat(1000), 228_894, 30_000), stderr: stream("oops\n") });
    let text = body(big).textContent;
    expect(text).toContain("stdout: showing 2,000 of 228,894 characters");
    expect(text).not.toContain("stderr: showing");
    await setLang("zh");
    text = body(big).textContent;
    expect(text).toContain("stdout：共 228,894 个字符，这里显示 2,000 个");
    expect(text).toContain("退出码 3");
  });

  it("puts a script's markup on the page as text", () => {
    const markup = "<img src=x onerror=alert(1)>";
    const pre = body(shellStep({ stdout: stream(markup), stderr: stream("") })).querySelector(".oc-out")!;
    expect(pre.textContent).toBe(markup);
  });

  it("shows the host's note first when it sent one, and does without it", () => {
    const note = "exit 3; stderr ends: oops";
    const withNote = body(shellStep({ note, stdout: stream("hi\n"), stderr: stream("oops\n") }));
    const notes = withNote.querySelectorAll(".s-note");
    expect(notes[0]!.textContent).toBe(note);
    const without = body(shellStep({ stdout: stream("hi\n"), stderr: stream("oops\n") }));
    expect(without.querySelectorAll(".s-note").map((n) => n.textContent)).toEqual(["Exit code 3"]);
  });

  it("still reads a stream stored as a plain string", () => {
    const b = body(shellStep({ stdout: "hi\n", stderr: "" }));
    expect(b.querySelector(".oc-out")!.textContent).toBe("hi");
  });
});
