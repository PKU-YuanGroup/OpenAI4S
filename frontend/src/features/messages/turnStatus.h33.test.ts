/**
 * H-33: once the model's reply text streams, the status row says it is
 * writing the answer, and "request sent, no reply yet" cannot stay beside it.
 *
 * The row is one element reused across turns. Its note was cleared only when
 * the note's computed text changed, and a turn's end forgot what had been
 * written without clearing it: a wait that ended on "request sent, no reply
 * yet" left those words on the next turn's row while its answer streamed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { running } from "../../stores/stream";
import { questionPendingFor } from "./approval";
import { chunk, messages, onEvent, setupTranscript, teardownTranscript } from "./fakeDom.testkit";
import { bindTurnStatus, resetTurnStatus } from "./turnStatus";

const row = (): HTMLElement | null => messages().querySelector(".turn-status");
const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
const note = (): string => row()?.querySelector(".ts-note")?.textContent || "";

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
  questionPendingFor.value = null;
  vi.useRealTimers();
  teardownTranscript();
  await setLang("en");
});

describe("the status row once the answer streams (H-33)", () => {
  it("switches to writing the answer at the first content delta, in both languages", async () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    vi.advanceTimersByTime(40_000);
    expect(label()).toBe("Waiting for the model");
    expect(note()).toBe("request sent, no reply yet");
    onEvent(chunk("The"));
    expect(label()).toBe("Writing the answer");
    expect(note()).toBe("");
    await setLang("zh");
    expect(label()).toBe("正在写回答");
    expect(note()).toBe("");
  });

  it("does not carry a previous turn's 'no reply yet' into a turn whose answer is streaming", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    vi.advanceTimersByTime(40_000);
    expect(note()).toBe("request sent, no reply yet");
    // The turn ends while it still waited (a failed model call, a Stop).
    running.value = false;
    expect(row()).toBeNull();
    // The next turn: its answer streams at once.
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("Here is the answer."));
    vi.advanceTimersByTime(1_000);
    expect(label()).toBe("Writing the answer");
    expect(note()).toBe("");
  });

  it("keeps a waiting question's own state while text has streamed", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(chunk("One question first."));
    expect(label()).toBe("Writing the answer");
    questionPendingFor.value = "f-1";
    vi.advanceTimersByTime(1_000);
    expect(label()).toBe("Waiting for your answer");
  });
});
