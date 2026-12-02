/**
 * H-32: while the model thinks, the status row shows a status word and the
 * elapsed time; its reasoning is behind a button, not streamed into the row.
 *
 * The row used to stream the tail of the model's reasoning, which in a
 * Chinese session was English fragments ("…confirmed that one T2 IL6 sample
 * has a comma decimal…").
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { running } from "../../stores/stream";
import { messages, onEvent, setupTranscript, teardownTranscript } from "./fakeDom.testkit";
import { bindTurnStatus, resetTurnStatus } from "./turnStatus";

const row = (): HTMLElement | null => messages().querySelector(".turn-status");
const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
const detail = (): string => row()?.querySelector(".ts-detail")?.textContent || "";
const summary = (): HTMLElement => row()?.querySelector(".ts-summary") as HTMLElement;
const toggle = (): HTMLElement & { onclick: () => void } =>
  row()?.querySelector(".ts-reason") as HTMLElement & { onclick: () => void };

/** What a reader sees in the row: every part that is not hidden. */
function visibleText(): string {
  const node = row();
  if (!node) return "";
  return Array.from(node.children)
    .filter((kid) => !(kid as HTMLElement).hidden)
    .map((kid) => kid.textContent || "")
    .join(" ");
}

const thinking = (text: string): Record<string, unknown> => ({
  type: "model_wait",
  root_frame_id: "f-1",
  frame_id: "f-1",
  state: "thinking",
  summary: text,
});

const REASONING = "confirmed that one T2 IL6 sample has a comma decimal";

beforeEach(async () => {
  await setupTranscript();
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  vi.stubGlobal("hint", (text: string) => {
    (document.getElementById("composer-hint") as HTMLElement).textContent = text || "";
  });
  bindTurnStatus();
});

afterEach(async () => {
  resetTurnStatus();
  vi.useRealTimers();
  teardownTranscript();
  await setLang("en");
});

describe("the thinking row (H-32)", () => {
  it("shows a status word and the time, and keeps the reasoning closed", async () => {
    await setLang("zh");
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    vi.advanceTimersByTime(5_000);
    onEvent(thinking(REASONING));
    expect(label()).toBe("模型正在思考");
    expect(detail()).toBe("已 5 秒");
    // Not streamed into the row: only behind its button.
    expect(visibleText()).not.toContain(REASONING);
    expect(summary().hidden).toBe(true);
    expect(toggle().hidden).toBe(false);
    expect(toggle().textContent).toBe("查看思考过程");
    expect(toggle().getAttribute("aria-expanded")).toBe("false");
    expect(toggle().getAttribute("aria-controls")).toBe(summary().id);
    // The next line arrives: still closed.
    onEvent(thinking("Residuals favour the four-parameter fit"));
    expect(visibleText()).not.toContain("Residuals");
  });

  it("opens and closes on the reader's click, and closes again for the next turn", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(thinking(REASONING));
    toggle().onclick();
    expect(summary().hidden).toBe(false);
    expect(summary().textContent).toBe(REASONING);
    expect(toggle().textContent).toBe("Hide reasoning");
    expect(toggle().getAttribute("aria-expanded")).toBe("true");
    toggle().onclick();
    expect(summary().hidden).toBe(true);
    toggle().onclick();
    // The turn ends; the next one thinks again: closed by default.
    running.value = false;
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(thinking("A new thought"));
    expect(summary().hidden).toBe(true);
    expect(toggle().textContent).toBe("Show reasoning");
  });

  it("has no button while there is no reasoning to show", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    expect(label()).toBe("Waiting for the model");
    expect(toggle().hidden).toBe(true);
    onEvent(thinking(REASONING));
    onEvent({ type: "text_chunk", root_frame_id: "f-1", block_type: "text", chunk: "The fit is better." });
    expect(label()).toBe("Writing the answer");
    expect(toggle().hidden).toBe(true);
    expect(summary().hidden).toBe(true);
  });
});
