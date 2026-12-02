/**
 * H-86: a background job's end shows in the conversation.
 *
 * The server stores and streams a `background_exec` record (state, who
 * stopped it, how long it ran, the last line printed); the note says it in the
 * UI language, and a replayed event never draws a second note for one job.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { appendBackgroundNote, backgroundExecRecord, backgroundNoteText } from "./backgroundNote";

type Fake = {
  className: string;
  textContent: string;
  dataset: Record<string, string>;
  children: Fake[];
  appendChild(child: Fake): Fake;
  querySelectorAll(selector: string): Fake[];
};

function fake(): Fake {
  const node: Fake = {
    className: "",
    textContent: "",
    dataset: {},
    children: [],
    appendChild(child) {
      node.children.push(child);
      return child;
    },
    querySelectorAll(selector) {
      const name = selector.replace(/^\./, "");
      return node.children.filter((child) => child.className.split(" ").includes(name));
    },
  };
  return node;
}

let host: Fake;

beforeEach(() => {
  host = fake();
  vi.stubGlobal("document", {
    createElement: () => fake(),
    querySelector: (sel: string) => (sel === "#messages" ? host : null),
    querySelectorAll: () => [],
  });
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("zh");
});

const stopped = {
  exec_id: "exec-1",
  state: "stopped",
  stopped_by: "user",
  duration_ms: 218_000,
  last_line: "epoch 7 loss 0.21",
};

describe("H-86 background job note", () => {
  it("says what ended, who stopped it and how long it ran, in the UI language", async () => {
    await setLang("en");
    expect(backgroundNoteText(backgroundExecRecord(stopped)!)).toBe(
      "Background job stopped by you · after 3 min 38 s",
    );
    expect(backgroundNoteText(backgroundExecRecord({ exec_id: "e", state: "failed", duration_ms: 4000 })!)).toBe(
      "Background job failed · after 4 s",
    );
    await setLang("zh");
    expect(backgroundNoteText(backgroundExecRecord(stopped)!)).toBe("后台任务已被你停止 · 运行了 3 分 38 秒");
  });

  it("accepts only the closed vocabulary", () => {
    expect(backgroundExecRecord({ exec_id: "e", state: "running" })).toBeNull();
    expect(backgroundExecRecord(null)).toBeNull();
    expect(backgroundExecRecord({ exec_id: "e", state: "stopped", stopped_by: "x" })).toEqual({
      exec_id: "e",
      state: "stopped",
    });
  });

  it("draws one note per job with its last output line", async () => {
    await setLang("en");
    const row = appendBackgroundNote(stopped) as unknown as Fake;
    expect(row.className).toBe("bg-exec-note");
    expect(row.dataset.execId).toBe("exec-1");
    expect(row.children.map((c) => c.textContent)).toEqual([
      "Background job stopped by you · after 3 min 38 s",
      "Last output: epoch 7 loss 0.21",
    ]);
    expect(appendBackgroundNote(stopped)).toBeNull();
    expect(host.children).toHaveLength(1);
  });
});
