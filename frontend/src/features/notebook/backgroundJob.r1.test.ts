/**
 * Round-1 review (lane UIA): a background job's Notebook row reads as that
 * job wherever a Cell row is drawn (R1-UIA-10).
 *
 * A finished `host.exec_background` job is stored as an `execution_log` row
 * too (TEAM-11: kernel "python — background", the job id as its cell id, the
 * job's whole run as its wall time). The Notebook and the Execution Log tab
 * headed it "Python [2]", the provenance view said "produced by cell 2", and a
 * reopened conversation drew it as "Analysis · cell 2" and counted it in "ran
 * 2 cells" although live the conversation shows the job only as its end note.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { chatCells } from "../messages/cellCard";
import { backgroundJob, backgroundJobProducedBy, cellHeadLabel } from "./backgroundJob";
import { cellNode } from "./Notebook";
import type { NotebookCell } from "./types";

const job = {
  producing_cell_id: "exec-58de10b3906b",
  kernel_id: "python — background",
  language: "python",
  cell_index: 2,
  origin: "agent",
  status: "ok",
  source: "import time\ntime.sleep(3)",
  started_at: 1_796_245_000_000,
};
const cell = { ...job, producing_cell_id: "c-1", kernel_id: "python", cell_index: 1 };

class FakeEl {
  children: FakeEl[] = [];
  className = "";
  textContent = "";
  innerHTML = "";
  open = false;
  attributes: Record<string, string> = {};
  constructor(public tagName: string) {}
  setAttribute(key: string, value: string): void {
    this.attributes[key] = value;
  }
  appendChild(child: FakeEl): FakeEl {
    this.children.push(child);
    return child;
  }
  addEventListener(): void {}
}
function walk(node: FakeEl): FakeEl[] {
  return [node, ...node.children.flatMap(walk)];
}

afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("en");
});

describe("a background job's row (R1-UIA-10)", () => {
  beforeEach(async () => {
    await setLang("en");
  });

  it("is told by both marks: the background kernel and a job id", () => {
    expect(backgroundJob(job)).toEqual({ id: "exec-58de10b3906b", state: "completed" });
    // A conda env named "background": same kernel id, an ordinary cell.
    expect(backgroundJob({ ...cell, kernel_id: "python — background" })).toBeNull();
    expect(backgroundJob(cell)).toBeNull();
    expect(backgroundJob({ ...job, status: "error" })?.state).toBe("failed");
    expect(backgroundJob({ ...job, status: "interrupted" })?.state).toBe("stopped");
    expect(backgroundJob({ ...job, status: "running" })?.state).toBe("running");
  });

  it("heads its Notebook cell with the job and how it ended, in the UI language", async () => {
    expect(cellHeadLabel(job)).toBe("Python [2] · background job exec-58de10b3906b · completed");
    expect(cellHeadLabel(cell)).toBe("Python [1]");
    expect(backgroundJobProducedBy(backgroundJob({ ...job, status: "error" })!)).toBe(
      "produced by background job exec-58de10b3906b · failed",
    );
    await setLang("zh");
    expect(cellHeadLabel(job)).toBe("Python [2] · 后台任务 exec-58de10b3906b · 已完成");
    expect(backgroundJobProducedBy(backgroundJob(job)!)).toBe("由后台任务 exec-58de10b3906b 生成 · 已完成");
  });

  it("the Execution Log tab's cell says so too", () => {
    vi.stubGlobal("document", { createElement: (tag: string) => new FakeEl(tag) });
    const node = cellNode(job as unknown as NotebookCell) as unknown as FakeEl;
    const lang = walk(node).find((n) => n.className === "oc-lang");
    expect(lang && walk(lang).map((n) => n.textContent).join("")).toBe(
      "Python [2] · background job exec-58de10b3906b · completed",
    );
    const plain = cellNode(cell as unknown as NotebookCell) as unknown as FakeEl;
    const plainLang = walk(plain).find((n) => n.className === "oc-lang");
    expect(plainLang && walk(plainLang).map((n) => n.textContent).join("")).toBe("Python [1]");
  });

  it("is not a Cell card in the conversation, which shows the job as its end note", () => {
    expect(chatCells([cell, job]).map((c) => c.producing_cell_id)).toEqual(["c-1"]);
  });
});
