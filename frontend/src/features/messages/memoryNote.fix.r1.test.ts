// R1-UIC-16: a proposed correction carries `replaces` (`memory_id`, `content`:
// the memory in effect it would replace, R1-MEM-12). The row under the answer
// says old -> new, as text, and after Keep it says which memory was replaced
// (`replaced` in the confirm answer).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { StubNode, stubDocument } from "../artifacts/viewer-dom-stub";
import { noteLiveProposedMemories, proposedMemories, resetMemoryNotes } from "./memoryNote";

let host: StubNode;
const fetcher = vi.fn();
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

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
  vi.stubGlobal("fetch", fetcher);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function settle(): Promise<void> {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function finishedTurn(): StubNode {
  const wrap = new StubNode("div");
  wrap.className = "msg assistant";
  const actions = new StubNode("div");
  actions.className = "msg-actions";
  wrap.appendChild(actions);
  host.appendChild(wrap);
  return wrap;
}

const rows = (turn: StubNode): StubNode[] =>
  turn.children.find((n) => n.classList.contains("mem-note"))?.children || [];
const part = (row: StubNode, cls: string): StubNode | undefined => row.children.find((n) => n.classList.contains(cls));

const OLD = "Aligns reads to <b>hg19</b>.";
const NEW = "Aligns reads to hg38.";
const event = {
  type: "memory_proposed",
  frame_id: "f-1",
  memories: [
    {
      memory_id: "mem_fix",
      project_id: "proj_q",
      block: "fact",
      content: NEW,
      status: "pending",
      replaces: { memory_id: "mem_old", content: OLD },
    },
    { memory_id: "mem_new", project_id: "proj_q", block: "fact", content: "The cycler is a CFX96.", status: "pending" },
  ],
};

describe("R1-UIC-16: a proposed correction under the answer", () => {
  it("reads `replaces`, and only a complete one", () => {
    const [fix, plain] = proposedMemories(event.memories);
    expect(fix!.replaces).toEqual({ memory_id: "mem_old", content: OLD });
    expect(plain!.replaces).toBeNull();
    expect(proposedMemories([{ ...event.memories[0], replaces: { memory_id: "mem_old" } }])[0]!.replaces).toBeNull();
  });

  it("says old -> new as text, and after Keep which memory was replaced", async () => {
    const wrap = finishedTurn();
    expect(noteLiveProposedMemories(event)).toBe(2);
    const [fix, plain] = rows(wrap);
    expect(part(fix!, "mem-note-what")?.textContent).toBe("Correction, needs your OK");
    expect(part(fix!, "mem-note-text")?.textContent).toBe(`${OLD} → ${NEW}`);
    expect(part(plain!, "mem-note-what")?.textContent).toBe("Noted, needs your OK");
    expect(part(plain!, "mem-note-text")?.textContent).toBe("The cycler is a CFX96.");

    fetcher.mockImplementationOnce(() =>
      Promise.resolve(
        response({ memory_id: "mem_fix", status: "confirmed", content: NEW, replaced: { memory_id: "mem_old", content: OLD } }),
      ),
    );
    fix!.children.find((n) => n.textContent === "Keep")!.onclick!();
    await settle();
    expect(String(fetcher.mock.calls[0]![0])).toMatch(/\/memory\/mem_fix\/confirm\?project_id=proj_q$/);
    expect(fix!.dataset.state).toBe("kept");
    expect(part(fix!, "mem-note-status")?.textContent).toBe(`Replaced: ${OLD}`);

    // A plain Keep (no `replaced` in the answer) says nothing more.
    fetcher.mockImplementationOnce(() => Promise.resolve(response({ memory_id: "mem_new", status: "confirmed" })));
    plain!.children.find((n) => n.textContent === "Keep")!.onclick!();
    await settle();
    expect(plain!.dataset.state).toBe("kept");
    expect(part(plain!, "mem-note-status")?.textContent).toBe("");
  });

  it("says it in Chinese too", async () => {
    await setLang("zh");
    const wrap = finishedTurn();
    noteLiveProposedMemories(event);
    const [fix] = rows(wrap);
    expect(part(fix!, "mem-note-what")?.textContent).toBe("更正，待你确认");
    fetcher.mockImplementationOnce(() => Promise.resolve(response({ replaced: { memory_id: "mem_old", content: OLD } })));
    fix!.children.find((n) => n.textContent === "保留")!.onclick!();
    await settle();
    expect(part(fix!, "mem-note-status")?.textContent).toBe(`已替换：${OLD}`);
  });
});
