/**
 * Round-1 review (lane UIA): the status row after a reload (R1-UIA-8).
 *
 * The row counted a wait from when this page first saw it. A reload while a
 * turn waited on the person, ran a cell, or ran the Reviewer started it again
 * at "1 s" beside a turn clock (and the cell card's own clock) that kept the
 * true time. Each wait's own record carries when it began: the question
 * event's `created_at`, the running cell's start, a stored step's or approval's
 * `created_at`. Here the page "reloads" by first seeing each wait 25 s or more
 * after it began.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { _liveCell } from "../../stores/notebook";
import { renderStoredPermission, type StoredApproval } from "../send/permission";
import { running, stepEls, stream as liveStream } from "../../stores/stream";
import { approvalPendingFor, questionPendingFor } from "./approval";
import { messages, onEvent, setupTranscript, teardownTranscript, toolChunk } from "./fakeDom.testkit";
import { bindTurnStatus, resetTurnStatus, syncTurnStatus } from "./turnStatus";

const row = (): HTMLElement | null => messages().querySelector(".turn-status");
const label = (): string => row()?.querySelector(".ts-label")?.textContent || "";
const detail = (): string => row()?.querySelector(".ts-detail")?.textContent || "";

beforeEach(async () => {
  await setupTranscript();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-02T12:00:00Z"));
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  vi.stubGlobal("hint", (text: string) => {
    (document.getElementById("composer-hint") as HTMLElement).textContent = text || "";
  });
  bindTurnStatus();
});

afterEach(async () => {
  resetTurnStatus();
  questionPendingFor.value = null;
  approvalPendingFor.value = null;
  _liveCell.value = null;
  vi.useRealTimers();
  teardownTranscript();
  await setLang("en");
});

describe("the status row counts from when the wait began (R1-UIA-8)", () => {
  it("an open question: from the question's own time", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({
      type: "question_request",
      root_frame_id: "f-1",
      frame_id: "f-1",
      question_id: "q-1",
      questions: [{ id: "q1", question: "Which test should I report?", options: [{ label: "Welch" }, { label: "MWU" }] }],
      created_at: Date.now() - 25_000,
    });
    questionPendingFor.value = "f-1";
    syncTurnStatus();
    expect(label()).toBe("Waiting for your answer");
    expect(detail()).toBe("25 s");
    vi.advanceTimersByTime(1_000);
    expect(detail()).toBe("26 s");
  });

  it("a running cell: from the cell's start", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent(toolChunk("⚙Running analysis · cell 1\n", { cell_index: 1, producing_cell_id: "c-1", started_at: Date.now() - 40_000 }));
    _liveCell.value = { status: "running", draft: false, origin: "agent" } as unknown as typeof _liveCell.value;
    syncTurnStatus();
    expect(label()).toBe("Running the cell");
    expect(detail()).toBe("40 s");
  });

  it("the Reviewer, drawn from the stored step a reopen paints: from the step's created_at", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    onEvent({ type: "step", root_frame_id: "f-1", step_id: "s-r", kind: "review", title: "Reviewer", status: "running" });
    // The reopened card carries the stored step's time (`renderStoredStep`).
    const handle = (stepEls.value as Record<string, { card?: HTMLElement }>)["s-r"];
    handle!.card!.dataset.ts = String(Date.now() - 30_000);
    syncTurnStatus();
    expect(label()).toBe("Reviewing the answer");
    expect(detail()).toBe("30 s");
  });

  it("an approval drawn from its stored request: from the request's created_at", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    // As a reopen draws a pending approval: from the stored request.
    renderStoredPermission(
      {
        decision_id: "d-1",
        tool: "exec_background",
        state: "pending",
        created_at: new Date(Date.now() - 45_000).toISOString(),
      } as StoredApproval,
      (liveStream.value as { wrap?: HTMLElement } | null)?.wrap,
    );
    approvalPendingFor.value = "f-1";
    syncTurnStatus();
    expect(label()).toBe("Waiting for your approval");
    expect(detail()).toBe("45 s");
  });

  it("without a recorded time it counts from when the page saw the wait, as before", () => {
    running.value = true;
    onEvent({ type: "text_reset", root_frame_id: "f-1" });
    questionPendingFor.value = "f-1";
    syncTurnStatus();
    vi.advanceTimersByTime(3_000);
    expect(label()).toBe("Waiting for your answer");
    expect(detail()).toBe("3 s");
  });
});
