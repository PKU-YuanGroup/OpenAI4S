/**
 * R1-UIC-14: when a sub-agent ends, the background cells it left running are
 * stopped and its result lists them (`background_stopped`). The delegation
 * card and the sub-agent page said nothing about it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class El {
  tagName: string;
  classes = new Set<string>();
  children: El[] = [];
  parentNode: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, unknown> = {};
  id = "";
  title = "";
  onclick: ((event?: unknown) => unknown) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.classes.add(n)),
    contains: (name: string) => this.classes.has(name),
  };
  set className(value: string) {
    this.classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join(" ") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  appendChild(child: El): El {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  setAttribute(): void {}
}

vi.mock("./dom", () => ({
  $: () => null,
  el: (tag: string, className?: string | null, text?: string | null) => {
    const node = new El(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  },
  enableComposer: vi.fn(),
  setTitle: () => {},
  framePath: (fid: string) => "/frames/" + fid,
}));
vi.mock("./icon", () => ({ iconEl: () => new El("svg") }));
vi.mock("../artifacts/ui", () => ({ applyArtifactDeepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));

import { setLang } from "../../i18n/runtime";
import { childDetailRows } from "../send/delegationCard";
import { buildSubagentPage, type SubagentPage } from "./subagent";

beforeEach(() => {
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
  });
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

const CHILD = { task_status: "completed", summary: "Wrote kid_out.csv.", background_stopped: ["exec-1", "exec-2"] };

function page(result: Record<string, unknown>): string {
  const body: SubagentPage = {
    frame_id: "f-kid",
    parent: { frame_id: "f-root", title: "Parent" },
    brief: "Run sim.py.",
    result,
    cells: [],
    steps: [],
    artifacts: [],
  };
  return (buildSubagentPage(body) as unknown as El).textContent;
}

describe("background cells stopped when a sub-agent ended (R1-UIC-14)", () => {
  it("the delegation card's details say how many, in the Stop hint's words", async () => {
    expect(childDetailRows(CHILD)).toContainEqual(["kvBackground", "Ended, and stopped 2 background cell(s) it started"]);
    await setLang("zh");
    expect(childDetailRows(CHILD)).toContainEqual(["kvBackground", "已结束，并停止了它启动的 2 个后台任务"]);
  });

  it("the sub-agent page says it once, under the result", () => {
    const text = page(CHILD);
    expect(text.split("Ended, and stopped 2 background cell(s) it started").length - 1).toBe(1);
    expect(text).toContain("Wrote kid_out.csv.");
  });

  it("says nothing when the result has no such list (an older daemon, or none stopped)", () => {
    for (const value of [undefined, [], "exec-1"]) {
      const child = { ...CHILD, background_stopped: value };
      expect(childDetailRows(child).some(([key]) => key === ("kvBackground" as never))).toBe(false);
      expect(page(child)).not.toContain("background cell");
    }
  });
});
