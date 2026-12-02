/**
 * Round-1 review (lane UIA) of the memory line under an answer (H-51).
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { StubNode, stubDocument } from "../artifacts/viewer-dom-stub";
import { historyTurns, setRenderStoredStepImpl, type HistoryItem } from "./list";
import { resetMemoryNotes } from "./memoryNote";

function rule(css: string, selector: string): string {
  const at = css.indexOf(selector + "{");
  return at < 0 ? "" : css.slice(at, css.indexOf("}", at) + 1);
}

describe("a memory row shows its whole wording (R1-UIA-2)", () => {
  // The fact a person keeps or dismisses was one clipped line with the rest in
  // a `title`: about 20 characters on a 375 px phone (no tooltip there), and
  // a 53-character Chinese fact cut at 1280 px. Measured in a browser in the
  // commit; the fake DOM has no layout, so this pins the rule itself.
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "memoryNote.css"), "utf8").replace(
    /\s+/g,
    " ",
  );

  it("wraps the text instead of cutting it to one line", () => {
    const text = rule(css, ".mem-note-text");
    expect(text).not.toBe("");
    expect(text).not.toMatch(/white-space:\s*nowrap/);
    expect(text).not.toMatch(/text-overflow:\s*ellipsis/);
    expect(text).not.toMatch(/overflow:\s*hidden/);
    expect(text).toMatch(/overflow-wrap:\s*anywhere/);
  });

  it("on a phone the label takes its own line, so the buttons stay together beside the wording", () => {
    // With the text wrapping, a 375 px row put Keep on the first line and
    // Dismiss alone under the row (Chinese), or both under the label (English).
    const narrow = css.match(/@media \(max-width: ?(\d+)px\) ?\{([^@]*?\})\s*\}/g) || [];
    const phone = narrow.find((block) => /\.mem-note-what\{[^}]*flex-basis:\s*100%/.test(block));
    expect(phone).toBeTruthy();
    expect(Number(/max-width: ?(\d+)px/.exec(phone!)![1])).toBeGreaterThanOrEqual(420);
  });
});

describe("a Chinese memory label ends with the full-width colon (R1-UIA-6)", () => {
  // "已记下，待你确认:" -- the label's colon is drawn by CSS and was ASCII in
  // both languages. The fake DOM draws no pseudo-elements, so this pins the rule.
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "memoryNote.css"), "utf8");

  it("is '：' under <html lang=zh> and ':' otherwise", () => {
    expect(css).toMatch(/(^|\})\s*\.mem-note-what::after\{content:":"\}/);
    expect(css).toMatch(/html:lang\(zh\) \.mem-note-what::after\{content:"："\}/);
  });
});

describe("a settled row speaks the language it is drawn in (R1-UIA-4)", () => {
  // The page remembers how a row ended so a repaint does not offer Undo again.
  // It remembered the words, not what they meant: undo in English, switch to
  // Chinese, reopen the session, and the row read "Undone" in a Chinese page.
  let host: StubNode;
  const fetcher = vi.fn();

  beforeEach(async () => {
    resetStoreFields();
    resetMemoryNotes();
    await setLang("en");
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

  afterEach(async () => {
    setRenderStoredStepImpl(null);
    vi.unstubAllGlobals();
    await setLang("en");
  });

  const change = (id: string) => ({
    action: "remember",
    memory_id: id,
    project_id: "proj_q",
    by: "agent",
    before: null,
    after: { content: "Plates are read on the cold-room cycler.", block: "project" },
    reason: null,
    undo: { method: "DELETE", path: `/memory/${id}?project_id=proj_q`, body: null },
  });

  const item = (t: number, kind: string, v: Record<string, unknown>): HistoryItem =>
    ({ t, seq: t, kind, v: { created_at: t, ...v } }) as HistoryItem;

  /** Open the session: a fresh transcript drawn from the stored turn. */
  function open(): StubNode[] {
    host = new StubNode("div");
    host.page = true;
    host.attrs.id = "messages";
    const history = historyTurns();
    const at = host as unknown as ParentNode;
    history.add(item(1, "msg", { role: "user", content: "Analyse the plate.", message_id: "u1" }), at);
    history.add(item(2, "msg", { role: "assistant", content: "Two outliers.", message_id: "a2" }), at);
    for (const [t, id] of [
      [3, "mem_a"],
      [4, "mem_b"],
    ] as const) {
      const v = { step_id: "s-" + id, kind: "memory", title: "Remembered", status: "done", output: { memory: change(id) } };
      history.add(item(t, "step", v), at);
    }
    history.end();
    const turn = host.children.find((node) => node.classList.contains("assistant"));
    const note = turn?.children.find((node) => node.classList.contains("mem-note"));
    return note?.children || [];
  }

  const part = (row: StubNode, cls: string): string =>
    row.children.find((node) => node.classList.contains(cls))?.textContent || "";

  async function undo(row: StubNode): Promise<void> {
    row.children.find((node) => node.classList.contains("mem-note-btn"))!.onclick!();
    for (let i = 0; i < 6; i += 1) await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }

  it("an ending reached in English reads in Chinese once the session is reopened in Chinese", async () => {
    fetcher
      .mockImplementationOnce(() => Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })))
      .mockImplementationOnce(() =>
        Promise.resolve(new Response(JSON.stringify({ error: "no memory", code: "memory_not_found" }), { status: 404 })),
      );
    const [first, second] = open();
    await undo(first!);
    await undo(second!);
    expect(part(first!, "mem-note-what")).toBe("Undone");
    expect(part(second!, "mem-note-status")).toBe("This memory no longer exists.");

    await setLang("zh");
    const [again, gone] = open();
    expect(again!.dataset.state).toBe("undone");
    expect(part(again!, "mem-note-what")).toBe("已撤销");
    expect(gone!.dataset.state).toBe("gone");
    expect(part(gone!, "mem-note-what")).toBe("已记住");
    expect(part(gone!, "mem-note-status")).toBe("这条记忆已不存在。");
  });
});
