/** G-47: `/btw` asks a side question; its answer shows in a dismissible card. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { credentialMissing } from "../customize/models";
import { askSideQuestion, dismissSideQuestion, sideQuestionText, sideQuestionUnavailable } from "./sideQuestion";

class El {
  id = "";
  className = "";
  textContent = "";
  title = "";
  type = "";
  dataset: Record<string, string> = {};
  attrs: Record<string, string> = {};
  children: El[] = [];
  parentElement: El | null = null;
  onclick: (() => void) | null = null;
  onkeydown: ((e: { key: string }) => void) | null = null;
  constructor(private doc: Doc) {}
  set innerHTML(_v: string) {
    this.children = [];
  }
  setAttribute(name: string, value: string) {
    this.attrs[name] = value;
  }
  appendChild(child: El) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child: El, ref: El) {
    child.parentElement = this;
    this.children.splice(this.children.indexOf(ref), 0, child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    const siblings = this.parentElement.children;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentElement = null;
  }
  text(): string {
    return this.textContent + this.children.map((c) => c.text()).join("|");
  }
}

class Doc {
  root = new El(this);
  createElement() {
    return new El(this);
  }
  getElementById(id: string): El | null {
    const walk = (node: El): El | null => {
      if (node.id === id) return node;
      for (const child of node.children) {
        const hit = walk(child);
        if (hit) return hit;
      }
      return null;
    };
    return walk(this.root);
  }
  querySelector() {
    return null;
  }
}

let doc: Doc;

beforeEach(async () => {
  resetStoreFields();
  await setLang("en");
  doc = new Doc();
  const wrap = doc.root.appendChild(doc.createElement());
  const strip = doc.createElement();
  strip.id = "queue-strip";
  wrap.appendChild(strip);
  vi.stubGlobal("document", doc);
  vi.stubGlobal("hint", vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("side questions (G-47)", () => {
  it("reads /btw drafts and nothing else", () => {
    expect(sideQuestionText("/btw what is the n?")).toBe("what is the n?");
    expect(sideQuestionText("/BTW  why")).toBe("why");
    expect(sideQuestionText("/btw")).toBe("");
    expect(sideQuestionText("/btwx no")).toBeNull();
    expect(sideQuestionText("please /btw later")).toBeNull();
  });

  it("is unavailable, with the reason, without a session or a model", () => {
    currentId.value = null;
    expect(sideQuestionUnavailable()).toBe("Open a session to ask a side question about it");
    currentId.value = "f-1";
    credentialMissing.value = true;
    expect(sideQuestionUnavailable()).toBe("No model is configured, so a side question cannot be answered");
  });

  it("posts the question and shows the answer in a card that can be dismissed", async () => {
    currentId.value = "f-1";
    credentialMissing.value = false;
    const posts: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        posts.push([init?.method, String(url).replace(/^.*\/api\/v1/, ""), JSON.parse(init?.body || "{}")]);
        return { ok: true, status: 200, text: async () => JSON.stringify({ answer: "n = 412" }) };
      }),
    );
    expect(await askSideQuestion("what is the n?")).toBe(true);
    expect(posts).toEqual([["POST", "/frames/f-1/side-question", { question: "what is the n?" }]]);
    const card = doc.getElementById("side-card")!;
    expect(card.dataset.state).toBe("answer");
    expect(card.text()).toContain("n = 412");
    expect(card.text()).toContain("Side question · not added to the conversation");
    // It sits above the queue strip, not in the transcript.
    expect(card.parentElement!.children.map((c) => c.id)).toEqual(["side-card", "queue-strip"]);
    dismissSideQuestion();
    expect(doc.getElementById("side-card")).toBeNull();
  });
});
