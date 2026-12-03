/**
 * R1-UIC-17: the sub-agent page listed the files of the whole child only.
 * Under each cell it now says the files that cell wrote, from the child's
 * `GET /frames/{id}/execution-log` (read once, beside the page), the way the
 * execution log does (execution/wrote.ts): a saved file opens its exact
 * artifact version, an unsaved one is plain text that says so.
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
  type = "";
  onclick: ((event?: unknown) => unknown) | null = null;
  inserted: El | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.classes.add(n)),
    remove: (...names: string[]) => names.forEach((n) => this.classes.delete(n)),
    contains: (name: string) => this.classes.has(name),
  };
  set className(value: string) {
    this.classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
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
  // The Wrote row repaints itself with this since R1-UIB-13 ("+N more").
  replaceChildren(...nodes: El[]): void {
    this.children = [];
    nodes.forEach((child) => this.appendChild(child));
  }
  insertBefore(child: El): El {
    this.inserted = child;
    return child;
  }
  setAttribute(): void {}
  remove(): void {}
}

const holder = new El("main");
const messages = holder.appendChild(new El("div"));
const mocks = vi.hoisted(() => ({ deepLink: vi.fn(async () => {}), dockOpen: vi.fn() }));

vi.mock("./dom", () => ({
  $: (sel: string) => (sel === "#messages" ? messages : null),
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
vi.mock("../artifacts/ui", () => ({ applyArtifactDeepLink: mocks.deepLink, dockOpen: mocks.dockOpen }));

import { setLang } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { buildSubagentPage, checkSubagentPage, type SubagentPage } from "./subagent";

const PAGE: SubagentPage = {
  frame_id: "f-kid",
  parent: { frame_id: "f-root", title: "Parent" },
  brief: "Run sim.py.",
  result: { task_status: "completed", summary: "Done." },
  cells: [
    { cell_index: 1, status: "ok", code: "import pandas", stdout: "" },
    { cell_index: 2, status: "ok", code: "df.to_csv('kid_out.csv')", stdout: "" },
  ],
  steps: [],
  artifacts: [{ filename: "kid_out.csv", artifact_id: "art-1", version_id: "ver-1" }],
};

const LOG = {
  kernels: ["python"],
  entries: [
    { producing_cell_id: "cell-a", cell_index: 1, files_written: [], figures: [], output_artifacts: [] },
    {
      producing_cell_id: "cell-b",
      cell_index: 2,
      files_written: ["kid_out.csv"],
      figures: ["plot.png"],
      output_artifacts: [{ filename: "kid_out.csv", artifact_id: "art-1", version_id: "ver-1" }],
    },
  ],
};

function all(node: El, out: El[] = []): El[] {
  out.push(node);
  node.children.forEach((child) => all(child, out));
  return out;
}

const fetcher = vi.fn();

beforeEach(() => {
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
  });
  fetcher.mockReset();
  mocks.deepLink.mockClear();
  vi.stubGlobal("fetch", fetcher);
  holder.inserted = null;
});

afterEach(async () => {
  vi.unstubAllGlobals();
  currentId.value = null;
  await setLang("en");
});

describe("the files each cell of a sub-agent wrote (R1-UIC-17)", () => {
  it("reads the page and the execution log once, and says the files under the cell that wrote them", async () => {
    fetcher.mockImplementation(async (url: string) =>
      new Response(JSON.stringify(url.endsWith("/execution-log") ? LOG : PAGE), { status: 200 }),
    );
    currentId.value = "f-kid";
    await checkSubagentPage("f-kid");
    expect(fetcher.mock.calls.map(([url]) => String(url).replace(/^.*\/api\/v1/, "")).sort()).toEqual([
      "/frames/f-kid/execution-log",
      "/frames/f-kid/subagent",
    ]);
    const view = holder.inserted!;
    expect(view).toBeTruthy();
    const nodes = all(view);
    const rows = nodes.filter((node) => node.classes.has("nb-exec-wrote"));
    expect(rows).toHaveLength(1);
    expect(rows[0]!.textContent).toBe("Wrote:kid_out.csv, plot.png");
    // Under cell 2, not cell 1: the row follows that cell's box.
    const steps = rows[0]!.parentNode!;
    const order = steps.children.map((node) => (node.classes.has("nb-exec-wrote") ? "wrote" : node.textContent.slice(0, 6)));
    expect(order).toEqual(["Steps", "Cell 1", "Cell 2", "wrote"]);

    const saved = rows[0]!.children.find((node) => node.tagName === "BUTTON")!;
    expect(saved.textContent).toBe("kid_out.csv");
    saved.onclick!();
    expect(mocks.deepLink).toHaveBeenCalledWith({ artifactId: "art-1", versionId: "ver-1" });
    const unsaved = rows[0]!.children.find((node) => node.classes.has("unsaved"))!;
    expect(unsaved.tagName).toBe("SPAN");
    expect(unsaved.textContent).toBe("plot.png");
    expect(unsaved.title).toBe("plot.png was not saved as an artifact");

    // The page-level file list is as it was.
    expect(nodes.filter((node) => node.classes.has("subagent-file")).map((node) => node.textContent)).toEqual([
      "kid_out.csv",
    ]);
  });

  it("without an execution log the page is as before", async () => {
    fetcher.mockImplementation(async (url: string) =>
      url.endsWith("/execution-log")
        ? new Response(JSON.stringify({ error: "not found" }), { status: 404 })
        : new Response(JSON.stringify(PAGE), { status: 200 }),
    );
    currentId.value = "f-kid";
    await checkSubagentPage("f-kid");
    const view = holder.inserted!;
    expect(view).toBeTruthy();
    expect(all(view).some((node) => node.classes.has("nb-exec-wrote"))).toBe(false);
    expect(all(buildSubagentPage(PAGE) as unknown as El).some((node) => node.classes.has("nb-exec-wrote"))).toBe(false);
  });
});
