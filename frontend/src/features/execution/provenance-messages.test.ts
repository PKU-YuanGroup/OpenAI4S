/**
 * G-56: Provenance → Messages says the platform's progress lines in the UI
 * language, as the conversation does, so the two views agree.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { dockArtifact } from "../../stores/artifacts";
import { provMode, provSub } from "../../stores/ui";
import type { ArtifactRow } from "../artifacts/types";
import { PROGRESS_COPY } from "../messages/progress";
import { fetchRecentMessages } from "../sessions/messages";
import { renderProvenanceInto } from "./provenance";

vi.mock("../artifacts/ui", () => ({ addOpenTab: vi.fn(), setActiveTab: vi.fn() }));
vi.mock("../notebook/Notebook", () => ({ renderNotebook: vi.fn(), cellNode: vi.fn() }));
vi.mock("../sessions/messages", () => ({ fetchRecentMessages: vi.fn() }));
// The rendered markdown is the text it was given, so the test reads what was said.
vi.mock("../md/render", () => ({ renderMd: (text: string) => text }));

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  onclick: (() => void) | null = null;
  attributes: Record<string, string> = {};
  parentElement: Node | null = null;
  tagName = "DIV";
  classList = { add: vi.fn(), remove: vi.fn() };
  set innerHTML(html: string) {
    this.children = [];
    this.textContent = html;
  }
  setAttribute(key: string, value: string) {
    this.attributes[key] = value;
  }
  getAttribute(key: string) {
    return this.attributes[key] ?? null;
  }
  appendChild(child: Node) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  querySelectorAll() {
    return this.children;
  }
}

function walk(node: Node): Node[] {
  return [node, ...node.children.flatMap(walk)];
}

function rows(root: Node): Array<{ role: string; body: string }> {
  return walk(root)
    .filter((node) => /^prov-msg /.test(node.className))
    .map((row) => ({
      role: walk(row).find((node) => node.className === "prov-msg-role")?.textContent || "",
      body: walk(row).find((node) => node.className.includes("prov-msg-b"))?.textContent || "",
    }));
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  resetStoreFields();
  currentId.value = "s-1";
  vi.clearAllMocks();
  // A language switch repaints the page's static labels too.
  vi.stubGlobal("document", {
    createElement: () => new Node(),
    getElementById: () => null,
    querySelectorAll: () => [],
    documentElement: { lang: "", setAttribute: () => {} },
  });
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

describe("Provenance → Messages in the UI language (G-56)", () => {
  it("says a stored Chinese progress line in English, and the model's words and the user's as written", async () => {
    await setLang("en");
    vi.mocked(fetchRecentMessages).mockResolvedValue({
      messages: [
        { role: "user", content: "分析这些孔板" },
        { role: "assistant", content: PROGRESS_COPY.zh.inspect },
        { role: "assistant", content: "孔板 3 有边缘效应。" },
      ],
    } as never);
    const art = { id: "a-1", root_frame_id: "s-1" } as ArtifactRow;
    dockArtifact.value = art;
    provMode.value = true;
    provSub.value = "messages";
    const root = new Node();
    renderProvenanceInto(root as unknown as HTMLElement, art);
    await settle();
    expect(rows(root)).toEqual([
      { role: "User", body: "分析这些孔板" },
      { role: "Assistant", body: PROGRESS_COPY.en.inspect },
      { role: "Assistant", body: "孔板 3 有边缘效应。" },
    ]);
  });

  it("labels the roles and says an English progress line in Chinese in a Chinese UI", async () => {
    await setLang("zh");
    vi.mocked(fetchRecentMessages).mockResolvedValue({
      messages: [{ role: "assistant", content: PROGRESS_COPY.en.inspect }],
    } as never);
    const art = { id: "a-2", root_frame_id: "s-1" } as ArtifactRow;
    dockArtifact.value = art;
    provMode.value = true;
    provSub.value = "messages";
    const root = new Node();
    renderProvenanceInto(root as unknown as HTMLElement, art);
    await settle();
    expect(rows(root)).toEqual([{ role: "助手", body: PROGRESS_COPY.zh.inspect }]);
  });
});
