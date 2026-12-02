/**
 * H-51 (with the conversation halves of H-40 and H-45): when a turn noted or
 * changed a memory, one quiet line under its answer says what -- with Undo
 * for what is already stored (the agent's writes, corrections, deletions)
 * and Keep / Dismiss for what the capture proposed. A turn that noted
 * nothing gets no line, and a memory step is never a step card.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { currentId, historyContent, project } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { stream as liveStream } from "../../stores/stream";
import { StubNode, stubDocument } from "../artifacts/viewer-dom-stub";
import { historyTurns, setRenderStoredStepImpl, type HistoryItem } from "./list";
import {
  bindProposedMemories,
  isMemoryStep,
  loadProposedMemories,
  memoryChange,
  noteLiveMemoryStep,
  noteLiveProposedMemories,
  resetMemoryNotes,
} from "./memoryNote";

let host: StubNode;
const fetcher = vi.fn();

function response(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

beforeEach(async () => {
  resetStoreFields();
  resetMemoryNotes();
  await setLang("en");
  host = new StubNode("div");
  host.page = true;
  host.attrs.id = "messages";
  vi.stubGlobal("document", {
    ...stubDocument(),
    documentElement: new StubNode("html"),
    querySelector: (sel: string) => (sel === "#messages" ? host : null),
    querySelectorAll: () => [],
    getElementById: (id: string) => (id === "messages" ? host : null),
  });
  fetcher.mockReset();
  fetcher.mockImplementation(() => Promise.resolve(response({ ok: true })));
  vi.stubGlobal("fetch", fetcher);
});

afterEach(() => {
  setRenderStoredStepImpl(null);
  vi.unstubAllGlobals();
});

const remembered = {
  action: "remember",
  memory_id: "mem_g_1",
  project_id: "proj_q",
  by: "completion",
  before: null,
  after: { content: "Plates are read on the cold-room cycler.", block: "project" },
  reason: null,
  undo: { method: "DELETE", path: "/memory/mem_g_1?project_id=proj_q", body: null },
};

const corrected = {
  action: "update",
  memory_id: "mem_u_2",
  project_id: "global",
  by: "agent",
  before: { content: "Plots in R.", block: "preference" },
  after: { content: "Plots in Python.", block: "preference" },
  reason: "the reviewer said so",
  undo: {
    method: "PATCH",
    path: "/memory/mem_u_2?project_id=global",
    body: { content: "Plots in R.", block: "preference" },
  },
};

const forgot = {
  action: "forget",
  memory_id: "mem_a_3",
  project_id: "proj_q",
  by: "agent",
  before: { content: "Uses the old cycler.", block: "fact" },
  after: null,
  reason: null,
  undo: { method: "POST", path: "/memory/mem_a_3/restore?project_id=proj_q", body: null },
};

function step(id: string, change: unknown, t: number): HistoryItem {
  return {
    t,
    seq: t,
    kind: "step",
    v: { step_id: id, kind: "memory", title: "Remembered", status: "done", created_at: t, output: { memory: change } },
  };
}

function msg(role: string, content: string, t: number): HistoryItem {
  return { t, seq: t, kind: "msg", v: { role, content, created_at: t, message_id: role + t } };
}

const turns = (): StubNode[] => host.children.filter((node) => node.classList.contains("assistant"));
const noteOf = (turn: StubNode): StubNode | undefined => turn.children.find((n) => n.classList.contains("mem-note"));
const rows = (turn: StubNode): StubNode[] => noteOf(turn)?.children || [];
const part = (row: StubNode, cls: string): StubNode | undefined => row.children.find((n) => n.classList.contains(cls));
const buttons = (row: StubNode): string[] =>
  row.children.filter((n) => n.classList.contains("mem-note-btn")).map((n) => n.textContent);

async function settle(): Promise<void> {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("a reload draws the turn's memory changes under its answer", () => {
  it("one row per change after the answer, never a step card, and nothing for a turn that noted nothing", () => {
    const generic = vi.fn();
    setRenderStoredStepImpl(generic);
    const history = historyTurns();
    history.add(msg("user", "Analyse the plate.", 1), host as unknown as ParentNode);
    history.add(msg("assistant", "The plate shows two outliers.", 2), host as unknown as ParentNode);
    history.add(step("s-1", remembered, 3), host as unknown as ParentNode);
    history.add(step("s-2", corrected, 4), host as unknown as ParentNode);
    history.add(msg("user", "Thanks, and the controls?", 5), host as unknown as ParentNode);
    history.add(msg("assistant", "The controls are fine.", 6), host as unknown as ParentNode);
    history.end();

    expect(generic).not.toHaveBeenCalled();
    const [first, second] = turns();
    expect(first && second).toBeTruthy();
    // After the answer, before the turn's action row.
    const kids = first!.children.map((n) => n.className);
    const at = kids.findIndex((name) => name.includes("mem-note"));
    expect(at).toBeGreaterThan(kids.findIndex((name) => name === "md"));
    expect(kids.slice(at + 1).every((name) => name.includes("msg-actions"))).toBe(true);
    expect(rows(first!).map((row) => part(row, "mem-note-what")?.textContent)).toEqual([
      "Remembered",
      "Corrected a memory",
    ]);
    expect(part(rows(first!)[0]!, "mem-note-text")?.textContent).toBe("Plates are read on the cold-room cycler.");
    expect(part(rows(first!)[1]!, "mem-note-text")?.textContent).toBe("Plots in Python. (every project)");
    expect(part(rows(first!)[1]!, "mem-note-text")?.title).toContain("Before: Plots in R.");
    expect(buttons(rows(first!)[0]!)).toEqual(["Undo"]);
    expect(noteOf(second!)).toBeUndefined();
  });

  it("says it in the UI language", async () => {
    await setLang("zh");
    const history = historyTurns();
    history.add(msg("user", "分析这块板。", 1), host as unknown as ParentNode);
    history.add(msg("assistant", "有两个离群点。", 2), host as unknown as ParentNode);
    history.add(step("s-3", forgot, 3), host as unknown as ParentNode);
    history.end();
    const row = rows(turns()[0]!)[0]!;
    expect(part(row, "mem-note-what")?.textContent).toBe("已忘记");
    expect(buttons(row)).toEqual(["撤销"]);
  });
});

describe("Undo sends the change's own undo request", () => {
  function live(): StubNode {
    const wrap = new StubNode("div");
    wrap.className = "msg assistant";
    host.appendChild(wrap);
    liveStream.value = { wrap } as unknown as typeof liveStream.value;
    return wrap;
  }

  it("remember -> DELETE, update -> PATCH with the old wording, forget -> POST restore", async () => {
    const wrap = live();
    expect(noteLiveMemoryStep({ step_id: "s-1", status: "done", output: { memory: remembered } })).toBe(true);
    expect(noteLiveMemoryStep({ step_id: "s-2", status: "done", output: { memory: corrected } })).toBe(true);
    expect(noteLiveMemoryStep({ step_id: "s-3", status: "done", output: { memory: forgot } })).toBe(true);
    // A replayed update does not add a second row.
    expect(noteLiveMemoryStep({ step_id: "s-1", status: "done", output: { memory: remembered } })).toBe(true);
    expect(rows(wrap)).toHaveLength(3);

    for (const row of rows(wrap)) {
      row.children.find((n) => n.classList.contains("mem-note-btn"))!.onclick!();
      await settle();
    }
    const sent = fetcher.mock.calls.map(([url, init]) => [
      String(url).replace(/^.*\/api\/v1/, ""),
      (init as RequestInit).method,
      (init as RequestInit).body ?? null,
    ]);
    expect(sent).toEqual([
      ["/memory/mem_g_1?project_id=proj_q", "DELETE", null],
      ["/memory/mem_u_2?project_id=global", "PATCH", JSON.stringify({ content: "Plots in R.", block: "preference" })],
      ["/memory/mem_a_3/restore?project_id=proj_q", "POST", null],
    ]);
    expect(rows(wrap).map((row) => row.dataset.state)).toEqual(["undone", "undone", "undone"]);
    expect(rows(wrap).every((row) => buttons(row).length === 0)).toBe(true);
    expect(part(rows(wrap)[0]!, "mem-note-what")?.textContent).toBe("Undone");
  });

  it("a memory already gone ends the row with a line, and a failed undo can be tried again", async () => {
    const wrap = live();
    noteLiveMemoryStep({ step_id: "s-1", output: { memory: remembered } });
    fetcher.mockImplementationOnce(() =>
      Promise.resolve(response({ error: "no memory", code: "memory_not_found" }, 404)),
    );
    rows(wrap)[0]!.children.find((n) => n.classList.contains("mem-note-btn"))!.onclick!();
    await settle();
    expect(rows(wrap)[0]!.dataset.state).toBe("gone");
    expect(part(rows(wrap)[0]!, "mem-note-status")?.textContent).toBe("This memory no longer exists.");

    noteLiveMemoryStep({ step_id: "s-2", output: { memory: corrected } });
    fetcher.mockImplementationOnce(() => Promise.resolve(response({ error: "boom", code: "internal" }, 500)));
    const row = rows(wrap)[1]!;
    row.children.find((n) => n.classList.contains("mem-note-btn"))!.onclick!();
    await settle();
    expect(row.dataset.state).toBeUndefined();
    expect(part(row, "mem-note-status")?.classList.contains("err")).toBe(true);
    expect(buttons(row)).toEqual(["Undo"]);
  });

  it("sends nothing but a memory undo: any other request is not offered", () => {
    const forged = { ...remembered, undo: { method: "DELETE", path: "/projects/proj_q", body: null } };
    expect(memoryChange(forged)?.undo).toBeNull();
    const wrongVerb = { ...remembered, undo: { method: "POST", path: "/memory/mem_g_1?project_id=proj_q", body: null } };
    expect(memoryChange(wrongVerb)?.undo).toBeNull();
    const wrap = live();
    noteLiveMemoryStep({ step_id: "s-9", output: { memory: forged } });
    expect(buttons(rows(wrap)[0]!)).toEqual([]);
  });

  it("the live `step` of a memory change draws no step card; its update draws the row", async () => {
    const { onEvent, resetWsHandlers } = await import("../ws/registry");
    const { registerSendHandlers, resetSendHandlers } = await import("../send/handlers");
    resetWsHandlers();
    resetSendHandlers();
    registerSendHandlers();
    try {
      currentId.value = "f-1";
      const wrap = live();
      onEvent({ type: "step", frame_id: "f-1", step_id: "s-5", kind: "memory", title: "Remembered", input: {}, status: "running" });
      expect(host.querySelectorAll(".step")).toHaveLength(0);
      onEvent({ type: "step_update", frame_id: "f-1", step_id: "s-5", status: "done", output: { memory: remembered } });
      expect(host.querySelectorAll(".step")).toHaveLength(0);
      expect(rows(wrap).map((row) => row.dataset.key)).toEqual(["step:s-5"]);
    } finally {
      resetWsHandlers();
      resetSendHandlers();
    }
  });

  it("an update that is not a memory change is left to the step cards", () => {
    live();
    expect(noteLiveMemoryStep({ step_id: "s-4", status: "done", output: { artifacts: [] } })).toBe(false);
    expect(isMemoryStep({ kind: "memory" })).toBe(true);
    expect(isMemoryStep({ kind: "search" })).toBe(false);
  });
});

describe("what the capture proposed: Keep and Dismiss", () => {
  const proposal = {
    type: "memory_proposed",
    frame_id: "f-1",
    memories: [
      { memory_id: "mem_a_7", project_id: "global", block: "preference", content: "Wants English labels.", status: "pending" },
      { memory_id: "mem_a_8", project_id: "proj_q", block: "fact", content: "The cycler is a CFX96.", status: "pending" },
      // Not put to the person yet (H-42).
      { memory_id: "mem_a_9", project_id: "global", block: "user", content: "Works in biology.", status: "held" },
    ],
  };

  function finishedTurn(): StubNode {
    const wrap = new StubNode("div");
    wrap.className = "msg assistant";
    const actions = new StubNode("div");
    actions.className = "msg-actions";
    wrap.appendChild(actions);
    host.appendChild(wrap);
    return wrap;
  }

  it("lists the pending rows under the answer and decides each with its own scope", async () => {
    const wrap = finishedTurn();
    expect(noteLiveProposedMemories(proposal)).toBe(2);
    expect(noteLiveProposedMemories(proposal)).toBe(0);
    expect(wrap.children.map((n) => n.className)).toEqual(["mem-note", "msg-actions"]);
    const [kept, dismissed] = rows(wrap);
    expect(part(kept!, "mem-note-what")?.textContent).toBe("Noted, needs your OK");
    expect(buttons(kept!)).toEqual(["Keep", "Dismiss"]);

    kept!.children.find((n) => n.textContent === "Keep")!.onclick!();
    await settle();
    dismissed!.children.find((n) => n.textContent === "Dismiss")!.onclick!();
    await settle();
    expect(fetcher.mock.calls.map(([url, init]) => [String(url).replace(/^.*\/api\/v1/, ""), (init as RequestInit).method])).toEqual([
      ["/memory/mem_a_7/confirm?project_id=global", "POST"],
      ["/memory/mem_a_8/dismiss?project_id=proj_q", "POST"],
    ]);
    expect([kept!.dataset.state, dismissed!.dataset.state]).toEqual(["kept", "dismissed"]);
    expect(part(kept!, "mem-note-what")?.textContent).toBe("Kept");
  });

  it("a proposal a later capture reworded shows the wording Keep would keep", async () => {
    const wrap = finishedTurn();
    noteLiveProposedMemories(proposal);
    const [first, second] = rows(wrap);
    // The person kept the first before the later event arrived.
    first!.children.find((n) => n.textContent === "Keep")!.onclick!();
    await settle();
    const later = {
      type: "memory_proposed",
      frame_id: "f-1",
      memories: [
        { memory_id: "mem_a_7", project_id: "global", block: "preference", content: "Wants British English labels.", status: "pending" },
        { memory_id: "mem_a_8", project_id: "proj_q", block: "fact", content: "The cycler is the cold-room CFX96.", status: "pending" },
      ],
    };
    expect(noteLiveProposedMemories(later)).toBe(0);
    expect(rows(wrap)).toHaveLength(2);
    // Decided: left as the person kept it. Undecided: the stored wording.
    expect(part(first!, "mem-note-text")?.textContent).toBe("Wants English labels. (every project)");
    expect(part(second!, "mem-note-text")?.textContent).toBe("The cycler is the cold-room CFX96.");
    expect(part(second!, "mem-note-text")?.title).toBe("The cycler is the cold-room CFX96.");
    expect(buttons(second!)).toEqual(["Keep", "Dismiss"]);
  });

  it("a proposal decided elsewhere says so instead of failing", async () => {
    const wrap = finishedTurn();
    noteLiveProposedMemories(proposal);
    fetcher.mockImplementationOnce(() =>
      Promise.resolve(response({ error: "not pending", code: "memory_not_pending" }, 409)),
    );
    const row = rows(wrap)[0]!;
    row.children.find((n) => n.textContent === "Keep")!.onclick!();
    await settle();
    expect(row.dataset.state).toBe("decided");
    expect(part(row, "mem-note-status")?.textContent).toBe("Already decided in Settings → Memory.");
  });

  it("a reopened session reads its open proposals and shows them under the newest answer", async () => {
    project.value = "proj_q";
    const older = finishedTurn();
    const newest = finishedTurn();
    const open = new StubNode("div");
    open.className = "msg assistant"; // a turn with no answer yet: no action row
    host.appendChild(open);
    fetcher.mockImplementation(() => Promise.resolve(response({ project_id: "proj_q", pending: proposal.memories, held: [] })));
    expect(await loadProposedMemories("f-1", () => true)).toBe(2);
    expect(String(fetcher.mock.calls[0]![0])).toMatch(/\/memory\/pending\?project_id=proj_q&frame_id=f-1$/);
    expect(noteOf(older)).toBeUndefined();
    expect(noteOf(open)).toBeUndefined();
    expect(rows(newest)).toHaveLength(2);
  });

  it("each committed transcript read asks again, once the read is the open session's", async () => {
    project.value = "proj_q";
    currentId.value = "f-1";
    finishedTurn();
    fetcher.mockImplementation(() => Promise.resolve(response({ pending: [], held: [] })));
    const unbind = bindProposedMemories();
    try {
      historyContent.value = { fid: "f-1", messages: [], steps: [] };
      await settle();
      historyContent.value = { fid: "f-other", messages: [], steps: [] };
      await settle();
      expect(fetcher.mock.calls.map(([url]) => String(url).replace(/^.*\/api\/v1/, ""))).toEqual([
        "/memory/pending?project_id=proj_q&frame_id=f-1",
      ]);
    } finally {
      unbind();
    }
  });
});
